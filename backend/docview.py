"""Aikido-safe, cache-only document views (CONTRACT.md section 4.7).

Overview:
    The browser never receives executable HTML, SVG or raw PDF bytes. Held documents are
    converted on the server into inert data:
    - CSV  -> `table` (Cortea key-value preamble split into `meta`, max 500 rows);
    - HTML -> `text` blocks (`<script>`, `<style>`, `<svg>` and embeds dropped; table rows kept);
    - JPEG/PNG -> `image` with one page URL (bytes served only after a magic-byte check);
    - PDF  -> `image` with server-rasterized PNG pages (pypdfium2, cached on disk) + pypdf text.
    Only documents present in `raw_data/pbc_cache/{ds}/` are served. Nothing is fetched.

Use cases:
    - `GET /pbc/documents/{doc_id}` returns `DocMeta & { view }`.
    - `GET /pbc/documents/{doc_id}/image/{page}` returns PNG/JPEG bytes with `nosniff`,
      `Content-Security-Policy: default-src 'none'` and `Cache-Control: private, no-store`.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import struct
import tempfile
import threading
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from backend import config, held
from backend.security import ApiError, safe_resolve
from pbc_ai.cortea_client import _safe_cache_key

logger = logging.getLogger(__name__)

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PDF_MAGIC = b"%PDF-"
_WS_RE = re.compile(r"\s+")
_RENDER_LOCK = threading.Lock()

IMAGE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'",
    "Cache-Control": "private, no-store",
}


def _kind(content_type: str, filename: str, head: bytes) -> str:
    """Pick the view kind from declared type, filename and magic bytes."""
    name = filename.lower()
    if head.startswith(_PDF_MAGIC) or content_type == "application/pdf":
        return "pdf"
    if head.startswith(_JPEG_MAGIC) or head.startswith(_PNG_MAGIC):
        return "raster"
    if "csv" in content_type or name.endswith(".csv"):
        return "csv"
    if "html" in content_type or name.endswith((".html", ".htm")):
        return "html"
    if content_type.startswith("text/") or name.endswith(".txt"):
        return "plain"
    return "unsupported"


# --------------------------------------------------------------------------- CSV


def csv_view(text: str) -> dict[str, Any]:
    """Split a Cortea CSV into its key-value preamble and a table capped at `DOC_TABLE_MAX_ROWS`."""
    rows = list(csv.reader(io.StringIO(text)))
    meta: list[list[str]] = []
    start = 0
    blank = next((i for i, r in enumerate(rows[:60]) if not any(c.strip() for c in r)), None)
    if blank is not None and blank > 0 and all(len(r) <= 2 for r in rows[:blank]):
        meta = [[r[0].strip(), r[1].strip() if len(r) > 1 else ""] for r in rows[:blank]]
        start = blank + 1
    body = [[c.strip() for c in r] for r in rows[start:] if any(c.strip() for c in r)]
    columns = body[0] if body else []
    data = body[1:]
    return {
        "kind": "table",
        "meta": meta,
        "columns": columns,
        "rows": data[: config.DOC_TABLE_MAX_ROWS],
        "truncated": len(data) > config.DOC_TABLE_MAX_ROWS,
    }


# -------------------------------------------------------------------------- HTML


class _BlockParser(HTMLParser):
    """Turn HTML into inert paragraph and table-row blocks; drop active and hidden content."""

    _SKIP = {"script", "style", "svg", "noscript", "template", "iframe", "object", "embed", "head", "math"}
    _BREAK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
              "header", "footer", "blockquote", "pre", "table", "ul", "ol", "dt", "dd", "hr", "title"}

    def __init__(self) -> None:
        """Start with empty buffers."""
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict[str, Any]] = []
        self._skip = 0
        self._text: list[str] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def _flush_text(self) -> None:
        """Emit buffered text as one paragraph."""
        text = _WS_RE.sub(" ", "".join(self._text)).strip()
        self._text = []
        if text:
            self.blocks.append({"type": "p", "text": text})

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Track skipped regions, table rows/cells and block breaks."""
        t = tag.lower()
        if t in self._SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if t == "tr":
            self._flush_text()
            self._row = []
        elif t in {"td", "th"} and self._row is not None:
            self._cell = []
        elif t in self._BREAK and self._row is None:
            self._flush_text()

    def handle_endtag(self, tag: str) -> None:
        """Close cells, rows and blocks."""
        t = tag.lower()
        if t in self._SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if t in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append(_WS_RE.sub(" ", "".join(self._cell)).strip())
            self._cell = None
        elif t == "tr" and self._row is not None:
            if any(self._row):
                self.blocks.append({"type": "row", "cells": self._row})
            self._row = None
        elif t in self._BREAK and self._row is None:
            self._flush_text()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Self-closing tags such as `<br/>` only break text."""
        if tag.lower() in self._BREAK and not self._skip and self._row is None:
            self._flush_text()

    def handle_data(self, data: str) -> None:
        """Collect visible text into the open cell or paragraph."""
        if self._skip:
            return
        if self._cell is not None:
            self._cell.append(data)
        elif self._row is None:
            self._text.append(data)

    def close(self) -> None:
        """Flush trailing text."""
        super().close()
        self._flush_text()


def html_view(text: str) -> dict[str, Any]:
    """Inert text blocks from HTML (no markup reaches the browser)."""
    parser = _BlockParser()
    parser.feed(text)
    parser.close()
    return {"kind": "text", "blocks": parser.blocks[: config.DOC_TEXT_MAX_BLOCKS]}


def plain_view(text: str) -> dict[str, Any]:
    """Plain text split into paragraphs."""
    blocks = [{"type": "p", "text": _WS_RE.sub(" ", p).strip()} for p in re.split(r"\n\s*\n", text)]
    return {"kind": "text", "blocks": [b for b in blocks if b["text"]][: config.DOC_TEXT_MAX_BLOCKS]}


# --------------------------------------------------------------------------- PDF


def _png_bytes(width: int, height: int, stride: int, buffer: bytes, channels: int) -> bytes:
    """Encode an RGB/RGBA/grey pixel buffer as PNG with stdlib zlib (no Pillow dependency)."""
    color_type = {1: 0, 3: 2, 4: 6}[channels]
    row_len = width * channels
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(buffer[y * stride : y * stride + row_len])

    def chunk(tag: bytes, data: bytes) -> bytes:
        """One PNG chunk with CRC."""
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return _PNG_MAGIC + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


def _rendered_dir(dataset: str) -> Path:
    """Cache directory for rasterized PDF pages."""
    return safe_resolve(config.PBC_CACHE_ROOT, dataset, config.RENDERED_SUBDIR)


def _page_path(dataset: str, document_id: str, page: int) -> Path:
    """Cached PNG path for one PDF page (1-based)."""
    return safe_resolve(_rendered_dir(dataset), f"{_safe_cache_key(document_id)}.p{page}.png")


def _atomic_write(path: Path, data: bytes) -> None:
    """Write bytes atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def render_pdf_pages(dataset: str, document_id: str, pdf_path: Path) -> int:
    """Rasterize up to `PDF_MAX_PAGES` pages to cached PNGs; return the page count (0 on failure)."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        logger.warning("pypdfium2 not installed; PDF pages are not rasterized")
        return 0
    with _RENDER_LOCK:
        try:
            pdf = pdfium.PdfDocument(str(pdf_path))
        except Exception as exc:  # noqa: BLE001 - corrupt PDF means no pages
            logger.warning("PDF open failed for %s: %s", document_id, type(exc).__name__)
            return 0
        try:
            count = min(len(pdf), config.PDF_MAX_PAGES)
            for index in range(count):
                target = _page_path(dataset, document_id, index + 1)
                if target.is_file():
                    continue
                bitmap = pdf[index].render(scale=config.PDF_RENDER_SCALE, rev_byteorder=True)
                channels = bitmap.n_channels
                data = _png_bytes(bitmap.width, bitmap.height, bitmap.stride, bytes(bitmap.buffer), channels)
                _atomic_write(target, data)
            return count
        except Exception as exc:  # noqa: BLE001
            logger.warning("PDF render failed for %s: %s", document_id, type(exc).__name__)
            return 0
        finally:
            pdf.close()


def pdf_text(pdf_path: Path, meta: dict[str, Any]) -> str | None:
    """Extracted PDF text (cached by `CorteaClient` when present, else pypdf)."""
    cached = meta.get("extracted_text")
    if isinstance(cached, str) and cached.strip():
        return cached
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[: config.PDF_MAX_PAGES]).strip()
        return text or None
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------------ routes


def _image_url(dataset: str, document_id: str, page: int) -> str:
    """Same-origin page URL the UI loads into an `<img>`."""
    return f"/api/datasets/{dataset}/pbc/documents/{document_id}/image/{page}"


def _held_document(dataset: str, document_id: str) -> tuple[dict[str, Any], Path]:
    """Metadata and byte path of a held document, or 404."""
    meta = held.doc_meta(dataset, document_id)
    if meta is None:
        raise ApiError(404, "document_not_found", f"Document '{document_id}' is not held for '{dataset}'.")
    path = held.doc_bytes_path(dataset, document_id)
    if path is None:
        raise ApiError(404, "document_bytes_missing", f"Document '{document_id}' metadata is cached but its bytes are not.")
    return meta, path


def _entry_number_of(meta: dict[str, Any]) -> str:
    """Owning Entry number recorded by `CorteaClient`."""
    if meta.get("transaction_id"):
        return str(meta["transaction_id"])
    owners = meta.get("transaction_ids") or []
    return str(owners[0]) if owners else ""


def document_view(dataset: str, document_id: str) -> dict[str, Any]:
    """`DocMeta & { view }` for one held document."""
    meta, path = _held_document(dataset, document_id)
    raw = path.read_bytes()
    content_type = held.content_type_of(meta)
    filename = str(meta.get("filename") or document_id)
    kind = _kind(content_type, filename, raw[:8])
    if kind == "csv":
        view = csv_view(raw.decode("utf-8-sig", errors="replace"))
    elif kind == "html":
        view = html_view(raw.decode("utf-8", errors="replace"))
    elif kind == "plain":
        view = plain_view(raw.decode("utf-8", errors="replace"))
    elif kind == "raster":
        text = meta.get("extracted_text")
        view = {"kind": "image", "pages": [_image_url(dataset, document_id, 1)], "text": text if isinstance(text, str) and text.strip() else None}
    elif kind == "pdf":
        count = render_pdf_pages(dataset, document_id, path)
        view = {
            "kind": "image",
            "pages": [_image_url(dataset, document_id, p) for p in range(1, count + 1)],
            "text": pdf_text(path, meta),
        }
    else:
        view = {
            "kind": "text",
            "blocks": [{"type": "p", "text": f"This file type ({content_type}) has no safe in-app view. Open it in the Cortea portal."}],
        }
    doc = held.to_doc_meta(dataset, document_id, _entry_number_of(meta))
    return {**doc, "view": view}


def document_image(dataset: str, document_id: str, page: int) -> tuple[bytes, str]:
    """`(bytes, media_type)` for one page of a held JPEG/PNG or rasterized PDF."""
    if page < 1 or page > config.PDF_MAX_PAGES:
        raise ApiError(404, "page_not_found", "Page out of range.")
    meta, path = _held_document(dataset, document_id)
    raw = path.read_bytes()
    kind = _kind(held.content_type_of(meta), str(meta.get("filename") or ""), raw[:8])
    if kind == "raster":
        if page != 1:
            raise ApiError(404, "page_not_found", "Image documents have one page.")
        if raw.startswith(_JPEG_MAGIC):
            return raw, "image/jpeg"
        return raw, "image/png"
    if kind == "pdf":
        target = _page_path(dataset, document_id, page)
        if not target.is_file():
            count = render_pdf_pages(dataset, document_id, path)
            if page > count:
                raise ApiError(404, "page_not_found", "Page out of range.")
        return target.read_bytes(), "image/png"
    raise ApiError(404, "not_an_image", "This document has no image pages.")
