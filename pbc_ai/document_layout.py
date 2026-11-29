"""Shared field aliases and account identifiers for deterministic PBC extraction."""

from __future__ import annotations

import re

from forensics.case_schema import normalize_header

FIELD_ALIASES = {
    "requested by": ("requested-by", "raised by", "purchase requester", "buyer", "ordered by", "initiated by"),
    "approved by": ("approval by", "approved-by", "approval owner", "authorizer", "authoriser"),
    "accepted by": ("accepted-by", "received-by", "received by", "goods received by", "acceptance officer"),
    "supplier onboarded by": ("vendor created by", "supplier setup by", "vendor onboarding by"),
    "changed at": ("modified at", "change timestamp", "updated at", "event time"),
    "changed by": ("modified by", "updated by", "change author", "editor", "performed by"),
    "field": ("attribute", "changed field", "field name"),
    "old value": ("previous value", "before", "prior value"),
    "new value": ("updated value", "after", "replacement value"),
    "name": ("full name", "holder name", "shareholder", "registered holder", "ubo", "beneficial owner"),
    "holding": ("ownership", "ownership share", "stake", "percentage held", "shareholding"),
    "role": ("position", "capacity", "office"),
    "reimbursed to account": ("reimbursement account", "settlement account", "reimbursement destination"),
    "account holder": ("holder of account", "registered account holder"),
    "journal entry": ("entry id", "transaction id", "posting reference"),
    "counterparty": ("counterparty name", "other party"),
}


def field_aliases(labels: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Expand canonical labels using common export vocabulary."""
    return tuple(dict.fromkeys(alias for label in labels for alias in (label, *FIELD_ALIASES.get(label.casefold(), ()))))


def table_header(value: str, required_headers: list[str]) -> str:
    """Map a raw table header to a canonical field without changing unknown columns."""
    key = normalize_header(value)
    for header in (*required_headers, *FIELD_ALIASES):
        if any(normalize_header(label) == key for label in field_aliases((header,))):
            return header
    return " ".join(value.lower().split())


def account_identifiers(value: str) -> set[str]:
    """Read account references from a labeled field, including spaced IBANs."""
    clean = value.strip().upper()
    compact = re.sub(r"\s+", "", clean)
    if re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", compact):
        return {compact}
    return {
        token for token in re.findall(r"[A-Z0-9]+(?:[-./][A-Z0-9]+)*", clean)
        if len(token) >= 6 and sum(char.isdigit() for char in token) >= 4
    }
