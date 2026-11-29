"""Repair legacy per-entry PBC cache provenance in a separate copy."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from pbc_ai.cortea_client import _atomic_write_json, _safe_cache_key


def repair_entry_cache(source: Path, destination: Path) -> dict[str, int]:
    """Keep uniquely attributed evidence and mark incomplete bundles for a fresh pull."""
    if not (source / "entries").is_dir():
        raise ValueError("Source must be a dataset cache with an entries directory.")
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("Repair destination must be outside the source cache.")
    shutil.copytree(source, destination)
    entries = sorted((destination / "entries").glob("*.json"))
    records = [(path, json.loads(path.read_text(encoding="utf-8"))) for path in entries]
    mixed = [(path, row) for path, row in records if len(row.get("scope_transaction_ids") or []) > 1]
    candidates: dict[str, set[str]] = {}
    verified: dict[str, set[str]] = {}
    for _, row in mixed:
        for doc in row.get("documents") or []:
            if doc_id := doc.get("document_id"):
                candidates.setdefault(doc_id, set()).update(row["scope_transaction_ids"])
    for _, row in records:
        tx_id = row.get("transaction_id")
        if tx_id and row.get("scope_transaction_ids") == [tx_id]:
            for doc in row.get("documents") or []:
                if doc.get("document_id") in candidates:
                    verified.setdefault(doc["document_id"], set()).add(tx_id)

    assignments: dict[str, set[str]] = {}
    documents = destination / "documents"
    for meta_path in documents.glob("*.meta.json"):
        binary = meta_path.with_name(meta_path.name.removesuffix(".meta.json") + ".bin")
        if binary.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["local_path"] = str(binary.resolve())
            _atomic_write_json(meta_path, meta)
    for doc_id, scope in candidates.items():
        path = documents / f"{_safe_cache_key(doc_id)}.meta.json"
        meta = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        text = str(meta.get("extracted_text") or "")
        hits = {
            entry for entry in scope
            if re.search(rf"(?<![\w-]){re.escape(entry)}(?![\w-])", text)
        }
        owners = verified.get(doc_id) or (hits if len(hits) == 1 else set())
        assignments[doc_id] = owners
        if path.is_file():
            meta.update(transaction_ids=sorted(owners), transaction_id=next(iter(owners)) if len(owners) == 1 else None)
            _atomic_write_json(path, meta)

    for path, row in mixed:
        entry = row["transaction_id"]
        kept = [
            {**doc, "transaction_id": entry, "transaction_ids": [entry]}
            for doc in row.get("documents") or []
            if entry in assignments.get(doc.get("document_id"), ())
        ]
        complete = all(assignments.get(doc.get("document_id")) for doc in row.get("documents") or [])
        row.update(documents=kept, unavailable=[], scope_transaction_ids=[entry],
                   status="ready" if complete and not row.get("unavailable") else "partial")
        _atomic_write_json(path, row)

    return {
        "entry_records": len(entries),
        "mixed_records": len(mixed),
        "attributed_documents": sum(bool(ids) for ids in assignments.values()),
        "unattributed_documents": sum(not ids for ids in assignments.values()),
    }
