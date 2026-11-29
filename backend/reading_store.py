"""Disk store for contract readings (`raw_data/pbc_cache/{ds}/readings/{lead_id}.json`).

Overview:
    A reading is valid only for the exact set of held documents it read. Each stored file
    keeps the sorted document SHA-256s next to the contract `Reading` and the lead-level
    `named_actor` (set only when the actor is in the staff directory AND holds an active role
    in the documents). A new pull changes the SHA set, so the old reading stops showing.

Use cases:
    - `GET /leads` and `GET /leads/{id}` show the current reading and named actor.
    - `POST /reading` without `force` replays the stored reading with `cached: true`.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from backend import config
from backend.security import LEAD_ID_RE, safe_resolve


def _path(dataset: str, lead_id: str) -> Path | None:
    """Store path for one lead, or `None` for an ID that is not a stable lead hash."""
    if not LEAD_ID_RE.fullmatch(lead_id):
        return None
    return safe_resolve(config.PBC_CACHE_ROOT, dataset, config.READINGS_SUBDIR, f"{lead_id}.json")


def load(dataset: str, lead_id: str) -> dict[str, Any] | None:
    """Raw stored record for a lead (any SHA set), or `None`."""
    path = _path(dataset, lead_id)
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("reading"), dict) else None


def current_reading(dataset: str, lead_id: str, doc_shas: list[str]) -> dict[str, Any] | None:
    """Stored record whose document SHA set equals the lead's current held documents."""
    if not doc_shas:
        return None
    record = load(dataset, lead_id)
    if record is None or sorted(record.get("doc_shas") or []) != sorted(doc_shas):
        return None
    return record


def save(dataset: str, lead_id: str, record: dict[str, Any]) -> None:
    """Atomically write a reading record."""
    path = _path(dataset, lead_id)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{lead_id}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
