"""Order distinct, existing Stage A evidence picks for the first request wave."""

from __future__ import annotations

from typing import Any

REQUEST_BUDGETS = (6, 10, 20)
REQUEST_WINDOW = REQUEST_BUDGETS[-1]
PICK_KEYS = ("diagnostic_entry", "backup_entry")


def _entry(lead: dict[str, Any], key: str) -> str:
    """Read an optional entry ID in the format expected by the scorer."""
    return str(lead.get(key) or "").strip()


def candidate_entries(lead: dict[str, Any]) -> set[str]:
    """Collect the distinct entries that support a Stage A lead."""
    entries = {_entry(lead, key) for key in PICK_KEYS}
    metadata = lead.get("metadata") or {}
    for key in ("entries", "all_entries"):
        values = metadata.get(key)
        if isinstance(values, list):
            entries.update(str(entry).strip() for entry in values if entry)
    entries.discard("")
    return entries


def paired_request_order(portfolio: list[dict[str, Any]]) -> list[str]:
    """Model a per-lead policy that requests a primary and backup together."""
    entries = dict.fromkeys(
        entry for lead in portfolio[:REQUEST_WINDOW] for key in PICK_KEYS
        if (entry := _entry(lead, key))
    )
    return list(entries)[:REQUEST_WINDOW]


def _primary_first(leads: list[dict[str, Any]]) -> list[str]:
    """Deduplicate and cap a pass over primaries followed by a backup pass."""
    entries = dict.fromkeys(
        entry for key in PICK_KEYS for lead in leads
        if (entry := _entry(lead, key))
    )
    return list(entries)[:REQUEST_WINDOW]


def ranked_request_order(portfolio: list[dict[str, Any]]) -> list[str]:
    """Keep lead rank for the primary pass and use backups for unused slots."""
    return _primary_first(portfolio[:REQUEST_WINDOW])


def focused_request_order(portfolio: list[dict[str, Any]]) -> list[str]:
    """Visit primary picks before backups, favoring leads with bounded evidence."""
    leads = sorted(
        portfolio[:REQUEST_WINDOW],
        key=lambda lead: len(candidate_entries(lead)) > REQUEST_WINDOW,
    )
    return _primary_first(leads)


def recommend_request_order(portfolio: list[dict[str, Any]]) -> list[str]:
    """Keep the first ten picks, then prioritize independently settled backups."""
    focused = focused_request_order(portfolio)
    first_pass = REQUEST_BUDGETS[-2]
    settled_backups = [
        entry for lead in portfolio[:REQUEST_WINDOW]
        if (lead.get("metadata") or {}).get("backup_disbursement")
        and (entry := _entry(lead, "backup_entry"))
    ]
    return list(dict.fromkeys([
        *focused[:first_pass], *settled_backups, *focused[first_pass:]
    ]))[:REQUEST_WINDOW]
