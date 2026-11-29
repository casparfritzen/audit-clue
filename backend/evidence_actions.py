"""Evidence library actions on held PBC documents and released records (additive to CONTRACT.md section 4).

Overview:
    The Evidence library footer offers Re-extract, New version and Download for every stored
    file, not only for files uploaded in the browser. This module implements those actions over
    sources the server already holds:
    - held PBC documents: the read-only Cortea disk cache (`held.doc_bytes_path`);
    - released records: the original release files under `raw_data/{ds}/` (the ledger and
      `records/`), addressed only by the release manifest ID `sha256(path)[:24]`, never by a
      client-supplied path.
    Re-extract parses the stored bytes again with the inert document-view parsers and records a
    `re_extracted` event. New version validates an upload, extracts it with the Hydrogen intake
    service (the New case pipeline), stores it in the intake store and records a `new_version`
    event linked to the original, which stays untouched. Events are append-only rows in the
    intake ClickHouse database (`evidence_events`). Nothing here calls Cortea, so no PBC unit
    is spent.

Use cases:
    - `POST /api/datasets/{ds}/evidence/{held|released}/{id}/re-extract`
    - `POST /api/datasets/{ds}/evidence/{held|released}/{id}/versions?document_type=&filename=`
    - `GET /api/datasets/{ds}/evidence/history`
    - `GET /api/datasets/{ds}/evidence/held/{doc_id}/download`
    - `GET /api/datasets/{ds}/evidence/versions/{document_id}/source`
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import logging
import mimetypes
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any

from fastapi import FastAPI, Request

from backend import config, docview, held, ledger
from backend.security import ApiError, validate_safe_id

logger = logging.getLogger(__name__)

SUBJECT_KINDS = frozenset({"held", "released"})
RELEASE_ID_RE = re.compile(r"[a-f0-9]{24}")
VERSION_DOCUMENT_RE = re.compile(r"[a-f0-9]{64}")
VERSION_UPLOAD_PATH = re.compile(
    r"/api/datasets/[a-z]{1,16}/evidence/(?:held|released)/[A-Za-z0-9._-]{1,128}/versions"
)
_RECORD_PATH_RE = re.compile(r"[A-Za-z0-9_./-]+", re.ASCII)
_RECORD_SUFFIXES = frozenset({".csv", ".html", ".pdf"})
_LOOPBACK_ORIGIN = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?")
_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]")
_GZIP_MAGIC = b"\x1f\x8b"
MAX_RELEASE_FILES = 600
MAX_PARSE_BYTES = 32 * 1024 * 1024
MAX_META_FIELDS = 12
MAX_FIELD_CHARS = 300
DOWNLOAD_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cache-Control": "private, no-store",
}

_release_lock = Lock()
_release_index: dict[str, dict[str, tuple[str, Path]]] = {}


@dataclass(frozen=True)
class Source:
    """A stored original the server may parse again."""

    kind: str
    subject_id: str
    filename: str
    content_type: str
    path: Path


# --------------------------------------------------------------------------- request guards


def validate_subject(kind: str, subject_id: str) -> tuple[str, str]:
    """Accept `held/{doc_id}` or `released/{24-hex manifest id}`; 404 for any other kind."""
    if kind not in SUBJECT_KINDS:
        raise ApiError(404, "unknown_evidence_kind", "Evidence actions exist for held and released files only.")
    if kind == "released":
        if RELEASE_ID_RE.fullmatch(subject_id) is None:
            raise ApiError(400, "invalid_record_id", "Invalid released record ID.")
        return kind, subject_id
    return kind, validate_safe_id(subject_id, "doc_id")


def require_same_origin(request: Request) -> None:
    """Refuse browser writes from another site; server-to-server calls send no Origin."""
    origins = request.headers.getlist("origin")
    if not origins:
        return
    host = request.headers.get("host", "").lower()
    allowed = {f"https://{host}", f"http://{host}", *config.CORS_ALLOWED_ORIGINS}
    if len(origins) != 1 or (origins[0] not in allowed and _LOOPBACK_ORIGIN.fullmatch(origins[0]) is None):
        raise ApiError(403, "cross_origin", "Use the workbench origin to change evidence.")


@contextmanager
def intake_errors() -> Iterator[None]:
    """Render the intake service's client-safe errors in the contract error shape."""
    from evals.hydrogen_intake_validation import IntakeError

    try:
        yield
    except IntakeError as error:
        raise ApiError(error.status, "intake_rejected", str(error)) from None


