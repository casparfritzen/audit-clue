"""Convert the Final review bundle into the backend's held PBC cache layout.

Overview:
    Caspar's Final PBC pulls reached the War-Room as a review bundle
    (`gs://bbh26-warroom-state-4182/final-review/`: `docs/<employee_id>/doc-*.json`, plus
    `raw/<doc_id>` original bytes for images and `pdf/<doc_id>-p0.png` page renders for PDFs).
    The backend reads held documents only from `raw_data/pbc_cache/final/{entries,documents}`
    in the `CorteaClient` layout. This module writes that layout from the bundle, offline.

    It spends zero PBC units and calls no network service. It never invents content:
    - HTML documents keep the bundle's HTML string as UTF-8 bytes.
    - CSV documents are re-serialized from the bundle's parsed `rows[].cells` (the original
      CSV bytes are not in the bundle), so their sha256 differs from Cortea's.
    - JPEG/PNG documents keep the original bytes from `raw/<doc_id>`.
    - PDF documents have no PDF bytes in the bundle, only the page-1 PNG render; that PNG is
      stored with `content_type: image/png` and `original_content_type: application/pdf`.
    Every document meta records this in `representation`, so the cache stays honest.

Use cases:
    - `python3 evals/final_review_cache.py --bundle <dir> --out raw_data/pbc_cache/final`
      builds the Final held cache that `prepare_cloud_workbench.py --final-pbc-cache` stages.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_APP_ROOT = Path(__file__).resolve().parent.parent
if str(_APP_ROOT) not in sys.path:
    sys.path.insert(0, str(_APP_ROOT))

from pbc_ai.cortea_client import _safe_cache_key  # noqa: E402

_DOC_ID_RE = re.compile(r"^doc-[0-9a-f]{8,64}$")
_ENTRY_RE = re.compile(r"^[A-Z]{2,4}-\d{4}-\d{4,10}$")
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
SOURCE_LABEL = "final-review bundle"


def _csv_bytes(rows: list[dict[str, Any]]) -> bytes:
    """Re-serialize bundle CSV rows (`[{cells: [...]}]`) to UTF-8 CSV bytes."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        cells = row.get("cells") if isinstance(row, dict) else None
        writer.writerow([str(cell) for cell in cells] if isinstance(cells, list) else [])
    return buffer.getvalue().encode("utf-8")


def document_payload(doc: dict[str, Any], bundle: Path) -> tuple[bytes, str, str] | None:
    """Return `(bytes, content_type, representation)` for one bundle doc, or `None` if absent."""
    doc_id = doc["id"]
    kind = doc.get("kind")
    declared = str(doc.get("type") or "application/octet-stream")
    if kind == "html" and isinstance(doc.get("html"), str):
        return doc["html"].encode("utf-8"), declared, "html_from_review_bundle"
    if kind == "csv" and isinstance(doc.get("rows"), list):
        return _csv_bytes(doc["rows"]), declared, "csv_reserialized_from_parsed_rows"
    if kind == "image":
        raw = bundle / "raw" / doc_id
        if raw.is_file() and not raw.is_symlink():
            data = raw.read_bytes()
            if data.startswith(_JPEG_MAGIC) or data.startswith(_PNG_MAGIC):
                return data, declared, "original_bytes"
        return None
    if kind == "pdf":
        page = bundle / "pdf" / f"{doc_id}-p0.png"
        if page.is_file() and not page.is_symlink():
            data = page.read_bytes()
            if data.startswith(_PNG_MAGIC):
                return data, "image/png", "pdf_page1_render_png_no_pdf_bytes"
        return None
    return None


def _write_json(path: Path, payload: Any) -> None:
    """Write sorted, indented JSON (the `CorteaClient` cache format)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")


def convert(bundle: Path, out: Path) -> dict[str, Any]:
    """Write `entries/` and `documents/` under `out` from the bundle; return a summary."""
    if out.name != "final":
        raise ValueError("The output directory must be named 'final' (raw_data/pbc_cache/final).")
    now = datetime.now(timezone.utc).isoformat()
    docs_by_entry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped: list[dict[str, str]] = []
    seen: set[str] = set()
    for path in sorted((bundle / "docs").glob("*/doc-*.json")):
        if path.is_symlink():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc_id, entry = str(doc.get("id", "")), str(doc.get("tx", ""))
        if not _DOC_ID_RE.fullmatch(doc_id) or not _ENTRY_RE.fullmatch(entry):
            skipped.append({"file": path.name, "reason": "bad id or Entry number"})
            continue
        if doc_id in seen:
            continue
        payload = document_payload(doc, bundle)
        if payload is None:
            skipped.append({"document_id": doc_id, "reason": f"no bytes in bundle for kind {doc.get('kind')}"})
            continue
        seen.add(doc_id)
        data, content_type, representation = payload
        sha = hashlib.sha256(data).hexdigest()
        meta = {
            "document_id": doc_id,
            "filename": str(doc.get("filename") or doc_id),
            "content_type": content_type,
            "mime_type": content_type,
            "original_content_type": str(doc.get("type") or ""),
            "representation": representation,
            "bytes": len(data),
            "sha256": sha,
            "transaction_id": entry,
            "transaction_ids": [entry],
            "source": SOURCE_LABEL,
            "converted_at": now,
        }
        key = _safe_cache_key(doc_id)
        (out / "documents").mkdir(parents=True, exist_ok=True)
        (out / "documents" / f"{key}.bin").write_bytes(data)
        _write_json(out / "documents" / f"{key}.meta.json", meta)
        docs_by_entry[entry].append(
            {k: meta[k] for k in ("document_id", "filename", "content_type", "transaction_id", "transaction_ids")}
        )

    for entry, docs in sorted(docs_by_entry.items()):
        _write_json(
            out / "entries" / f"{_safe_cache_key(entry)}.json",
            {
                "dataset": "final",
                "transaction_id": entry,
                "request_id": None,
                "dataset_version": None,
                "status": "ready",
                "scope_transaction_ids": [entry],
                "documents": docs,
                "unavailable": [],
                "cached_at": now,
                "source": SOURCE_LABEL,
            },
        )
    return {"entries": len(docs_by_entry), "documents": len(seen), "skipped": skipped}


def main() -> None:
    """CLI: convert a downloaded final-review bundle folder into the Final held cache."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", type=Path, required=True, help="Local copy of gs://.../final-review/")
    parser.add_argument("--out", type=Path, default=_APP_ROOT / "raw_data/pbc_cache/final")
    args = parser.parse_args()
    print(json.dumps(convert(args.bundle, args.out), indent=2))


if __name__ == "__main__":
    main()
