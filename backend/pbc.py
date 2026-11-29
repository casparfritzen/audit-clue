"""Single-entry, lead-validated PBC pull (CONTRACT.md section 4.6).

Overview:
    One request pulls documents for exactly one Entry number of one lead.
    - A cache hit replays from `raw_data/pbc_cache/{ds}/` with `units_charged: 0` and no
      network call, even when the Final lock is on (free stage replay).
    - A live Final pull is refused with `403 locked` unless `ALLOW_MAIN_CASE_PBC=true`;
      `CorteaClient` re-checks the same env lock before it dispatches.
    - No token: `503 pre_dispatch_error`, nothing sent. Transport loss or an unparseable
      answer after dispatch: `504 delivery_unknown`, because Cortea may have charged a unit.
    Units come from Cortea (`metered.transaction_units` or the usage delta), never a counter.

Use cases:
    - The UI's "Pull" button; the returned `lead` bundle refreshes the workbench in one trip.
"""

from __future__ import annotations

import logging
from typing import Any

from backend import config, cortea, held, leads
from backend.security import ApiError, sanitize_error_message

logger = logging.getLogger(__name__)


def _cached_response(dataset: str, entry: held.HeldEntry) -> dict[str, Any]:
    """Outcome fields for an entry already in the disk cache (0 units, no network)."""
    if entry.pull == "held":
        outcome = "cached"
    else:
        outcome = entry.pull  # "no_evidence" | "unavailable"
    return {
        "outcome": outcome,
        "units_charged": 0,
        "documents": [held.to_doc_meta(dataset, d, entry.entry_number) for d in entry.document_ids],
        "unavailable": [_unavailable_item(u) for u in entry.unavailable],
    }


def _unavailable_item(raw: dict[str, Any]) -> dict[str, Any]:
    """Contract `unavailable[]` row from a Cortea `Unavailable` object."""
    status = str(raw.get("status") or "unavailable")
    if status not in {"partial", "unavailable", "poor_quality", "download_failed"}:
        status = "unavailable"
    return {
        "reference": str(raw.get("reference") or raw.get("filename") or raw.get("document_id") or ""),
        "status": status,
        "reason": sanitize_error_message(str(raw.get("reason") or raw.get("message") or "")),
    }


def _live_pull(dataset: str, entry_number: str) -> dict[str, Any]:
    """Dispatch one metered pull through the singleton client and download granted documents."""
    from pbc_ai.cortea_client import CorteaAPIError, CorteaError, CorteaSafetyLockError

    client = cortea.get_client(dataset)
    if not config.cortea_token_configured():
        raise ApiError(503, "pre_dispatch_error", "CORTEA_API_TOKEN is not configured; nothing was sent.")
    try:
        result = client.request_pbc([entry_number], confirm_live=True)
    except CorteaSafetyLockError as exc:
        raise ApiError(403, "locked", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(422, "invalid_entry", str(exc)) from exc
    except CorteaAPIError as exc:
        cortea.invalidate(dataset)
        raise ApiError(502, "cortea_rejected", f"Cortea answered HTTP {exc.status_code}: {exc.message}") from exc
    except CorteaError as exc:
        cortea.invalidate(dataset)
        raise ApiError(504, "delivery_unknown", "Cortea did not confirm the pull. Refresh /overview before retrying.") from exc

    unavailable = [_unavailable_item(u) for u in result.get("unavailable") or [] if isinstance(u, dict)]
    for raw_doc in result.get("documents") or []:
        doc_id = str(raw_doc.get("document_id") or "")
        if not doc_id:
            continue
        try:
            client.get_document(doc_id)
        except Exception as exc:  # noqa: BLE001 - the pull stands; this document is just not viewable
            logger.warning("Document download failed for %s: %s", doc_id, type(exc).__name__)
            unavailable.append({"reference": doc_id, "status": "download_failed", "reason": "Granted but the download failed; retry the pull to replay from cache."})

    if isinstance(result.get("usage"), dict):
        cortea.remember_usage(dataset, result["usage"])
    else:
        cortea.invalidate(dataset)
    return {"units_charged": int(result.get("metered_units_spent") or 0), "unavailable": unavailable}


def request_pbc(dataset: str, lead_id: str, entry_number: str) -> dict[str, Any]:
    """Pull or replay PBC documents for one Entry number of one lead."""
    _bundle, record = leads.find_lead(dataset, lead_id)
    if entry_number not in record.entries:
        raise ApiError(422, "entry_not_in_lead", f"{entry_number} is not part of lead {lead_id}.")

    cached = held.held_entry(dataset, entry_number)
    if cached is not None:
        outcome = _cached_response(dataset, cached)
    else:
        if dataset == "final" and not config.allow_main_case_pbc():
            raise ApiError(403, "locked", "Live Final PBC pulls are locked (ALLOW_MAIN_CASE_PBC=false). 0 units charged.")
        live = _live_pull(dataset, entry_number)
        entry = held.held_entry(dataset, entry_number)
        docs = [held.to_doc_meta(dataset, d, entry_number) for d in entry.document_ids] if entry else []
        if docs:
            kind = "fetched"
        elif (entry is not None and entry.pull == "unavailable") or live["unavailable"]:
            kind = "unavailable"
        else:
            kind = "no_evidence"
        outcome = {"outcome": kind, "units_charged": live["units_charged"], "documents": docs, "unavailable": live["unavailable"]}

    usage, usage_at = cortea.fetch_usage(dataset)
    return {
        "transaction_id": entry_number,
        **outcome,
        "usage": usage,
        "usage_fetched_at": usage_at,
        "lead": leads.lead_detail(dataset, lead_id),
    }
