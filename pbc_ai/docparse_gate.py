"""Adapt typed PBC facts to the accusation gate's actor roles."""

from __future__ import annotations

from typing import Any

from pbc_ai.docparse import extract_facts, parse_document
from pbc_ai.docparse.types import PersonRef

_FACT_ROLES = {
    "requested": "requester",
    "claimed": "claimant",
    "approved": "approver",
    "received": "receiver",
    "changed_field": "change_history_actor",
    "onboarded_supplier": "supplier_onboarder",
    "control_override": "override_actor",
    "correspondence_sent": "correspondence_author",
    "account_held_by": "beneficiary_account_holder",
    "company_ownership": "shareholder",
    "company_officer": "director_or_officer",
}


def parsed_actor_roles(
    document: dict[str, Any], name: str, person_id: str | None, employee_id: str | None,
) -> list[tuple[str, str]]:
    """Return provenance-backed roles from a successfully decoded raw PBC document."""
    parsed = parse_document(document)
    if parsed.parse_status not in {"full", "partial"}:
        return []
    candidate = PersonRef(name, person_id, employee_id)
    return [
        (_FACT_ROLES[fact.kind], f"{fact.filename}: {fact.source_span}")
        for fact in extract_facts([parsed])
        if fact.kind in _FACT_ROLES
        and fact.subject_person
        and fact.subject_person.matches(candidate)
        and not (fact.kind == "account_held_by" and fact.doc_type == "payment_confirmation")
    ]