def services(app: FastAPI) -> tuple[Any, Any]:
    """Open the shared intake service and its event store, or answer 503 with the reason."""
    factory = getattr(app.state, "intake_service", None)
    if factory is None:
        raise ApiError(503, "intake_unavailable", "Document intake is not installed on this server.")
    with intake_errors():
        intake = factory()
    events = getattr(intake, "events", None)
    if events is None:
        raise ApiError(503, "evidence_history_unavailable", "Evidence history storage is not configured on this server.")
    try:
        events.ready()
    except Exception as error:  # noqa: BLE001 - any storage failure is a 503 for this feature
        logger.warning("evidence_events_unavailable kind=%s", type(error).__name__)
        raise ApiError(
            503, "evidence_history_unavailable", "Evidence history storage is not initialized on this server."
        ) from None
    return intake, events


# --------------------------------------------------------------------------- stored sources


def _dataset_dir(dataset: str) -> tuple[Path, Path | None]:
    """The dataset's raw directory and its ledger file, using the same lookup as the ledger routes."""
    ledger_file = ledger.ledger_path(dataset)
    base = ledger_file.parent if ledger_file is not None else config.RAW_DATA_DIR / dataset
    return base, ledger_file


def release_files(dataset: str) -> dict[str, tuple[str, Path]]:
    """Map release manifest IDs to `(release path, file)` for originals stored on this server."""
    base, ledger_file = _dataset_dir(dataset)
    key = f"{dataset}:{base}"
    with _release_lock:
        cached = _release_index.get(key)
        if cached is not None:
            return cached
        index: dict[str, tuple[str, Path]] = {}
        if ledger_file is not None and ledger_file.name == "ledger.csv.gz":
            index[hashlib.sha256(b"ledger.csv.gz").hexdigest()[:24]] = ("ledger.csv.gz", ledger_file)
        records = base / "records"
        if records.is_dir() and not records.is_symlink():
            root = records.resolve()
            for path in sorted(records.rglob("*")):
                if len(index) > MAX_RELEASE_FILES:
                    break
                if path.is_symlink() or not path.is_file() or path.suffix not in _RECORD_SUFFIXES:
                    continue
                relative = path.relative_to(records).as_posix()
                if (
                    _RECORD_PATH_RE.fullmatch(relative) is None
                    or any(part.startswith(".") for part in PurePosixPath(relative).parts)
                    or not path.resolve().is_relative_to(root)
                ):
                    continue
                index[hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24]] = (relative, path)
        _release_index[key] = index
        return index


def subject_filename(dataset: str, kind: str, subject_id: str) -> str:
    """Name of an existing held document or released record; 404 when the server does not hold it."""
    if kind == "held":
        meta = held.doc_meta(dataset, subject_id)
        if meta is None:
            raise ApiError(404, "document_not_found", "This document is not held for this dataset.")
        return str(meta.get("filename") or subject_id)
    entry = release_files(dataset).get(subject_id)
    if entry is None:
        raise ApiError(404, "record_not_found", "This released record's original is not stored on this server.")
    return PurePosixPath(entry[0]).name


def locate(dataset: str, kind: str, subject_id: str) -> Source:
    """Stored original bytes for a held document or released record."""
    if kind == "held":
        meta = held.doc_meta(dataset, subject_id)
        if meta is None:
            raise ApiError(404, "document_not_found", "This document is not held for this dataset.")
        path = held.doc_bytes_path(dataset, subject_id)
        if path is None:
            raise ApiError(404, "document_bytes_missing", "The server holds this document's metadata but not its bytes.")
        filename = str(meta.get("filename") or subject_id)
        return Source(kind, subject_id, filename, held.content_type_of(meta), path)
    entry = release_files(dataset).get(subject_id)
    if entry is None:
        raise ApiError(404, "record_not_found", "This released record's original is not stored on this server.")
    relative, path = entry
    guessed, _ = mimetypes.guess_type(relative)
    return Source(kind, subject_id, PurePosixPath(relative).name, guessed or "application/octet-stream", path)


# --------------------------------------------------------------------------- parsing


def _field(label: str, value: Any) -> dict[str, str]:
    """One bounded label/value pair for the Extracted table."""
    text = " ".join(str(value).split())
    return {"label": label[:60], "value": text[:MAX_FIELD_CHARS] + ("…" if len(text) > MAX_FIELD_CHARS else "")}


def _csv_fields(text: str) -> list[dict[str, str]]:
    """Preamble pairs, column names and the full data-row count of one CSV."""
    view = docview.csv_view(text)
    rows = sum(1 for row in csv.reader(io.StringIO(text)) if any(cell.strip() for cell in row))
    data_rows = max(0, rows - len(view["meta"]) - (1 if view["columns"] else 0))
    fields = [_field(key, value) for key, value in view["meta"][:MAX_META_FIELDS] if key]
    if view["columns"]:
        fields.append(_field("Columns", ", ".join(view["columns"])))
    fields.append(_field("Rows", data_rows))
    return fields


