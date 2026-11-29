"""Deterministic post-model accusation gate for Audit Clue.

Overview:
    Applies plain-Python, zero-LLM forensic rules after a model verdict before any
    accusation can be submitted. Every rule checks concrete documentary facts rather
    than model prose and records a plain-language reason whenever an accusation is
    blocked.

Use Cases:
    - Blocking passive-shareholder or surname-only accusations when the candidate
      never acted on the cited entries (e.g. `lead-015` Omar V. Aldson).
    - Blocking expense-structuring accusations when the claim is a manager-approved
      daily travel allowance permitted by `POL-EXP` with no falsified receipt or
      diverted bank account (e.g. `lead-005` Leslie K. Dunman, `lead-006` Kenji D.
      Oakley).
    - Respecting conflict disclosures in `disclosures/all.csv` filed on or before
      the cited entry posting date (while rejecting post-dated cover-up disclosures).
    - Preventing cleared routine AP/GL/AR clerks from transferring blame to another
      name without an independent verdict and active-actor proof.
"""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from forensics.case_ids import find_references, split_person_reference
from forensics.case_schema import normalize_header
from pbc_ai.docparse_gate import parsed_actor_roles
from pbc_ai.document_layout import account_identifiers, field_aliases, table_header

from pbc_ai.config import (
    GATE_EXPENSE_TYPOLOGIES,
    GATE_FALSIFIED_RECEIPT_MARKERS,
    GATE_POLICY_ALLOWANCE_MARKERS,
    GATE_RECEIPT_AMOUNT_TOLERANCE,
    ROUTINE_CLERK_TITLES,
)

# Roles that prove a person actively acted on a cited transaction/entry.
ACTIVE_ACTOR_ROLES: frozenset[str] = frozenset(
    {
        "requester",
        "approver",
        "receiver",
        "change_history_actor",
        "correspondence_author",
        "beneficiary_account_holder",
        "override_actor",
        "supplier_onboarder",
        "claimant",
    }
)

# Practice auto-submits. Require a documented intervention before taking that step.
INTERVENTION_ROLES = frozenset({"change_history_actor", "correspondence_author", "override_actor"})

_EMPTY_VALUE_MARKERS = frozenset({"", "-", "none", "none recorded", "n/a", "null", "unknown"})
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%B %d, %Y",
    "%b %d, %Y",
)


@dataclass(frozen=True)
class ActorEvidence:
    """Documentary evidence of how a candidate person appears on cited entries."""

    roles: tuple[str, ...] = ()
    snippets: tuple[str, ...] = ()
    passive_only_roles: tuple[str, ...] = ()
    unrecognized_layouts: tuple[str, ...] = ()

    @property
    def has_active_role(self) -> bool:
        """Return True if at least one active transactional role is proven."""
        return bool(set(self.roles) & ACTIVE_ACTOR_ROLES)


@dataclass(frozen=True)
class AccusationGateResult:
    """Deterministic allow/block decision with plain-language block reasons."""

    allowed: bool
    blocked_rules: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    actor_evidence: ActorEvidence = field(default_factory=ActorEvidence)
    matched_disclosures: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize gate outcome to a JSON-friendly dictionary."""
        return {
            "allowed": self.allowed,
            "blocked_rules": list(self.blocked_rules),
            "reasons": list(self.reasons),
            "actor_roles": list(self.actor_evidence.roles),
            "actor_snippets": list(self.actor_evidence.snippets),
            "passive_only_roles": list(self.actor_evidence.passive_only_roles),
            "actor_layout_confidence": "limited" if self.actor_evidence.unrecognized_layouts else "normal",
            "unrecognized_actor_layouts": list(self.actor_evidence.unrecognized_layouts),
            "matched_disclosures_count": len(self.matched_disclosures),
        }


def _norm(value: Any) -> str:
    """Collapse whitespace and lowercase a value for deterministic comparison."""
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _strip_paren(value: Any) -> str:
    """Remove parenthetical IDs like '(p-00019)' and normalize whitespace/casing."""
    return _norm(re.sub(r"\s*\([^)]*\)\s*", " ", str(value or "")))


def _is_empty_marker(value: str) -> bool:
    """Return True if a parsed document field value is blank or 'None recorded'."""
    return _norm(value) in _EMPTY_VALUE_MARKERS


def _parse_date(value: Any) -> date | None:
    """Parse common ISO, US, or prose dates found in Cortea ledger and PBC docs."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    if not raw or _is_empty_marker(raw):
        return None
    # Strip trailing time if ISO timestamp like "2025-01-22 10:40"
    iso_m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw)
    if iso_m:
        try:
            return date.fromisoformat(iso_m.group(1))
        except ValueError:
            pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _matches_person(
    field_text: str,
    *,
    candidate_name: str,
    candidate_person_id: str | None = None,
    candidate_employee_id: str | None = None,
) -> bool:
    """Check whether a field explicitly names the candidate by full name or ID, never surname alone."""
    if not field_text or _is_empty_marker(field_text):
        return False
    norm_field = _norm(field_text)
    stripped_field = _strip_paren(field_text)

    if candidate_person_id:
        pid = _norm(candidate_person_id)
        if pid and re.search(rf"\b{re.escape(pid)}\b", norm_field):
            return True

    if candidate_employee_id:
        emp = _norm(candidate_employee_id)
        if emp and len(emp) >= 4 and re.search(rf"\b{re.escape(emp)}\b", norm_field):
            return True

    clean_name = _strip_paren(candidate_name)
    tokens = [t for t in clean_name.split() if t]
    if len(tokens) < 2:
        # Never match single-word / surname-only strings.
        return False
    pattern = r"\b" + r"\s+".join(re.escape(tok) for tok in tokens) + r"\b"
    return bool(re.search(pattern, stripped_field))


