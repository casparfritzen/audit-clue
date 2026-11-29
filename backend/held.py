"""Read-only index over the PBC disk cache (`raw_data/pbc_cache/{ds}/`).

Overview:
    `CorteaClient` writes one `entries/{Entry number}.json` per pulled entry and one
    `documents/{document_id}.meta.json` + `.bin` per granted document. That cache is the
    sole source of truth for held documents (CONTRACT.md section 1). This module reads it,
    never writes it, and confines every path with `safe_resolve`.

Use cases:
    - Per-entry pull state (`not_pulled | held | no_evidence | unavailable`) for lead views.
    - `DocMeta` rows for held documents, and the byte path for safe document views.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend import config
from backend.security import safe_resolve
from pbc_ai.cortea_client import _safe_cache_key


@dataclass
class HeldEntry:
    """Cached PBC outcome for one Entry number."""

    entry_number: str
    pull: str  # "held" | "no_evidence" | "unavailable"
    document_ids: list[str] = field(default_factory=list)
    unavailable: list[dict[str, Any]] = field(default_factory=list)


def cache_dir(dataset: str) -> Path:
    """`PBC_CACHE_ROOT/{dataset}` (dataset already validated)."""
    return safe_resolve(config.PBC_CACHE_ROOT, dataset)


def _read_json(path: Path) -> dict[str, Any] | None:
    """Parse a JSON object file; `None` on any read or parse error."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _entry_from_record(record: dict[str, Any]) -> HeldEntry | None:
    """Apply `CorteaClient.get_cached_entry` validity rules and derive the pull state."""
    tx_id = record.get("transaction_id")
    if not isinstance(tx_id, str) or not tx_id:
        return None
    if record.get("status") == "partial" or record.get("scope_transaction_ids") != [tx_id]:
        return None
    doc_ids = [
        str(doc.get("document_id"))
        for doc in record.get("documents") or []
        if isinstance(doc, dict) and doc.get("document_id")
    ]
    unavailable = [u for u in record.get("unavailable") or [] if isinstance(u, dict)]
    if record.get("status") == "no_evidence":
        pull = "no_evidence"
    elif doc_ids:
        pull = "held"
    elif unavailable:
        pull = "unavailable"
    else:
        pull = "no_evidence"
    return HeldEntry(entry_number=tx_id, pull=pull, document_ids=list(dict.fromkeys(doc_ids)), unavailable=unavailable)


def held_index(dataset: str) -> dict[str, HeldEntry]:
    """All cached entries for a dataset keyed by Entry number (empty on a clean machine)."""
    entries_dir = cache_dir(dataset) / "entries"
    if not entries_dir.is_dir():
        return {}
    index: dict[str, HeldEntry] = {}
    for path in sorted(entries_dir.glob("*.json")):
        record = _read_json(path)
        entry = _entry_from_record(record) if record else None
        if entry is not None and path.stem == _safe_cache_key(entry.entry_number):
            index[entry.entry_number] = entry
    return index


def held_entry(dataset: str, entry_number: str) -> HeldEntry | None:
    """Cached outcome for one Entry number, or `None` when it was never pulled."""
    path = safe_resolve(cache_dir(dataset) / "entries", f"{_safe_cache_key(entry_number)}.json")
    record = _read_json(path) if path.is_file() else None
    entry = _entry_from_record(record) if record else None
    return entry if entry is not None and entry.entry_number == entry_number else None


def doc_meta(dataset: str, document_id: str) -> dict[str, Any] | None:
    """Cached Cortea metadata for one document, or `None`."""
    path = safe_resolve(cache_dir(dataset) / "documents", f"{_safe_cache_key(document_id)}.meta.json")
    return _read_json(path) if path.is_file() else None


def doc_bytes_path(dataset: str, document_id: str) -> Path | None:
    """Path of the cached document bytes, or `None` when they were never downloaded."""
    path = safe_resolve(cache_dir(dataset) / "documents", f"{_safe_cache_key(document_id)}.bin")
    return path if path.is_file() else None


def content_type_of(meta: dict[str, Any]) -> str:
    """Declared content type (`content_type`, `mime_type`, then filename guess), lower-case."""
    declared = str(meta.get("content_type") or meta.get("mime_type") or "").split(";", 1)[0].strip().lower()
    if declared and declared != "application/octet-stream":
        return declared
    guessed, _ = mimetypes.guess_type(str(meta.get("filename") or ""))
    return (guessed or declared or "application/octet-stream").lower()


def to_doc_meta(dataset: str, document_id: str, entry_number: str) -> dict[str, Any]:
    """Contract `DocMeta` for a held document. `sha256` is computed from bytes when missing."""
    meta = doc_meta(dataset, document_id) or {}
    sha = str(meta.get("sha256") or "")
    if not sha:
        path = doc_bytes_path(dataset, document_id)
        if path is not None:
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return {
        "document_id": document_id,
        "entry_number": entry_number,
        "filename": str(meta.get("filename") or document_id),
        "content_type": content_type_of(meta) if meta else "application/octet-stream",
        "sha256": sha,
    }


def documents_for_entries(dataset: str, entries: dict[str, HeldEntry], entry_numbers: list[str]) -> list[dict[str, Any]]:
    """`DocMeta` rows for every held document of the given entries, de-duplicated by ID."""
    docs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry_number in entry_numbers:
        held = entries.get(entry_number)
        if held is None:
            continue
        for doc_id in held.document_ids:
            if doc_id not in seen:
                seen.add(doc_id)
                docs.append(to_doc_meta(dataset, doc_id, entry_number))
    return docs


def is_held_document(dataset: str, document_id: str) -> bool:
    """True when Cortea granted this document to us (metadata cached for this dataset)."""
    return doc_meta(dataset, document_id) is not None