def _gzip_csv_fields(path: Path) -> list[dict[str, str]]:
    """Header and row count of a gzip CSV, streamed so the full ledger never sits in memory."""
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, [])
        rows = sum(1 for _ in reader)
    return [_field("Columns", ", ".join(cell.strip() for cell in header)), _field("Rows", rows)]


def _text_fields(view: dict[str, Any]) -> list[dict[str, str]]:
    """Title, paragraph count and table-row count of an inert text view."""
    blocks = view["blocks"]
    paragraphs = [block["text"] for block in blocks if block["type"] == "p"]
    fields = [_field("Title", paragraphs[0])] if paragraphs else []
    fields.append(_field("Text blocks", len(paragraphs)))
    rows = sum(1 for block in blocks if block["type"] == "row")
    if rows:
        fields.append(_field("Table rows", rows))
    return fields


def _clear_rendered_pages(dataset: str, document_id: str) -> None:
    """Drop cached PDF rasters so a held PDF's pages are rendered again from its bytes."""
    for page in range(1, config.PDF_MAX_PAGES + 1):
        target = docview._page_path(dataset, document_id, page)
        if target.is_file():
            target.unlink()


def reparse(dataset: str, source: Source) -> tuple[str, list[dict[str, str]]]:
    """Parse the stored bytes again and return `(parser, fields)`."""
    size = source.path.stat().st_size
    with source.path.open("rb") as handle:
        head = handle.read(8)
    if head.startswith(_GZIP_MAGIC):
        return "CSV reader (gzip stream)", _gzip_csv_fields(source.path)
    if size > MAX_PARSE_BYTES:
        raise ApiError(413, "source_too_large", "The stored file is too large to parse again.")
    kind = docview._kind(source.content_type, source.filename, head)
    raw = source.path.read_bytes()
    if kind == "csv":
        return "CSV reader", _csv_fields(raw.decode("utf-8-sig", errors="replace"))
    if kind == "html":
        return "HTML text extraction", _text_fields(docview.html_view(raw.decode("utf-8", errors="replace")))
    if kind == "plain":
        return "Plain-text reader", _text_fields(docview.plain_view(raw.decode("utf-8", errors="replace")))
    if kind == "raster":
        image = "JPEG" if raw.startswith(b"\xff\xd8\xff") else "PNG"
        return "Image signature check", [_field("Format", image), _field("Pages", 1), _field("Text layer", "None (image)")]
    if kind == "pdf":
        try:
            from pypdf import PdfReader

            pages = len(PdfReader(io.BytesIO(raw)).pages)
        except Exception:  # noqa: BLE001 - a corrupt PDF is an extraction failure, not a crash
            raise ApiError(422, "unreadable_source", "The stored PDF could not be parsed.") from None
        text = docview.pdf_text(source.path, {}) or ""
        fields = [
            _field("Pages", pages),
            _field("Text layer", f"{len(text):,} characters" if text else "None (scanned pages)"),
        ]
        if source.kind == "held":
            _clear_rendered_pages(dataset, source.subject_id)
            rendered = docview.render_pdf_pages(dataset, source.subject_id, source.path)
            fields.append(_field("Rendered pages", rendered))
            return "pypdf text layer · pdfium raster", fields
        return "pypdf text layer", fields
    raise ApiError(415, "unsupported_source", f"This file type ({source.content_type}) has no server parser.")


# --------------------------------------------------------------------------- events