def _has_surname_only_mention(text: str, candidate_name: str) -> bool:
    """Return True if only the candidate's surname appears in text without their full name."""
    tokens = [t for t in _strip_paren(candidate_name).split() if len(t) >= 3]
    if len(tokens) < 2:
        return False
    surname = tokens[-1]
    norm_text = _norm(text)
    full_pat = r"\b" + r"\s+".join(re.escape(t) for t in _strip_paren(candidate_name).split()) + r"\b"
    if re.search(full_pat, norm_text):
        return False
    return bool(re.search(rf"\b{re.escape(surname)}\b", norm_text))


def _doc_text_and_meta(doc: dict[str, Any]) -> tuple[str, str, str]:
    """Extract (document_id, filename, text) from either raw or prepared doc dicts."""
    doc_id = str(doc.get("document_id") or "")
    filename = str(doc.get("filename") or doc_id)
    text = ""
    for key in ("text", "extracted_text", "content", "text_excerpt"):
        val = doc.get(key)
        if isinstance(val, str) and val.strip():
            text = val
            break
    return doc_id, filename, text


def _extract_label_values(text: str, labels: Sequence[str]) -> list[str]:
    """Extract field values following labels in HTML-extracted, CSV, or plain text."""
    results: list[str] = []
    lines = [ln.strip() for ln in text.splitlines()]
    labels = field_aliases(tuple(labels))
    label_norms = [normalize_header(lbl) for lbl in labels]

    for idx, line in enumerate(lines):
        if not line:
            continue
        # Inline "Label: Value", "Label,Value", "Label | Value", or "Label .... : Value"
        for lbl in labels:
            label_pattern = r"[-_ .]*".join(map(re.escape, re.findall(r"[\w]+", lbl.replace("-", " "))))
            m = re.match(
                rf"^{label_pattern}\s*(?:\.+\s*)?(?:[:|,]|\s+-\s+)\s*(.+?)\s*\|?$",
                line,
                re.IGNORECASE,
            )
            if m:
                val = m.group(1).strip(" |")
                if val and not _is_empty_marker(val):
                    results.append(val)
            else:
                # Space-separated PDF lines like "Approved by Kofi D. Mercombe (p-00197)"
                m2 = re.match(rf"^{re.escape(lbl)}\s+([A-Z][^\n]+)$", line, re.IGNORECASE)
                if m2:
                    val = m2.group(1).strip(" |")
                    if val and not _is_empty_marker(val) and normalize_header(val) not in label_norms:
                        results.append(val)

        # Stacked label line followed by value on next non-empty, non-pipe line
        cleaned_line = re.sub(r"[\s.:|]+$", "", line)
        if normalize_header(cleaned_line) in label_norms:
            for j in range(idx + 1, min(idx + 4, len(lines))):
                nxt = lines[j].strip(" |")
                if not nxt:
                    continue
                if not _is_empty_marker(nxt):
                    results.append(nxt)
                break

    return results


