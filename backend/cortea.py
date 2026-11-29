"""Singleton Cortea access for the backend: meter, standing claims and token status.

Overview:
    Cortea `GET /api/{ds}/usage` and `GET /api/{ds}/accuse` are the only sources of truth
    for `metered_units` and standing claims (CONTRACT.md section 1). This module never
    invents either: with no token or no answer it returns `None`, and callers show an
    honest unknown state. Reads are cached for `CORTEA_READ_TTL_SECONDS` so list views do
    not spend the shared 60 rpm budget.

Use cases:
    - `/overview` and `/accusations` read the live meter and claims.
    - `/pbc/request` and `/accuse/confirm` use the one `CorteaClient` per dataset, so its
      rate limiter, disk cache and `Idempotency-Key` logic apply to every call.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

from backend import config

logger = logging.getLogger(__name__)

_CLIENTS: dict[str, Any] = {}
_READ_CACHE: dict[tuple[str, str], tuple[float, Any, str]] = {}
_LOCK = threading.Lock()


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def get_client(dataset: str) -> Any:
    """Return the singleton `CorteaClient` for one dataset (disk cache under `PBC_CACHE_ROOT`)."""
    with _LOCK:
        client = _CLIENTS.get(dataset)
        if client is None:
            from pbc_ai.cortea_client import CorteaClient

            client = CorteaClient(dataset=dataset, cache_root=config.PBC_CACHE_ROOT)
            _CLIENTS[dataset] = client
        return client


def reset() -> None:
    """Drop singletons and cached reads (used by tests)."""
    with _LOCK:
        for client in _CLIENTS.values():
            try:
                client.close()
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
        _CLIENTS.clear()
        _READ_CACHE.clear()


def invalidate(dataset: str) -> None:
    """Forget cached usage and claims for a dataset after a write."""
    with _LOCK:
        for key in [k for k in _READ_CACHE if k[0] == dataset]:
            _READ_CACHE.pop(key, None)


def _cached_read(dataset: str, kind: str, fetch: Any) -> tuple[Any, str | None]:
    """Run `fetch()` at most once per TTL. Returns `(value, fetched_at)` or `(None, None)`."""
    if not config.cortea_token_configured() or dataset not in config.ALLOWED_DATASETS:
        return None, None  # uploaded cases have no Cortea account: usage and claims are unknown
    key = (dataset, kind)
    with _LOCK:
        hit = _READ_CACHE.get(key)
    if hit is not None and time.monotonic() - hit[0] < config.CORTEA_READ_TTL_SECONDS:
        return hit[1], hit[2]
    try:
        value = fetch()
    except Exception as exc:  # noqa: BLE001 - upstream failure means "unknown", never a guess
        logger.warning("Cortea %s read failed for %s: %s", kind, dataset, type(exc).__name__)
        return None, None
    fetched_at = now_iso()
    with _LOCK:
        _READ_CACHE[key] = (time.monotonic(), value, fetched_at)
    return value, fetched_at


def fetch_usage(dataset: str) -> tuple[dict[str, Any] | None, str | None]:
    """Live Cortea usage (`metered_units` + raw totals), or `(None, None)` when unknown."""

    def _fetch() -> dict[str, Any]:
        usage = get_client(dataset).get_usage()
        if not isinstance(usage, dict) or not isinstance(usage.get("metered_units"), int):
            raise ValueError("usage payload without metered_units")
        return usage

    return _cached_read(dataset, "usage", _fetch)


def remember_usage(dataset: str, usage: dict[str, Any] | None) -> None:
    """Store a usage block that Cortea returned with a PBC response."""
    if isinstance(usage, dict) and isinstance(usage.get("metered_units"), int):
        with _LOCK:
            _READ_CACHE[(dataset, "usage")] = (time.monotonic(), usage, now_iso())


def to_claim(raw: dict[str, Any]) -> dict[str, Any]:
    """Map one Cortea `GET /accuse` row onto the contract `Claim` shape."""
    correct = raw.get("correct")
    if raw.get("withdrawn") or str(raw.get("status") or "").lower() == "withdrawn":
        status = "withdrawn"
    elif correct is True:
        status = "correct"
    elif correct is False:
        status = "wrong"
    else:
        status = "recorded"
    matched = raw.get("entries_matched")
    cited = raw.get("entries_cited")
    return {
        "accusation_id": str(raw.get("accusation_id") or ""),
        "name": str(raw.get("name") or ""),
        "employee_id": str(raw.get("employee_id") or ""),
        "transaction_ids": [str(t) for t in raw.get("transaction_ids") or []],
        "document_ids": [str(d) for d in raw.get("document_ids") or []],
        "status": status,
        "submitted_at": str(raw.get("inserted_at") or raw.get("submitted_at") or "") or None,
        "entries_matched": matched if isinstance(matched, int) else None,
        "entries_cited": cited if isinstance(cited, int) else None,
    }


def fetch_claims(dataset: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Live standing claims as contract `Claim`s, or `(None, None)` when unknown."""

    def _fetch() -> list[dict[str, Any]]:
        rows = get_client(dataset).list_accusations()
        return [to_claim(row) for row in rows if isinstance(row, dict)]

    return _cached_read(dataset, "claims", _fetch)


def token_expires_at() -> str | None:
    """Read the `exp` claim of the Cortea JWT without verifying it. Never returns the token."""
    import os

    token = os.environ.get("CORTEA_API_TOKEN", "").strip()
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        exp = payload.get("exp") if isinstance(payload, dict) else None
        if isinstance(exp, (int, float)):
            return datetime.fromtimestamp(float(exp), tz=timezone.utc).isoformat()
    except Exception:  # noqa: BLE001 - malformed token means unknown expiry
        return None
    return None