def _now() -> str:
    """UTC timestamp in the intake store's format."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _event(
    dataset: str, kind: str, subject_id: str, action: str, *, parser: str, model: str,
    fields: list[dict[str, str]], source_sha256: str | None, version: dict | None = None,
) -> dict[str, str]:
    """Build one stored event row; its ID is derived from its content."""
    at = _now()
    version_id = version["document_id"] if version else ""
    key = json.dumps([dataset, kind, subject_id, action, at, version_id])
    detail = {"fields": fields, "source_sha256": source_sha256, "version": version}
    return {
        "event_id": hashlib.sha256(key.encode("utf-8")).hexdigest(),
        "dataset": dataset,
        "subject_kind": kind,
        "subject_id": subject_id,
        "action": action,
        "at": at,
        "parser": parser,
        "model": model,
        "version_document_id": version_id,
        "detail": json.dumps(detail, ensure_ascii=False, separators=(",", ":")),
    }


def to_wire(row: dict[str, Any]) -> dict[str, Any]:
    """Stored event row to the JSON the Evidence library reads."""
    try:
        detail = json.loads(row.get("detail") or "{}")
    except ValueError:
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    return {
        "event_id": row["event_id"],
        "subject": {"kind": row["subject_kind"], "id": row["subject_id"]},
        "action": row["action"],
        "at": row["at"],
        "parser": row["parser"],
        "model": row["model"] or None,
        "fields": detail.get("fields") or [],
        "source_sha256": detail.get("source_sha256"),
        "version": detail.get("version"),
    }


def _append(events: Any, row: dict[str, str], failure: str) -> dict[str, Any]:
    """Persist an event or answer 503; the caller may retry the whole action safely."""
    try:
        events.append_event(row)
    except Exception as error:  # noqa: BLE001 - storage failures surface as a retryable 503
        logger.warning("evidence_event_write_failed action=%s kind=%s", row["action"], type(error).__name__)
        raise ApiError(503, "evidence_history_unavailable", failure) from None
    logger.info("evidence.%s dataset=%s subject=%s/%s", row["action"], row["dataset"], row["subject_kind"], row["subject_id"])
    return to_wire(row)


def history(events: Any, dataset: str) -> list[dict[str, Any]]:
    """All recorded Evidence actions of one dataset, oldest first."""
    try:
        rows = events.list_events(dataset)
    except Exception as error:  # noqa: BLE001
        logger.warning("evidence_events_read_failed kind=%s", type(error).__name__)
        raise ApiError(503, "evidence_history_unavailable", "Evidence history could not be read. Retry shortly.") from None
    return [to_wire(row) for row in rows]


def reextract(events: Any, dataset: str, kind: str, subject_id: str) -> dict[str, Any]:
    """Parse a stored original again and record a `re_extracted` event."""
    source = locate(dataset, kind, subject_id)
    parser, fields = reparse(dataset, source)
    with source.path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    row = _event(dataset, kind, subject_id, "re_extracted", parser=parser, model="", fields=fields, source_sha256=digest)
    return _append(events, row, "The file was parsed again, but its history event could not be saved. Retry.")


def add_version(
    intake: Any, events: Any, dataset: str, kind: str, subject_id: str,
    document_type: str, filename: str, media_type: str, source: bytes,
) -> dict[str, Any]:
    """Extract and store a replacement with the intake service, then link it to the original."""
    with intake_errors():
        _, document = intake.ingest(document_type, filename, media_type, source)
    model = str(document.get("model_version") or "")
    parser = "Structured intake" if model == "deterministic" else "Hydrogen intake"
    fields = [
        _field(str(item.get("key")), item.get("value"))
        for item in document.get("fields") or []
        if isinstance(item, dict) and item.get("value") is not None
    ]
    row = _event(
        dataset, kind, subject_id, "new_version",
        parser=parser, model="" if model == "deterministic" else model,
        fields=fields, source_sha256=hashlib.sha256(source).hexdigest(), version=document,
    )
    return _append(events, row, "The new version was stored, but its link could not be saved. Upload it again to link it.")


# --------------------------------------------------------------------------- downloads


def download_name(filename: str, fallback: str) -> str:
    """A header-safe attachment name that keeps the original extension."""
    clean = _UNSAFE_FILENAME.sub("_", PurePosixPath(filename).name).lstrip(".")[:180]
    return clean or fallback


def held_download(dataset: str, document_id: str) -> tuple[bytes, str, str, str]:
    """`(bytes, media type, filename, representation)` for a held document.

    The cached original bytes when present; otherwise the text Cortea extracted for it, labelled
    `extracted-text`. A document with neither answers 404.
    """
    meta = held.doc_meta(dataset, document_id)
    if meta is None:
        raise ApiError(404, "document_not_found", "This document is not held for this dataset.")
    filename = download_name(str(meta.get("filename") or document_id), document_id)
    path = held.doc_bytes_path(dataset, document_id)
    if path is not None:
        return path.read_bytes(), "application/octet-stream", filename, "original"
    text = meta.get("extracted_text")
    if isinstance(text, str) and text.strip():
        stem = filename.rsplit(".", 1)[0] or document_id
        return text.encode("utf-8"), "text/plain; charset=utf-8", f"{stem}.extracted.txt", "extracted-text"
    raise ApiError(404, "document_bytes_missing", "The server holds neither the original bytes nor extracted text.")


def version_source(intake: Any, events: Any, dataset: str, document_id: str) -> tuple[bytes, str]:
    """Original bytes of a new version that this dataset's history links to an original."""
    if VERSION_DOCUMENT_RE.fullmatch(document_id) is None:
        raise ApiError(404, "version_not_found", "Version not found.")
    linked = next(
        (event for event in history(events, dataset) if (event.get("version") or {}).get("document_id") == document_id),
        None,
    )
    if linked is None:
        raise ApiError(404, "version_not_found", "Version not found.")
    try:
        stored = intake.store.get_source(document_id)
    except Exception as error:  # noqa: BLE001
        logger.warning("evidence_version_source_failed kind=%s", type(error).__name__)
        raise ApiError(503, "intake_unavailable", "The version's source could not be read. Retry shortly.") from None
    if stored is None:
        raise ApiError(404, "version_not_found", "Version source not found.")
    return stored[0], download_name(str(linked["version"].get("filename") or ""), document_id)