def _parse_pipe_table_rows(text: str, required_headers: Sequence[str]) -> list[dict[str, str]]:
    """Parse pipe-delimited table rows extracted from CSV/HTML documents."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    req_norms = [_norm(h) for h in required_headers]
    rows: list[dict[str, str]] = []
    header_idx: int | None = None
    headers: list[str] = []
    delimiter = "|"

    def split(line: str, sep: str) -> list[str]:
        """Read a row with CSV quoting or extracted pipe cells."""
        values = line.strip("|").split("|") if sep == "|" else next(csv.reader([line], delimiter=sep))
        return [value.strip() for value in values]

    for idx, line in enumerate(lines):
        for candidate in ("|", ",", "\t"):
            if candidate not in line:
                continue
            cells = split(line, candidate)
            cell_norms = [table_header(cell, req_norms) for cell in cells]
            if all(header in cell_norms for header in req_norms):
                header_idx = idx
                headers = cell_norms
                delimiter = candidate
                break
        if header_idx is not None:
            break

    if header_idx is None:
        return rows

    for line in lines[header_idx + 1:]:
        if delimiter not in line:
            break
        cells = split(line, delimiter)
        if len(cells) < len(headers):
            cells.extend([""] * (len(headers) - len(cells)))
        row = dict(zip(headers, cells))
        if not all(_is_empty_marker(value) for value in row.values()):
            rows.append(row)
    return rows


def _extract_correspondence_senders(text: str) -> list[str]:
    """Extract only message authors/senders (never 'To:' recipients) from correspondence docs."""
    senders: list[str] = []
    lines = [ln.strip() for ln in text.splitlines()]
    for idx, line in enumerate(lines):
        if not line:
            continue
        # Cortea mail archive format: "Callum E. Northwood (p-00019) 2025-02-09 15:51"
        m = re.match(r"^(.+?\([\w.:/-]+\))\s+\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?$", line, re.IGNORECASE)
        if m:
            senders.append(m.group(1).strip())
            continue
        # Standard email format: "From: Name" or "Sender: Name"
        m_from = re.match(r"^(?:From|Sender)\s*[:\-]\s*(.+)$", line, re.IGNORECASE)
        if m_from:
            val = m_from.group(1).strip()
            if val and not _is_empty_marker(val):
                senders.append(val)
    return senders


def extract_actor_evidence(
    candidate_name: str,
    documents: Sequence[dict[str, Any]],
    *,
    candidate_person_id: str | None = None,
    candidate_employee_id: str | None = None,
    company_name: str = "",
    extracted_claims_by_doc: dict[str, dict[str, Any]] | None = None,
) -> ActorEvidence:
    """Inspect PBC documents to determine whether the candidate actively acted on the cited entries.

    Only explicit actions count (requester, approver, receiver/acceptor, change-history actor,
    override actor, supplier onboarder, claimant, correspondence author, or beneficiary account
    holder). Passive registry ownership (shareholder/member/director) or surname-only mentions
    are recorded separately in `passive_only_roles` and never satisfy the active-actor rule.
    """
    roles: list[str] = []
    snippets: list[str] = []
    passive_roles: list[str] = []

    def _add_role(role: str, snippet: str) -> None:
        if role not in roles:
            roles.append(role)
        if snippet and snippet not in snippets and len(snippets) < 12:
            snippets.append(snippet)

    def _add_passive(role: str) -> None:
        if role not in passive_roles:
            passive_roles.append(role)

    def _hit(val: str) -> bool:
        return _matches_person(
            val,
            candidate_name=candidate_name,
            candidate_person_id=candidate_person_id,
            candidate_employee_id=candidate_employee_id,
        )

    all_texts: list[str] = []
    unknown_layouts: list[str] = []
    actor_bearing = (
        "approval_record", "claim_form", "entry_change_history", "entry_correspondence",
        "goods_receipt", "purchase_order", "registry_extract", "vendor_change_history", "vendor_master",
    )
    recognizable_fields = (
        "Requested by", "Requester", "Approved by", "Approver", "Accepted by", "Receiver",
        "Changed by", "Supplier onboarded by", "Claimant", "Account holder", "Signed", "Sender",
        "Duplicate check overridden by", "Billing release overridden by",
    )

    use_docparse = os.environ.get("AUDIT_CLUE_DOCPARSE_ACTORS", "").strip() == "1"
    for doc in documents:
        if use_docparse:
            typed_roles = parsed_actor_roles(doc, candidate_name, candidate_person_id, candidate_employee_id)
            if typed_roles:
                for role, snippet in typed_roles:
                    if role in ACTIVE_ACTOR_ROLES:
                        _add_role(role, snippet)
                    else:
                        _add_passive(role)
                continue
        doc_id, filename, text = _doc_text_and_meta(doc)
        fn_low = filename.lower()
        doc_type = str(doc.get("document_type") or "").lower()
        doc_type_hint = f"{fn_low} {doc_type}"
        expected_actor_layout = any(kind in doc_type_hint for kind in actor_bearing)
        if not text:
            if expected_actor_layout:
                unknown_layouts.append(doc_id or filename)
            continue
        all_texts.append(text)
        is_registry = "registry_extract" in doc_type_hint or "company registry extract" in text.lower()
        is_personnel = "personnel_file" in fn_low or "personnel file" in text.lower()

        # 1. Registry extract: strictly passive ownership/directorship, never active action.
        if is_registry:
            holders = _parse_pipe_table_rows(text, ["name", "holding"])
            officers = _parse_pipe_table_rows(text, ["name", "role"])
            if not (holders or officers):
                unknown_layouts.append(doc_id or filename)
            for row in holders:
                if _hit(row.get("name", "")):
                    _add_passive("shareholder")
            for row in officers:
                if _hit(row.get("name", "")):
                    _add_passive("director_or_officer")
            continue

        # Skip personnel_file for active-actor attribution (it's HR profile metadata, not a transaction action).
        if is_personnel:
            continue

        if expected_actor_layout and not (
            _extract_label_values(text, recognizable_fields)
            or _parse_pipe_table_rows(text, ["changed at", "changed by"])
            or _parse_pipe_table_rows(text, ["hr action", "approved by"])
            or _extract_correspondence_senders(text)
        ):
            unknown_layouts.append(doc_id or filename)

        # 2. Requester / Claimant
        for val in _extract_label_values(text, ("Requested by", "Requester", "Requisitioner")):
            if _hit(val):
                _add_role("requester", f"{filename}: Requested by {val}")

        if "claim_form" in doc_type_hint or "expense claim form" in text.lower():
            for val in _extract_label_values(text, ("Claimant",)):
                if _hit(val):
                    _add_role("claimant", f"{filename}: Claimant {val}")

        # 3. Approver / Authorizer / Signer
        for val in _extract_label_values(
            text,
            (
                "Approved by",
                "Approver",
                "Authorized by",
                "Authorised by",
                "Approval recorded by",
                "Signed by",
                "Signed",
            ),
        ):
            if _hit(val):
                _add_role("approver", f"{filename}: Approved/Signed by {val}")

        for signature in re.finditer(r"(?im)^Signed for [^:\n]+:\s*(.+)$", text):
            if _hit(signature[1]):
                _add_role("approver", f"{filename}: Company signature by {signature[1]}")

        # 4. Receiver / Goods Acceptor
        for val in _extract_label_values(
            text,
            ("Accepted by", "Received by", "Receiver", "Goods received by", "Delivery signed by"),
        ):
            if _hit(val):
                _add_role("receiver", f"{filename}: Accepted/Received by {val}")
        for row in _parse_pipe_table_rows(text, ["stores log entry", "logged by"]):
            if _hit(row.get("logged by", "")):
                _add_role("receiver", f"{filename}: Stores log logged by {row.get('logged by')}")

        # 5. Change-history actor, supplier onboarder, and override actors
        for row in _parse_pipe_table_rows(text, ["changed at", "changed by"]):
            changer = row.get("changed by", "")
            if _hit(changer):
                fld = row.get("field", "")
                new_v = row.get("new value", "")
                _add_role("change_history_actor", f"{filename}: Changed by {changer} ({fld} -> {new_v})")

        for row in _parse_pipe_table_rows(text, ["hr action", "approved by"]):
            approver = row.get("approved by", "")
            if _hit(approver):
                _add_role("change_history_actor", f"{filename}: HR action approved by {approver}")

        for val in _extract_label_values(text, ("Supplier onboarded by",)):
            if _hit(val):
                _add_role("supplier_onboarder", f"{filename}: Supplier onboarded by {val}")

        for val in _extract_label_values(
            text,
            (
                "Duplicate check overridden by",
                "Billing release overridden by",
                "Beneficiary account keyed manually by",
                "Account entered on that payment by",
            ),
        ):
            if _hit(val):
                _add_role("override_actor", f"{filename}: Override/keyed by {val}")

        # 6. Author of instructing correspondence (sender only, never recipient)
        for sender in _extract_correspondence_senders(text):
            if _hit(sender):
                _add_role("correspondence_author", f"{filename}: Message authored by {sender}")

        # 7. Beneficiary account holder
        for val in _extract_label_values(
            text,
            ("Account holder", "Payee name as keyed", "Beneficiary name"),
        ):
            if "payment_confirmation" in fn_low and company_name and _norm(val) == _norm(company_name):
                continue
            if _hit(val):
                _add_role("beneficiary_account_holder", f"{filename}: Beneficiary/account holder {val}")

        for row in _parse_pipe_table_rows(text, ["date", "journal entry", "counterparty"]):
            cp = row.get("counterparty", "")
            if _hit(cp):
                _add_role("beneficiary_account_holder", f"{filename}: Bank statement counterparty {cp}")

        # 8. Optional structured extracted claims (never beneficial_owner, and must appear in doc text)
        if extracted_claims_by_doc and doc_id in extracted_claims_by_doc:
            claims = extracted_claims_by_doc[doc_id] or {}
            for claim_key, role_name in (
                ("requester", "requester"),
                ("approver", "approver"),
                ("receiver", "receiver"),
            ):
                claim_val = str(claims.get(claim_key) or "").strip()
                if claim_val and _hit(claim_val) and _matches_person(
                    text,
                    candidate_name=candidate_name,
                    candidate_person_id=candidate_person_id,
                    candidate_employee_id=candidate_employee_id,
                ):
                    _add_role(role_name, f"{filename}: Extracted {claim_key} {claim_val}")

    if not roles and all_texts:
        combined = "\n".join(all_texts)
        if _has_surname_only_mention(combined, candidate_name):
            _add_passive("surname_only")

    return ActorEvidence(
        roles=tuple(roles),
        snippets=tuple(snippets),
        passive_only_roles=tuple(passive_roles),
        unrecognized_layouts=tuple(dict.fromkeys(unknown_layouts)),
    )


def _extract_money_amount(text: str) -> float | None:
    """Parse a currency amount string like 'USD 493.00' or '2,115.63'."""
    m = re.search(r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)", str(text or ""))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _check_pol_exp_travel_allowance(
    lead: dict[str, Any],
    documents: Sequence[dict[str, Any]],
    *,
    candidate_name: str,
    candidate_person_id: str | None = None,
) -> tuple[bool, str | None]:
    """Return (should_block, reason) for compliant POL-EXP daily travel allowance claims.

    Blocks expense-pattern accusations when every cited claim form is a manager-approved
    daily travel allowance under POL-EXP with no falsified receipt and no diverted bank
    account. Never blocks if the employee self-approved, tampered with receipts, or
    routed funds to an unregistered/unrelated bank account.
    """
    typologies = {_norm(t) for t in (lead.get("typologies") or [])}
    is_expense_lead = bool(typologies & GATE_EXPENSE_TYPOLOGIES) or any("expense" in t for t in typologies)

    claim_forms: list[tuple[str, str]] = []
    receipt_docs: list[tuple[str, str]] = []
    personnel_docs: list[tuple[str, str]] = []
    account_holder_docs: list[tuple[str, str]] = []
    bank_stmt_docs: list[tuple[str, str]] = []
    change_history_docs: list[tuple[str, str]] = []
    all_texts_low: list[str] = []

    for doc in documents:
        _, filename, text = _doc_text_and_meta(doc)
        if not text:
            continue
        fn_low = filename.lower()
        txt_low = text.lower()
        all_texts_low.append(txt_low)
        if "claim_form" in fn_low or "expense claim form" in txt_low:
            claim_forms.append((filename, text))
        if "expense_receipt" in fn_low or ("receipt no." in txt_low and "claim" not in fn_low):
            receipt_docs.append((filename, text))
        if "personnel_file" in fn_low or "personnel file" in txt_low:
            personnel_docs.append((filename, text))
        if "account_holder" in fn_low or "bank details on file" in txt_low or "payee_setup" in fn_low:
            account_holder_docs.append((filename, text))
        if "bank_statement" in fn_low or "account statement extract" in txt_low:
            bank_stmt_docs.append((filename, text))
        if "entry_change_history" in fn_low or "change history about a ledger entry" in txt_low:
            change_history_docs.append((filename, text))

    if not claim_forms:
        return False, None
    if not is_expense_lead and not claim_forms:
        return False, None

    # 1. Inspect every claim form line item to confirm it is a POL-EXP travel allowance.
    reimbursed_accounts: set[str] = set()
    claimed_line_amounts: list[float] = []
    all_lines_are_policy_allowance = True
    any_allowance_line = False
    self_approved = False
    claimants: set[str] = set()

    for _, text in claim_forms:
        claimant_vals = _extract_label_values(text, ("Claimant",))
        approver_vals = _extract_label_values(text, ("Approved by",))
        acct_vals = _extract_label_values(text, ("Reimbursed to account",))
        for av in acct_vals:
            for acct_m in account_identifiers(av):
                reimbursed_accounts.add(acct_m.upper())
        for cv in claimant_vals:
            claimants.add(_strip_paren(cv))
            for apv in approver_vals:
                if _strip_paren(cv) and _strip_paren(cv) == _strip_paren(apv):
                    self_approved = True

        line_rows = _parse_pipe_table_rows(text, ["category", "merchant", "claimed"])
        if line_rows:
            for row in line_rows:
                # Skip table footer/summary rows such as "Total claimed | USD 493.00 |".
                first_col = _norm(row.get("line") or next(iter(row.values()), ""))
                if first_col.startswith("total"):
                    continue
                row_blob = " ".join(
                    [row.get("category", ""), row.get("merchant", ""), row.get("note", "")]
                ).lower()
                amt = _extract_money_amount(row.get("claimed", ""))
                if amt is not None:
                    claimed_line_amounts.append(amt)
                if any(marker in row_blob for marker in GATE_POLICY_ALLOWANCE_MARKERS):
                    any_allowance_line = True
                else:
                    all_lines_are_policy_allowance = False
        else:
            txt_low = text.lower()
            has_allowance = "daily travel allowance" in txt_low and (
                "allowance per travel policy" in txt_low or "no receipt required" in txt_low
            )
            if has_allowance:
                any_allowance_line = True
            else:
                all_lines_are_policy_allowance = False

    if not (any_allowance_line and all_lines_are_policy_allowance):
        return False, None

    if self_approved:
        return False, None

    # 2. Check for falsified receipt evidence in actual PBC documents.
    combined_doc_low = "\n".join(all_texts_low)
    if any(marker in combined_doc_low for marker in GATE_FALSIFIED_RECEIPT_MARKERS):
        return False, None

    for _, rtext in receipt_docs:
        totals = _extract_label_values(rtext, ("Total", "Amount", "Total due"))
        receipt_amt = _extract_money_amount(totals[-1]) if totals else None
        if receipt_amt is not None and claimed_line_amounts:
            if not any(abs(receipt_amt - c_amt) <= GATE_RECEIPT_AMOUNT_TOLERANCE for c_amt in claimed_line_amounts):
                # Receipt amount does not match any claimed line amount -> possible falsification.
                return False, None

    # 3. Check for diverted bank account against personnel_file & account_holder records.
    for _, btext in bank_stmt_docs:
        for row in _parse_pipe_table_rows(btext, ["date", "journal entry", "account"]):
            if "expense" in _norm(row.get("description", "")):
                for acct_m in account_identifiers(row.get("account", "")):
                    reimbursed_accounts.add(acct_m.upper())

    registered_accounts: set[str] = set()
    allowed_holders: set[str] = set(claimants)
    if candidate_name:
        allowed_holders.add(_strip_paren(candidate_name))
    home_addresses: set[str] = set()

    for _, ptext in personnel_docs:
        for acct_val in _extract_label_values(ptext, ("Payroll account", "Expense reimbursement account")):
            for acct_m in account_identifiers(acct_val):
                registered_accounts.add(acct_m.upper())
        for emp_val in _extract_label_values(ptext, ("Employee",)):
            allowed_holders.add(_strip_paren(emp_val))
        for addr_val in _extract_label_values(ptext, ("Home address",)):
            if not _is_empty_marker(addr_val):
                home_addresses.add(_norm(addr_val))
        for row in _parse_pipe_table_rows(ptext, ["contact", "relationship"]):
            cname = _strip_paren(row.get("contact", ""))
            if cname and not _is_empty_marker(cname):
                allowed_holders.add(cname)

    # Check if reimbursement went to an unregistered account when personnel_file lists accounts.
    if reimbursed_accounts and registered_accounts:
        if not reimbursed_accounts.issubset(registered_accounts):
            return False, None

    # Check account_holder / payee_setup for the reimbursed accounts.
    for _, htext in account_holder_docs:
        doc_accts = set().union(*[
            account_identifiers(value)
            for value in _extract_label_values(htext, ("Account", "Bank account", "Account ID", "Account number"))
        ])
        doc_accts.update(find_references(htext.upper(), reimbursed_accounts))
        if reimbursed_accounts and doc_accts and not (doc_accts & reimbursed_accounts):
            continue
        holders = _extract_label_values(htext, ("Account holder", "Payee name as keyed"))
        for holder in holders:
            h_norm = _strip_paren(holder)
            if not h_norm:
                continue
            if h_norm not in allowed_holders:
                # Unknown third-party holder not listed as employee or household contact -> diverted!
                return False, None

    # Check change history for bank diversion (someone else changing account, or changing to unregistered acct).
    for _, ctext in change_history_docs:
        for row in _parse_pipe_table_rows(ctext, ["changed at", "changed by", "field"]):
            fld = _norm(row.get("field", ""))
            if "bank" not in fld and "account" not in fld:
                continue
            changer = row.get("changed by", "")
            old_v = _norm(row.get("old value", ""))
            new_v = row.get("new value", "").strip().upper()
            changer_is_candidate = _matches_person(
                changer,
                candidate_name=candidate_name,
                candidate_person_id=candidate_person_id,
            )
            if registered_accounts and new_v and account_identifiers(new_v) - registered_accounts:
                return False, None
            if not changer_is_candidate and not _is_empty_marker(changer):
                # Someone else altered the bank account on file -> suspicious diversion.
                return False, None
            if old_v not in _EMPTY_VALUE_MARKERS and account_identifiers(old_v) and not registered_accounts:
                return False, None

    return (
        True,
        (
            f"Expense claim for {candidate_name} is a manager-approved daily travel allowance "
            "permitted under POL-EXP without receipts, paid to a registered employee/household "
            "account with no falsified receipt or diverted bank account."
        ),
    )


def _extract_posting_dates(
    lead: dict[str, Any],
    documents: Sequence[dict[str, Any]],
    ledger_rows: Sequence[dict[str, Any]],
) -> list[date]:
    """Collect posting/transaction dates for the cited entries."""
    dates: list[date] = []
    for row in ledger_rows:
        dt = _parse_date(row.get("Posting date") or row.get("posting_date"))
        if dt:
            dates.append(dt)

    if not dates:
        for key in ("posting_date", "transaction_date"):
            dt = _parse_date(lead.get(key))
            if dt:
                dates.append(dt)
        for raw_dt in lead.get("posting_dates") or []:
            dt = _parse_date(raw_dt)
            if dt:
                dates.append(dt)

    if not dates:
        for doc in documents:
            _, _, text = _doc_text_and_meta(doc)
            if not text:
                continue
            for val in _extract_label_values(
                text,
                ("Posting date", "Invoice date", "Submitted on", "Order date", "Payment date", "Value date"),
            ):
                dt = _parse_date(val)
                if dt:
                    dates.append(dt)
    return sorted(set(dates))


def _check_prior_disclosure(
    lead: dict[str, Any],
    candidate_name: str,
    disclosures: Sequence[dict[str, Any]],
    *,
    candidate_person_id: str | None = None,
    documents: Sequence[dict[str, Any]] = (),
    ledger_rows: Sequence[dict[str, Any]] = (),
) -> tuple[bool, list[dict[str, Any]], str | None]:
    """Check whether a matching disclosure in disclosures/all.csv was filed before the posting date."""
    if not disclosures:
        return False, [], None

    cand_name_norm = _strip_paren(candidate_name)
    cand_pid_norm = _norm(candidate_person_id)
    primary = lead.get("primary_person") or {}
    if not cand_pid_norm and _strip_paren(primary.get("name")) == cand_name_norm:
        cand_pid_norm = _norm(primary.get("person_id"))

    entity_id = _norm(lead.get("entity_id"))
    entity_name = _norm(lead.get("entity_name"))
    doc_blob = "\n".join(_doc_text_and_meta(d)[2] for d in documents).lower()
    posting_dates = _extract_posting_dates(lead, documents, ledger_rows)
    earliest_posting = posting_dates[0] if posting_dates else None

    matched_prior: list[dict[str, Any]] = []
    for row in disclosures:
        if not isinstance(row, dict):
            continue
        emp_raw = str(row.get("Employee") or row.get("employee") or row.get("employee_name") or "")
        row_pid = _norm(row.get("person_id") or split_person_reference(emp_raw)[1])
        row_name = _strip_paren(row.get("employee_name") or emp_raw)

        person_match = (cand_pid_norm and row_pid and cand_pid_norm == row_pid) or (
            cand_name_norm and row_name and cand_name_norm == row_name
        )
        if not person_match:
            continue

        sup_id = _norm(row.get("Supplier ID") or row.get("supplier_id"))
        sup_name = _norm(row.get("Supplier") or row.get("supplier"))
        nature = _norm(row.get("Nature") or row.get("nature"))
        mentioned_entities = [_norm(e) for e in (row.get("mentioned_entities") or []) if e]

        entity_match = False
        if entity_id and sup_id and sup_id not in _EMPTY_VALUE_MARKERS and entity_id == sup_id:
            entity_match = True
        elif entity_name and sup_name and sup_name not in _EMPTY_VALUE_MARKERS:
            if entity_name in sup_name or sup_name in entity_name:
                entity_match = True
        elif any(
            me and me not in _EMPTY_VALUE_MARKERS and (me in doc_blob or (entity_name and (me in entity_name or entity_name in me)))
            for me in mentioned_entities
        ):
            entity_match = True
        elif sup_name and sup_name not in _EMPTY_VALUE_MARKERS and sup_name in doc_blob:
            entity_match = True
        elif entity_name and nature and sup_name not in _EMPTY_VALUE_MARKERS:
            tokens = [t for t in re.split(r"[^a-z0-9]+", entity_name) if len(t) >= 4]
            if tokens and any(tok in nature for tok in tokens):
                entity_match = True
        elif sup_id in _EMPTY_VALUE_MARKERS and sup_name in _EMPTY_VALUE_MARKERS:
            if entity_id.startswith("customer") and "customer" in nature:
                entity_match = True
            elif not entity_id and not entity_name and nature:
                entity_match = True

        if not entity_match:
            continue

        filed_dt = _parse_date(row.get("Filed on") or row.get("filed_on"))
        if earliest_posting is not None and filed_dt is not None:
            # Disclosure must be filed on or before the cited entry posting date.
            if filed_dt > earliest_posting:
                continue

        matched_prior.append(row)

    if not matched_prior:
        return False, [], None

    first = matched_prior[0]
    filed_str = str(first.get("Filed on") or first.get("filed_on") or "on file")
    nature_str = str(first.get("Nature") or first.get("nature") or "disclosed interest")
    if earliest_posting is not None:
        reason = (
            f"{candidate_name} filed a matching conflict disclosure in disclosures/all.csv "
            f"on {filed_str} ({nature_str}), before the cited posting date {earliest_posting.isoformat()}."
        )
    else:
        reason = (
            f"{candidate_name} has a matching conflict disclosure on file in disclosures/all.csv "
            f"({filed_str}: {nature_str})."
        )
    return True, matched_prior, reason


def _is_routine_clerk_candidate(
    lead: dict[str, Any],
    candidate_name: str,
    candidate_title: str | None = None,
) -> bool:
    """Return True if the candidate holds a routine AP/GL/AR/payroll clerk role."""
    if candidate_title:
        norm_title = _norm(candidate_title)
        if any(marker in norm_title for marker in ROUTINE_CLERK_TITLES):
            return True

    cand_norm = _strip_paren(candidate_name)
    primary = lead.get("primary_person") or {}
    if _strip_paren(primary.get("name")) == cand_norm:
        if any(marker in _norm(primary.get("title")) for marker in ROUTINE_CLERK_TITLES):
            return True

    for rp in lead.get("related_people") or []:
        if not isinstance(rp, dict):
            continue
        if _strip_paren(rp.get("name")) != cand_norm:
            continue
        role = _norm(rp.get("role"))
        title = _norm(rp.get("title"))
        note = _norm(rp.get("note"))
        if (
            "clerk" in role
            or "posted ap line only" in note
            or any(marker in title for marker in ROUTINE_CLERK_TITLES)
        ):
            return True

    warning = str(lead.get("ap_clerk_trap_warning") or "")
    if warning and cand_norm and cand_norm in _norm(warning):
        return True

    return False


def evaluate_accusation_gate(
    *,
    lead: dict[str, Any],
    candidate_name: str | None,
    documents: Sequence[dict[str, Any]],
    disclosures: Sequence[dict[str, Any]] = (),
    ledger_rows: Sequence[dict[str, Any]] = (),
    candidate_person_id: str | None = None,
    candidate_employee_id: str | None = None,
    candidate_title: str | None = None,
    model_flagged_routine_clerk: bool = False,
    extracted_claims_by_doc: dict[str, dict[str, Any]] | None = None,
    require_documented_intervention: bool = False,
) -> AccusationGateResult:
    """Run all deterministic accusation rules after a model verdict.

    Rules enforced:
    1. Active actor proof: documents must show the candidate acting on the cited entries
       (requester, approver, receiver, change-history actor, override actor, supplier
       onboarder, claimant, correspondence author, or beneficiary account holder) — never
       passive registry ownership or surname alone.
    2. POL-EXP travel allowance: block expense-pattern accusations when the claim is a
       manager-approved policy travel allowance with no falsified receipt or diverted bank
       account.
    3. Prior disclosure: block accusations covered by a matching `disclosures/all.csv`
       entry filed on or before the cited posting date.
    4. Routine clerk protection: block accusing a routine AP/GL/AR/payroll clerk when
       flagged clerk-only or lacking direct non-posting actor evidence.

    Every block records a plain-language reason in `result.reasons`.
    """
    clean_name = str(candidate_name or "").strip()
    if not clean_name:
        return AccusationGateResult(
            allowed=False,
            blocked_rules=("missing_candidate",),
            reasons=("No accused person was named by the model verdict.",),
        )

    if not documents:
        return AccusationGateResult(
            allowed=False,
            blocked_rules=("missing_documents",),
            reasons=(f"Cannot accuse {clean_name} without PBC source documents to verify.",),
        )

    blocked_rules: list[str] = []
    reasons: list[str] = []

    actor_ev = extract_actor_evidence(
        clean_name,
        documents,
        candidate_person_id=candidate_person_id,
        candidate_employee_id=candidate_employee_id,
        extracted_claims_by_doc=extracted_claims_by_doc,
        company_name=next((str(row["Company"]) for row in ledger_rows if row.get("Company")), ""),
    )

    if actor_ev.unrecognized_layouts:
        reasons.append(
            "Actor evidence is incomplete because these document layouts could not be read: "
            + ", ".join(actor_ev.unrecognized_layouts) + "."
        )

    # Rule 1: Active actor requirement (never ownership or surname alone).
    if not actor_ev.has_active_role:
        blocked_rules.append("no_active_actor")
        if "shareholder" in actor_ev.passive_only_roles or "director_or_officer" in actor_ev.passive_only_roles:
            reasons.append(
                f"{clean_name} appears only as a passive shareholder or officer in company registry records, "
                "with no documented role acting on the cited entries (requester, approver, receiver, "
                "change-history actor, correspondence author, or beneficiary account holder)."
            )
        elif "surname_only" in actor_ev.passive_only_roles:
            reasons.append(
                f"{clean_name} is not named by full name or ID as an actor on the cited entries "
                "(a shared surname alone cannot support an accusation)."
            )
        else:
            reasons.append(
                f"Documents do not show {clean_name} acting on the cited entries as requester, approver, "
                "receiver, change-history actor, correspondence author, or beneficiary account holder."
            )

    if require_documented_intervention and actor_ev.has_active_role and INTERVENTION_ROLES.isdisjoint(actor_ev.roles):
        blocked_rules.append("routine_participation_only")
        reasons.append(
            f"Documents show {clean_name} participating in the transaction, but record no change, instruction, or override by that person."
        )

    # Rule 2: POL-EXP policy travel allowance check.
    allowance_blocked, allowance_reason = _check_pol_exp_travel_allowance(
        lead,
        documents,
        candidate_name=clean_name,
        candidate_person_id=candidate_person_id,
    )
    if allowance_blocked and allowance_reason:
        blocked_rules.append("pol_exp_allowance")
        reasons.append(allowance_reason)

    # Rule 3: Conflict disclosure filed on or before the posting date.
    disclosure_blocked, matched_disclosures, disclosure_reason = _check_prior_disclosure(
        lead,
        clean_name,
        disclosures,
        candidate_person_id=candidate_person_id,
        documents=documents,
        ledger_rows=ledger_rows,
    )
    if disclosure_blocked and disclosure_reason:
        blocked_rules.append("prior_disclosure")
        reasons.append(disclosure_reason)

    # Rule 4: Routine clerk protection (never accuse on routine ledger posting alone).
    is_clerk = _is_routine_clerk_candidate(lead, clean_name, candidate_title=candidate_title)
    if model_flagged_routine_clerk:
        blocked_rules.append("routine_clerk_cleared")
        reasons.append(
            f"{clean_name} was flagged as acting only as a routine clerk; routine posting is not grounds for accusation."
        )
    elif is_clerk and not actor_ev.has_active_role:
        blocked_rules.append("routine_clerk_cleared")
        reasons.append(
            f"{clean_name} holds a routine AP/GL/AR clerk role and documents show no direct action beyond routine posting."
        )

    return AccusationGateResult(
        allowed=not blocked_rules,
        blocked_rules=tuple(dict.fromkeys(blocked_rules)),
        reasons=tuple(dict.fromkeys(reasons)),
        actor_evidence=actor_ev,
        matched_disclosures=tuple(matched_disclosures),
    )
