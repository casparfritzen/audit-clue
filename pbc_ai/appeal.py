"""Adversarial Appeal Court for Audit Clue clearances (Prosecutor) and accusations (Defence).

Overview:
    Challenges every clearance and every gate-allowed accusation against concrete,
    provenance-backed facts before a lead is finalized. Reads only already-held
    PBC documents, `pbc_ai.docparse` typed facts, free corporate records
    (delegations with dates/scope, authority limits, access rights, disclosures
    with filing dates, and case policies), optional `forensics.person_screen`
    uncovered actions, and the other ledger entries belonging to the same lead.
    Zero case-specific names, IDs, entry numbers, accounts, or policy wording
    are hardcoded.

Use Cases:
    - Prosecutor pass (`run_prosecutor_appeal`): tests a lead's stated clearing
      reason against deterministic factual checks (delegation date/scope/amount
      across every entry of the lead, disclosure timing and active role, policy
      allowance conditions and contradictions, clerk instruction chain, contract
      clause coverage, and decisive document completeness). Returns `upheld`,
      `overturned` (with contradicting fact, document ID, and candidate sent back
      to `evaluate_accusation_gate`), or `needs_one_more_document` (naming a
      single linked entry and document type). Optional Gemini free-text check
      runs only after deterministic checks on substantive prose, and every model
      claim is strictly verified against typed facts and verbatim quotes.
    - Defence pass (`run_defence_appeal`): tests every gate-allowed accusation
      for exonerating facts (prior disclosure, valid delegation, compliant policy
      allowance, bona fide reversal/void, clerk following documented instruction,
      or valid contract clause). Returns `upheld` or `downgraded` and never
      creates a new accusation.
    - Single call-site integration (`apply_appeal_court`) for `practice_loop.py`,
      `final_run.py`, and `replay_eval.py`.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from google.genai import types
from pydantic import BaseModel, Field

from forensics.case_ids import split_person_reference
from pbc_ai.accusation_gate import (
    AccusationGateResult,
    evaluate_accusation_gate,
    extract_actor_evidence,
)
from pbc_ai.config import (
    APPEAL_FREE_TEXT_MAX_CHARS,
    APPEAL_MAX_EXTRA_UNITS_PER_LEAD,
    GEMINI_BACKOFF_BASE_SECONDS,
    GEMINI_BACKOFF_MAX_SECONDS,
    GEMINI_FALLBACK_MODEL,
    GEMINI_LAST_FALLBACK_MODEL,
    GEMINI_MAX_RESPONSE_TOKENS,
    GEMINI_PRIMARY_MODEL,
    GEMINI_TEMPERATURE,
    GEMINI_THINKING_BUDGET,
    ROUTINE_CLERK_TITLES,
)
from pbc_ai.docparse import (
    BundleAnalysis,
    Fact,
    PersonRef,
    analyze_bundle,
    infer_doc_type,
    parse_bundle,
)
from pbc_ai.docparse.types import clean_text, parse_date, parse_decimal
from pbc_ai.gemini_verifier import (
    _is_model_unavailable_error,
    _is_transient_gemini_error,
    extract_document_text,
)

# Optional import of person_screen helpers when available on the branch.
try:
    from forensics.person_screen import (
        _delegation_scope_covers as _ps_delegation_scope_covers,
        _is_external_disbursement_memo as _ps_is_external_disbursement_memo,
        run_person_screen as _ps_run_person_screen,
    )
except Exception:  # pragma: no cover - graceful degradation if person_screen absent
    _ps_delegation_scope_covers = None
    _ps_is_external_disbursement_memo = None
    _ps_run_person_screen = None


# ---------------------------------------------------------------------------
# Constants (generic domain keywords only; zero case-specific identifiers)
# ---------------------------------------------------------------------------

_EMPTY_MARKERS: frozenset[str] = frozenset(
    {"", "-", "none", "none recorded", "n/a", "null", "unknown"}
)

_DELEGATION_TYPOLOGIES: frozenset[str] = frozenset(
    {
        "sod_self_approval",
        "delegation_bypass",
        "authority_limit_breach",
        "authority_limit_no_delegation",
        "authority_scope_breach",
        "authority_bypass",
        "delegation_covered_approval",
        "uncovered_authority",
        "unauthorized_manual_wire",
        "wire_outside_delegation",
        "unauthorized_authority_override",
    }
)

_EXPENSE_TYPOLOGIES: frozenset[str] = frozenset(
    {
        "expense_threshold_structuring",
        "expense_structuring",
        "expense_fraud",
        "expense_claim_anomaly",
        "falsified_expense_claims",
        "falsified_expense_receipts",
    }
)

_REVENUE_CONTRACT_TYPOLOGIES: frozenset[str] = frozenset(
    {
        "revenue_cutoff_manipulation",
        "revenue_cutoff_reversal",
        "premature_revenue_cutoff",
        "early_revenue",
        "fast_pay_terms_violation",
        "staged_billing_milestone",
        "advance_billing_contract",
    }
)

_NARROW_CLOSE_SCOPE_TOKENS: tuple[str, ...] = (
    "period-end",
    "period end",
    "month-end",
    "month end",
    "year-end",
    "year end",
    "close",
)

_BROAD_DELEGATION_SCOPE_TOKENS: tuple[str, ...] = (
    "all",
    "any",
    "full",
    "general",
    "standing",
    "controller cover",
    "unrestricted",
)

_EXTERNAL_PAYMENT_TOKENS: tuple[str, ...] = (
    "wire payment",
    "wire transfer",
    "settlement of account",
    "monthly retainer",
    "retainer",
    "per agreement",
    "ap pymt",
    "supplier payment",
    "direct wire",
    "off-cycle",
)

_POLICY_CONTRADICTION_RE = re.compile(
    r"\b("
    r"cancell?ed\s+(?:trip|flight|travel|conference|hotel|booking|event)|"
    r"(?:trip|flight|travel|conference|event)\s+(?:was\s+)?cancell?ed|"
    r"did\s+not\s+(?:travel|attend)|never\s+travelled|never\s+traveled|"
    r"forged\s+receipt|altered\s+receipt|fabricated\s+receipt|fake\s+receipt|"
    r"tampered\s+receipt|duplicate\s+receipt|falsified\s+receipt|receipt\s+mismatch|"
    r"personal\s+expense\s+disguised"
    r")\b",
    re.IGNORECASE,
)

_REVERSAL_VOID_RE = re.compile(
    r"\b("
    r"void(?:ed)?\s+duplicate|duplicate\s+(?:posting|keying|entry)\s+(?:caught|voided|corrected|reversed)|"
    r"posted\s+void\s+reversal|caught\s+duplicate|clerical\s+(?:error|duplicate)|"
    r"revers(?:al|ed)\s+before\s+payment|refunded\s+in\s+full|"
    r"goods\s+returned\s+.*reinstat|inventory\s+reinstat"
    r")\b",
    re.IGNORECASE,
)

_EXPECTED_DECISIVE_DOCS_BY_SOURCE: dict[str, tuple[str, ...]] = {
    "general": ("journal_voucher", "entry_change_history", "wire_instruction", "registry_extract", "account_holder"),
    "accounts payable": ("entry_change_history", "entry_correspondence", "vendor_master", "account_holder", "registry_extract"),
    "cash disbursements": ("entry_change_history", "entry_correspondence", "payment_instruction", "account_holder", "vendor_master"),
    "expense claims": ("claim_form", "personnel_file", "account_holder", "entry_change_history"),
    "sales": ("sales_order", "dispatch_record", "contract_file", "entry_change_history", "entry_correspondence"),
    "payroll": ("personnel_file", "entry_change_history", "account_holder"),
    "inventory": ("stock_count_sheet", "entry_change_history", "entry_correspondence"),
}

_AMOUNT_TOLERANCE = Decimal("0.01")
_APPROVED_AS_PID_RE = re.compile(r"\bapproved\s+as\s+(p-\d+|emp[-_]?\d+|\d{4,})\b", re.IGNORECASE)
_BANK_CHANGE_HEADER_RE = re.compile(r"payroll\s+bank\s+detail\s+change\s+history", re.IGNORECASE)


def _norm_address(value: Any) -> str:
    """Normalize a street address for deterministic matching (ignoring case and punctuation)."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
    return "" if cleaned in _EMPTY_MARKERS or len(cleaned) < 8 else cleaned


def _parse_bank_change_history_docs(documents: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse payroll `bank_change_history` CSV documents into structured old/new account records."""
    parsed_rows: list[dict[str, Any]] = []
    for doc in documents:
        did = str(doc.get("document_id") or "")
        fn = str(doc.get("filename") or did)
        txt = str(doc.get("extracted_text") or doc.get("text") or "")
        if not txt:
            continue
        if "bank_change_history" not in fn.lower() and not _BANK_CHANGE_HEADER_RE.search(txt):
            continue
        name = ""
        person_id = ""
        employee_id = ""
        accounts: list[tuple[str, str, str]] = []  # (kind, acct, changed_on)
        in_table = False
        headers: list[str] = []
        for raw_line in txt.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = [p.strip() for p in (line.split("|") if "|" in line else line.split(","))]
            if not in_table:
                if len(parts) >= 2:
                    k_low = _norm(parts[0])
                    v = parts[1].strip()
                    if k_low == "name" and not name:
                        name = v
                    elif k_low in {"person id", "person_id"} and not person_id:
                        person_id = v
                    elif k_low in {"employee number", "employee no", "employee_id"} and not employee_id:
                        employee_id = v
                norm_parts = [_norm(p) for p in parts]
                if "old account" in norm_parts and "new account" in norm_parts:
                    in_table = True
                    headers = norm_parts
                continue
            if len(parts) < len(headers):
                parts.extend([""] * (len(headers) - len(parts)))
            row_map = dict(zip(headers, parts))
            changed_on = row_map.get("changed on", "")
            for kind_col, label in (("old account", "former_payroll_account"), ("new account", "payroll_account")):
                acct = row_map.get(kind_col, "").strip().upper()
                if acct and _norm(acct) not in _EMPTY_MARKERS:
                    accounts.append((label, acct, changed_on))
        if accounts or name or person_id:
            parsed_rows.append(
                {
                    "document_id": did,
                    "filename": fn,
                    "name": name,
                    "person_id": person_id,
                    "employee_id": employee_id,
                    "accounts": accounts,
                }
            )
    return parsed_rows


def _parse_incentive_statements(documents: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse `incentive_statement` CSV/HTML documents for target, booked, and payout figures."""
    results: list[dict[str, Any]] = []
    for doc in documents:
        did = str(doc.get("document_id") or "")
        fn = str(doc.get("filename") or did)
        txt = str(doc.get("extracted_text") or doc.get("text") or "")
        if not txt:
            continue
        if "incentive_statement" not in fn.lower() and "incentive statement" not in txt.lower():
            continue
        emp_name = ""
        emp_pid = ""
        emp_no = ""
        rows: list[dict[str, Any]] = []
        headers: list[str] = []
        for raw_line in txt.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = [p.strip() for p in (line.split("|") if "|" in line else line.split(","))]
            if not headers:
                if len(parts) >= 2:
                    k_low = _norm(parts[0])
                    if k_low == "employee" and not emp_name:
                        emp_name = parts[1].strip()
                    elif k_low in {"person id", "person_id"} and not emp_pid:
                        emp_pid = parts[1].strip()
                    elif k_low in {"employee number", "employee no"} and not emp_no:
                        emp_no = parts[1].strip()
                norm_parts = [_norm(p) for p in parts]
                if "target" in norm_parts and "booked" in norm_parts and "payout" in norm_parts:
                    headers = norm_parts
                continue
            norm_parts = [_norm(p) for p in parts]
            if "invoice" in norm_parts or "invoices credited" in _norm(line):
                break
            if len(parts) < len(headers):
                continue
            row_map = dict(zip(headers, parts))
            target = _to_decimal(row_map.get("target"))
            booked = _to_decimal(row_map.get("booked"))
            payout = _to_decimal(row_map.get("payout"))
            if target is not None or booked is not None or payout is not None:
                rows.append(
                    {
                        "period": row_map.get("period", ""),
                        "target": target,
                        "booked": booked,
                        "payout": payout,
                    }
                )
        if rows:
            results.append(
                {
                    "document_id": did,
                    "filename": fn,
                    "employee_name": emp_name,
                    "person_id": emp_pid,
                    "employee_id": emp_no,
                    "rows": rows,
                }
            )
    return results


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AppealCheck:
    """Single factual check executed by the Prosecutor or Defence appeal pass."""

    check_name: str
    category: str
    status: Literal["passed", "failed", "inconclusive", "not_applicable"]
    detail: str
    document_id: str | None = None
    record_path: str | None = None
    entry_number: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize check to JSON-friendly dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class AppealResult:
    """Structured outcome of a Prosecutor or Defence appeal evaluation."""

    side: Literal["prosecutor", "defence"]
    original_decision: str
    clearing_reason_kind: str
    outcome: Literal["upheld", "overturned", "needs_one_more_document", "downgraded"]
    checks: tuple[AppealCheck, ...] = ()
    reason: str = ""
    candidate_name: str | None = None
    candidate_employee_id: str | None = None
    candidate_person_id: str | None = None
    proving_document_ids: tuple[str, ...] = ()
    contradicting_fact: str | None = None
    requested_entry_number: str | None = None
    requested_document_type: str | None = None
    units_spent: int = 0
    model_used: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize result to JSON-friendly dictionary."""
        return {
            "side": self.side,
            "original_decision": self.original_decision,
            "clearing_reason_kind": self.clearing_reason_kind,
            "outcome": self.outcome,
            "checks": [c.to_dict() for c in self.checks],
            "reason": self.reason,
            "candidate_name": self.candidate_name,
            "candidate_employee_id": self.candidate_employee_id,
            "candidate_person_id": self.candidate_person_id,
            "proving_document_ids": list(self.proving_document_ids),
            "contradicting_fact": self.contradicting_fact,
            "requested_entry_number": self.requested_entry_number,
            "requested_document_type": self.requested_document_type,
            "units_spent": self.units_spent,
            "model_used": self.model_used,
        }


@dataclass(frozen=True)
class AppealCourtDisposition:
    """Final post-appeal disposition returned to practice_loop.py, final_run.py, and replay_eval.py."""

    original_decision: str
    final_decision: Literal["accuse", "clear", "need_more", "gate_blocked"]
    appeal_side: Literal["prosecutor", "defence", "none"]
    appeal_outcome: Literal["upheld", "overturned", "needs_one_more_document", "downgraded", "skipped"]
    clearing_reason_kind: str
    candidate_row: dict[str, Any] | None
    candidate_name: str | None
    candidate_employee_id: str | None
    candidate_person_id: str | None
    cited_document_ids: tuple[str, ...]
    entries_pulled: tuple[str, ...]
    documents: tuple[dict[str, Any], ...]
    gate_result: AccusationGateResult | None
    checks: tuple[AppealCheck, ...]
    written_reason: str
    units_spent: int = 0
    prosecutor_result: AppealResult | None = None
    defence_result: AppealResult | None = None

    def to_appeal_record(self) -> dict[str, Any]:
        """Produce the structured appeal record stored on every lead outcome."""
        return {
            "original_decision": self.original_decision,
            "final_decision": self.final_decision,
            "appeal_side": self.appeal_side,
            "appeal_outcome": self.appeal_outcome,
            "clearing_reason_kind": self.clearing_reason_kind,
            "written_reason": self.written_reason,
            "units_spent": self.units_spent,
            "checks": [c.to_dict() for c in self.checks],
            "prosecutor": self.prosecutor_result.to_dict() if self.prosecutor_result else None,
            "defence": self.defence_result.to_dict() if self.defence_result else None,
        }


class _ProsecutorFreeTextClaim(BaseModel):
    """Structured schema for optional free-text Prosecutor model inspection."""

    contradiction_found: bool = Field(
        default=False,
        description="True ONLY if an explicit verbatim quote in the free text directly contradicts the clearing reason.",
    )
    candidate_name: str | None = Field(
        default=None,
        description="Exact full name from staff directory of the person implicated by the free text, or null.",
    )
    candidate_employee_id: str | None = Field(default=None)
    cited_document_id: str | None = Field(
        default=None,
        description="Exact document_id containing the contradicting quote.",
    )
    contradicted_clearing_claim: str = Field(default="")
    exact_verbatim_quote: str = Field(
        default="",
        description="Exact verbatim substring copied from the cited document text (minimum 15 chars).",
    )
    explanation: str = Field(default="")


# ---------------------------------------------------------------------------
# Normalization & Shared Record Helpers (Dataset-Agnostic)
# ---------------------------------------------------------------------------


def _norm(value: Any) -> str:
    """Collapse whitespace and lowercase a string for deterministic comparisons."""
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _strip_paren(value: Any) -> str:
    """Remove parenthetical IDs like '(p-00197)' and normalize casing/whitespace."""
    return _norm(re.sub(r"\s*\([^)]*\)\s*", " ", str(value or "")))


def _to_decimal(value: Any) -> Decimal | None:
    """Convert numeric or formatted currency strings into Decimal safely."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    return parse_decimal(str(value))


def _to_date(value: Any) -> date | None:
    """Parse date/datetime/ISO/prose date values."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    if not raw or _norm(raw) in _EMPTY_MARKERS:
        return None
    m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw)
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            pass
    return parse_date(raw)


def _is_routine_clerk_title(title: str | None) -> bool:
    """Return True if a title matches a routine AP/GL/AR/payroll clerk role."""
    t = _norm(title)
    return any(marker in t for marker in ROUTINE_CLERK_TITLES)


def _staff_known_employees(staff_index: Any) -> list[PersonRef]:
    """Convert staff_index rows into PersonRef list for docparse."""
    out: list[PersonRef] = []
    for row in getattr(staff_index, "staff_rows", ()) or ():
        name = str(row.get("Name") or "").strip()
        if not name:
            continue
        out.append(
            PersonRef(
                name=name,
                person_id=str(row.get("Person ID") or "").strip() or None,
                employee_id=str(row.get("Employee no") or "").strip() or None,
            )
        )
    return out


def _prepare_documents(documents: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure every document dict has `extracted_text`, preserving raw HTML/CSV bytes or `local_path` for `docparse`."""
    prepared: list[dict[str, Any]] = []
    for doc in documents:
        d = dict(doc)
        has_raw_source = any(
            isinstance(d.get(k), (bytes, bytearray)) for k in ("content_bytes", "raw_bytes", "bytes_data")
        ) or bool(d.get("local_path") or d.get("path") or d.get("raw_text") or d.get("html") or d.get("csv_text"))
        if not d.get("extracted_text"):
            if d.get("raw_text") and not d.get("content_bytes"):
                raw_probe = {**d, "content_bytes": str(d["raw_text"]).encode("utf-8")}
                text, mime_type, sha256, _ = extract_document_text(raw_probe)
            else:
                text, mime_type, sha256, _ = extract_document_text(d)
            d["extracted_text"] = text
            d.setdefault("mime_type", mime_type)
            d.setdefault("sha256", sha256)
        if not has_raw_source and d.get("extracted_text") and not d.get("text"):
            d["text"] = str(d["extracted_text"])
        prepared.append(d)
    return prepared


def _group_ledger_entries(ledger_rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Summarize ledger lines by Entry number into date, source, memo, amount, preparer, approver."""
    grouped: dict[str, dict[str, Any]] = {}
    for row in ledger_rows:
        tx = str(row.get("Entry number") or row.get("entry_number") or "").strip()
        if not tx:
            continue
        slot = grouped.get(tx)
        dt_val = _to_date(row.get("Posting date") or row.get("posting_date"))
        src = str(row.get("Source") or row.get("source") or "").strip()
        memo = str(row.get("Memo") or row.get("memo") or "").strip()
        prep = str(row.get("Preparer") or row.get("preparer") or "").strip()
        prep_id = str(row.get("Preparer ID") or row.get("preparer_id") or "").strip()
        appr = str(row.get("Approver") or row.get("approver") or "").strip()
        appr_id = str(row.get("Approver ID") or row.get("approver_id") or "").strip()
        debit = _to_decimal(row.get("Debit") if row.get("Debit") is not None else row.get("debit")) or Decimal("0")
        credit = _to_decimal(row.get("Credit") if row.get("Credit") is not None else row.get("credit")) or Decimal("0")
        line_amt = max(abs(debit), abs(credit))
        acct = str(row.get("Account") or row.get("account") or "").strip()

        if slot is None:
            grouped[tx] = {
                "entry_number": tx,
                "posting_date": dt_val,
                "source": src,
                "memo": memo,
                "preparer": prep,
                "preparer_id": prep_id,
                "approver": appr,
                "approver_id": appr_id,
                "amount": line_amt,
                "debit_total": abs(debit),
                "credit_total": abs(credit),
                "accounts": [acct] if acct else [],
            }
        else:
            if slot["posting_date"] is None and dt_val is not None:
                slot["posting_date"] = dt_val
            if not slot["source"] and src:
                slot["source"] = src
            if not slot["memo"] and memo:
                slot["memo"] = memo
            if not slot["preparer"] and prep:
                slot["preparer"] = prep
            if not slot["preparer_id"] and prep_id:
                slot["preparer_id"] = prep_id
            if not slot["approver"] and appr:
                slot["approver"] = appr
            if not slot["approver_id"] and appr_id:
                slot["approver_id"] = appr_id
            slot["debit_total"] += abs(debit)
            slot["credit_total"] += abs(credit)
            slot["amount"] = max(slot["amount"], line_amt, slot["debit_total"], slot["credit_total"])
            if acct and acct not in slot["accounts"]:
                slot["accounts"].append(acct)
    return grouped


def _person_matches_staff(
    staff_row: dict[str, Any] | None,
    *,
    name: str | None = None,
    person_id: str | None = None,
    employee_id: str | None = None,
) -> bool:
    """Return True if a staff directory row matches a person reference."""
    if not staff_row:
        return False
    spid = _norm(staff_row.get("Person ID"))
    semp = str(staff_row.get("Employee no") or "").strip()
    sname = _strip_paren(staff_row.get("Name"))
    if person_id and spid and _norm(person_id) == spid:
        return True
    if employee_id and semp and str(employee_id).strip() == semp:
        return True
    if name and sname and _strip_paren(name) == sname:
        return True
    return False


def _role_approval_limit(staff_index: Any, title: str | None) -> tuple[Decimal | None, bool, str]:
    """Look up `(limit_amount, is_unlimited, scope)` for a title in `authority_matrix`."""
    if not title:
        return None, False, ""
    auth_map = getattr(staff_index, "auth_by_title", None) or {}
    row = auth_map.get(_norm(title))
    if not row:
        for item in getattr(staff_index, "authority_matrix", ()) or ():
            if _norm(item.get("Title")) == _norm(title):
                row = item
                break
    if not row:
        return None, False, ""
    is_unlimited = bool(row.get("is_unlimited")) or _norm(row.get("Approval limit")) == "unlimited"
    if is_unlimited:
        return None, True, str(row.get("Scope") or "").strip()
    lim = _to_decimal(row.get("limit_amount") if row.get("limit_amount") is not None else row.get("Approval limit"))
    return lim, False, str(row.get("Scope") or "").strip()


def _is_external_payment_entry(source: str, memo: str, journal_type: str = "", has_wire_doc: bool = False) -> bool:
    """Return True if an entry represents an external payment/wire disbursement rather than a close journal."""
    if has_wire_doc or _norm(journal_type) in {"payment", "wire", "disbursement", "cash disbursement"}:
        return True
    if _ps_is_external_disbursement_memo is not None and _ps_is_external_disbursement_memo(memo, source):
        return True
    src = _norm(source)
    ml = _norm(memo)
    if src in {"cash disbursements", "disbursements", "payroll", "expense claims"}:
        return True
    return any(tok in ml for tok in _EXTERNAL_PAYMENT_TOKENS)


def _delegation_scope_covers_entry(
    scope: str,
    *,
    source: str,
    memo: str,
    journal_type: str = "",
    has_wire_doc: bool = False,
) -> tuple[bool, str]:
    """Return `(covered, reason)` testing whether a delegation's Scope covers an entry's type/source/memo."""
    s = _norm(scope)
    if not s or any(tok in s for tok in _BROAD_DELEGATION_SCOPE_TOKENS):
        return True, f"scope '{scope or 'unrestricted'}' covers general/payment journals"
    if any(tok in s for tok in _NARROW_CLOSE_SCOPE_TOKENS):
        if _is_external_payment_entry(source, memo, journal_type=journal_type, has_wire_doc=has_wire_doc):
            kind_desc = f"journal_type='{journal_type}'" if journal_type else "external wire/payment disbursement"
            return False, f"scope '{scope}' covers close journals only, not {kind_desc}"
        src = _norm(source)
        if src not in {"general", "inventory", ""}:
            return False, f"scope '{scope}' does not cover source '{source}'"
        return True, f"scope '{scope}' covers close journal"
    if _ps_delegation_scope_covers is not None:
        ok = _ps_delegation_scope_covers(scope, source, memo)
        return ok, (
            f"scope '{scope}' covers '{source or journal_type}'"
            if ok
            else f"scope '{scope}' does not cover '{source or journal_type}'"
        )
    return True, f"scope '{scope}' accepted"


def _evaluate_delegation_for_entry(
    *,
    staff_row: dict[str, Any],
    entry_date: date | None,
    amount: Decimal | None,
    source: str,
    memo: str,
    journal_type: str,
    has_wire_doc: bool,
    staff_index: Any,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Check whether any delegation in `delegations/all.csv` covers `(person, date, scope, amount)`."""
    delegations = getattr(staff_index, "delegations", ()) or ()
    target_pid = _norm(staff_row.get("Person ID"))
    target_name = _strip_paren(staff_row.get("Name"))

    matching_rows: list[dict[str, Any]] = []
    for row in delegations:
        to_raw = str(row.get("To") or row.get("Delegate") or row.get("delegate") or "")
        to_name_parsed, to_pid_parsed = split_person_reference(to_raw)
        row_pid = _norm(row.get("to_id") or row.get("delegate_person_id") or to_pid_parsed)
        row_name = _strip_paren(row.get("to_name") or to_name_parsed or to_raw)
        if (target_pid and row_pid and target_pid == row_pid) or (
            target_name and row_name and target_name == row_name
        ):
            matching_rows.append(row)

    if not matching_rows:
        return False, "no written delegation on file in delegations/all.csv", None

    date_failures = 0
    scope_failures: list[str] = []
    amount_failures: list[str] = []

    for row in matching_rows:
        vf = _to_date(row.get("valid_from") or row.get("Valid from") or row.get("Start date") or row.get("start_date"))
        vt = _to_date(row.get("valid_to") or row.get("Valid to") or row.get("End date") or row.get("end_date"))
        if entry_date is not None:
            if vf is not None and entry_date < vf:
                date_failures += 1
                continue
            if vt is not None and entry_date > vt:
                date_failures += 1
                continue

        scope = str(row.get("scope") or row.get("Scope") or "").strip()
        scope_ok, scope_msg = _delegation_scope_covers_entry(
            scope,
            source=source,
            memo=memo,
            journal_type=journal_type,
            has_wire_doc=has_wire_doc,
        )
        if not scope_ok:
            scope_failures.append(scope_msg)
            continue

        # Check explicit delegation limit or delegator's role approval limit
        explicit_lim = _to_decimal(row.get("Limit") or row.get("Approval limit") or row.get("limit"))
        deleg_limit: Decimal | None = explicit_lim
        deleg_unlimited = False
        if deleg_limit is None:
            from_raw = str(row.get("From") or row.get("from_name") or "")
            from_name_p, from_pid_p = split_person_reference(from_raw)
            grantor = staff_index.resolve_person(
                name=row.get("from_name") or from_name_p or from_raw,
                employee_id=row.get("from_id") or from_pid_p,
            )
            if grantor:
                deleg_limit, deleg_unlimited, _ = _role_approval_limit(staff_index, grantor.get("Title"))
            else:
                deleg_unlimited = True

        if amount is not None and not deleg_unlimited and deleg_limit is not None:
            if amount > deleg_limit + _AMOUNT_TOLERANCE:
                amount_failures.append(
                    f"amount {amount:,.2f} exceeds delegated limit {deleg_limit:,.2f}"
                )
                continue

        from_label = str(row.get("From") or row.get("from_name") or "delegator")
        win = f"{vf.isoformat() if vf else '?'}..{vt.isoformat() if vt else '?'}"
        return True, f"covered by delegation from {from_label} ({win}, scope='{scope or 'all'}')", row

    reasons: list[str] = []
    if scope_failures:
        reasons.append(scope_failures[0])
    if amount_failures:
        reasons.append(amount_failures[0])
    if date_failures and not scope_failures and not amount_failures:
        dt_str = entry_date.isoformat() if entry_date else "unknown date"
        reasons.append(f"posting date {dt_str} falls outside all {len(matching_rows)} delegation date window(s)")
    elif date_failures and scope_failures:
        dt_str = entry_date.isoformat() if entry_date else "unknown date"
        reasons.append(f"posting date {dt_str} also outside {date_failures} window(s)")
    return False, "; ".join(reasons) or "no matching delegation covers this entry", None


def _match_disclosures_for_person_entity(
    *,
    staff_row: dict[str, Any],
    lead: dict[str, Any],
    documents: Sequence[dict[str, Any]],
    disclosures: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return all disclosure rows matching a person and this lead's entity/documents."""
    pid = _norm(staff_row.get("Person ID"))
    pname = _strip_paren(staff_row.get("Name"))
    entity_id = _norm(lead.get("entity_id"))
    entity_name = _norm(lead.get("entity_name"))
    doc_blob = "\n".join(str(d.get("extracted_text") or d.get("text") or "") for d in documents).lower()

    matched: list[dict[str, Any]] = []
    for row in disclosures:
        if not isinstance(row, dict):
            continue
        emp_raw = str(row.get("Employee") or row.get("employee") or row.get("employee_name") or "")
        r_name_p, r_pid_p = split_person_reference(emp_raw)
        r_pid = _norm(row.get("person_id") or r_pid_p)
        r_name = _strip_paren(row.get("employee_name") or r_name_p or emp_raw)
        if not ((pid and r_pid and pid == r_pid) or (pname and r_name and pname == r_name)):
            continue

        sup_id = _norm(row.get("Supplier ID") or row.get("supplier_id"))
        sup_name = _norm(row.get("Supplier") or row.get("supplier"))
        nature = _norm(row.get("Nature") or row.get("nature"))
        mentioned = [_norm(e) for e in (row.get("mentioned_entities") or []) if e]

        ent_ok = False
        if entity_id and sup_id and sup_id not in _EMPTY_MARKERS and entity_id == sup_id:
            ent_ok = True
        elif entity_name and sup_name and sup_name not in _EMPTY_MARKERS and (
            entity_name in sup_name or sup_name in entity_name
        ):
            ent_ok = True
        elif any(
            me and me not in _EMPTY_MARKERS and (me in doc_blob or (entity_name and (me in entity_name or entity_name in me)))
            for me in mentioned
        ):
            ent_ok = True
        elif sup_name and sup_name not in _EMPTY_MARKERS and sup_name in doc_blob:
            ent_ok = True
        elif sup_id in _EMPTY_MARKERS and sup_name in _EMPTY_MARKERS and nature:
            if entity_id.startswith("customer") and "customer" in nature:
                ent_ok = True
            elif not entity_id and not entity_name:
                ent_ok = True
        if ent_ok:
            matched.append(row)
    return matched


def build_person_screen_index(dataset_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Run `forensics.person_screen.run_person_screen` once and index rows by pid/emp/name."""
    if _ps_run_person_screen is None or dataset_dir is None:
        return {}
    try:
        res = _ps_run_person_screen(dataset_dir, write_json=False)
    except Exception:
        return {}
    index: dict[str, dict[str, Any]] = {}
    for row in res.get("people") or []:
        if row.get("person_id"):
            index[f"pid:{_norm(row['person_id'])}"] = row
        if row.get("employee_id"):
            index[f"emp:{str(row['employee_id']).strip()}"] = row
        if row.get("name"):
            index[f"name:{_strip_paren(row['name'])}"] = row
    return index


def find_person_payroll_entry(con: Any, staff_row: dict[str, Any]) -> str | None:
    """Look up the latest payroll ledger entry for an employee using parameterized SQL (zero PBC)."""
    if con is None or not staff_row:
        return None
    emp_no = str(staff_row.get("Employee no") or "").strip().lower()
    pid = str(staff_row.get("Person ID") or "").strip().lower()
    name = _strip_paren(staff_row.get("Name"))
    patterns: list[str] = []
    if emp_no:
        patterns.append(f"%{emp_no}%")
    if pid:
        patterns.append(f"%{pid}%")
    if name and len(name) >= 5:
        patterns.append(f"%{name}%")
    if not patterns:
        return None
    clauses = " OR ".join(['lowerUTF8("Memo") LIKE ?'] * len(patterns))
    try:
        cur = con.cursor()
        try:
            cur.execute(
                f'SELECT "Entry number" FROM ledger '
                f'WHERE lowerUTF8("Source") LIKE \'%payroll%\' AND ({clauses}) '
                f'ORDER BY "Posting date" DESC LIMIT 1',
                patterns,
            )
            row = cur.fetchone()
            return str(row[0]).strip() if row and row[0] else None
        finally:
            cur.close()
    except Exception:
        return None


def _lookup_person_screen(
    person_screen_index: dict[str, dict[str, Any]] | None,
    *,
    name: str | None = None,
    person_id: str | None = None,
    employee_id: str | None = None,
) -> dict[str, Any] | None:
    """Look up a person's screen row by person_id, employee_id, or full name."""
    if not person_screen_index:
        return None
    if person_id:
        hit = person_screen_index.get(f"pid:{_norm(person_id)}")
        if hit is not None:
            return hit
    if employee_id:
        hit = person_screen_index.get(f"emp:{str(employee_id).strip()}")
        if hit is not None:
            return hit
    if name:
        return person_screen_index.get(f"name:{_strip_paren(name)}")
    return None


# ---------------------------------------------------------------------------
# Clearing Reason Classification
# ---------------------------------------------------------------------------


def classify_clearing_reasons(
    *,
    lead: dict[str, Any],
    clearing_summary: str,
    clearing_reasoning: str = "",
    is_only_routine_clerk: bool = False,
    is_disclosed_interest: bool = False,
    gate_blocked_rules: Sequence[str] = (),
) -> tuple[str, tuple[str, ...]]:
    """Classify the primary and all applicable clearing-reason categories for a lead."""
    blob = _norm(f"{clearing_summary} {clearing_reasoning}")
    typos = {_norm(t) for t in (lead.get("typologies") or [])}
    rules = {_norm(r) for r in gate_blocked_rules}
    kinds: list[str] = []

    def _add(k: str) -> None:
        if k not in kinds:
            kinds.append(k)

    if (
        is_disclosed_interest
        or "prior_disclosure" in rules
        or any(tok in blob for tok in ("disclos", "conflict of interest", "outside interest"))
    ):
        _add("disclosure")

    if (
        "pol_exp_allowance" in rules
        or any(
            tok in blob
            for tok in (
                "daily travel allowance",
                "travel allowance",
                "per diem",
                "no receipt required",
                "without receipt",
                "travel policy",
                "pol-exp",
            )
        )
        or bool(typos & _EXPENSE_TYPOLOGIES)
    ):
        _add("policy_allowance")

    if (
        any(
            tok in blob
            for tok in (
                "delegat",
                "standing journal",
                "period-end",
                "period end",
                "close operation",
                "close window",
                "approval limit",
                "self-approv",
                "self approv",
                "workflow override",
            )
        )
        or bool(typos & _DELEGATION_TYPOLOGIES)
    ):
        _add("delegation")

    if (
        is_only_routine_clerk
        or "routine_clerk_cleared" in rules
        or any(
            tok in blob
            for tok in (
                "routine clerk",
                "ap clerk",
                "gl accountant",
                "ar clerk",
                "routine accounts payable",
                "followed instruction",
                "following instruction",
                "merely posted",
                "routine posting",
                "clerk guard",
            )
        )
    ):
        _add("clerk_followed_instructions")

    if (
        any(
            tok in blob
            for tok in (
                "advance billing",
                "advance_billing",
                "bill and hold",
                "bill-and-hold",
                "staged billing",
                "milestone",
                "contract clause",
                "contractual",
                "payment terms",
                "signed contract",
                "under contract",
            )
        )
        or bool(typos & _REVENUE_CONTRACT_TYPOLOGIES)
    ):
        _add("contract_clause")

    if any(
        tok in blob
        for tok in (
            "no evidence",
            "inconclusive",
            "no misconduct",
            "no fraud",
            "none recorded",
            "no diversion",
            "no fund diversion",
            "legitimate",
            "independent third party",
            "no unique actor",
            "no pbc documents",
        )
    ) or not kinds:
        _add("no_evidence_found")

    primary = kinds[0] if kinds else "no_evidence_found"
    return primary, tuple(kinds)


# ---------------------------------------------------------------------------
# Prosecutor Concrete Checks (Deterministic First)
# ---------------------------------------------------------------------------


def _check_delegation_clearing(
    *,
    lead: dict[str, Any],
    entries_pulled: Sequence[str],
    all_entries_summary: dict[str, dict[str, Any]],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None, tuple[str, str] | None]:
    """Verify delegation dates, scope, and amount across held and unpulled entries of the lead.

    Returns:
        `(checks, overturn_payload_or_none, need_more_entry_and_doctype_or_none)`
    """
    checks: list[AppealCheck] = []
    pulled_set = set(entries_pulled)
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    doc_types_held = {infer_doc_type(str(d.get("filename") or "")) for d in documents}
    has_wire_doc = "wire_instruction" in doc_types_held

    # Inspect journal_voucher / wire_instruction / entry_change_history / approval facts on held entries.
    journal_type_by_doc: dict[str, str] = {}
    for f in bundle_analysis.facts:
        if f.doc_type == "journal_voucher" and f.metadata.get("journal_type"):
            journal_type_by_doc[f.document_id] = str(f.metadata["journal_type"])

    # Identify every person who actively self-approved or executed an approval override in held docs.
    self_approvers: dict[str, dict[str, Any]] = {}
    for f in bundle_analysis.facts:
        is_self_app = f.kind == "approved" and bool(f.metadata.get("self_approved"))
        is_jv_override = f.kind == "control_override" and f.metadata.get("override_type") == "journal_approval_override"
        is_hist_approval = (
            f.kind == "changed_field"
            and _norm(f.field_name) in {"approval", "approval_route"}
            and f.subject_person is not None
        )
        if not (is_self_app or is_jv_override or is_hist_approval):
            continue
        if f.subject_person is None:
            continue
        staff = staff_index.resolve_person(
            name=f.subject_person.name,
            employee_id=f.subject_person.employee_id or f.subject_person.person_id,
        )
        if not staff:
            continue
        key = str(staff.get("Person ID") or staff.get("Employee no") or staff.get("Name"))
        slot = self_approvers.setdefault(
            key,
            {
                "staff": staff,
                "doc_ids": [],
                "facts": [],
                "dates": [],
                "amounts": [],
                "journal_types": [],
                "self_approved": False,
                "override": False,
            },
        )
        if f.document_id in held_doc_ids and f.document_id not in slot["doc_ids"]:
            slot["doc_ids"].append(f.document_id)
        slot["facts"].append(f)
        if f.event_date:
            slot["dates"].append(f.event_date)
        if f.amount is not None:
            slot["amounts"].append(f.amount)
        jt = journal_type_by_doc.get(f.document_id) or str(f.metadata.get("journal_type") or "")
        if jt:
            slot["journal_types"].append(jt)
        if is_self_app:
            slot["self_approved"] = True
        if is_jv_override or is_hist_approval:
            slot["override"] = True

    # Also check wire_instruction where prepared_by == approved_by (even if journal_voucher absent).
    wire_preparers = [f for f in bundle_analysis.facts if f.doc_type == "wire_instruction" and f.kind == "prepared" and f.subject_person]
    wire_approvers = [f for f in bundle_analysis.facts if f.doc_type == "wire_instruction" and f.kind == "approved" and f.subject_person]
    for wa in wire_approvers:
        if any(wp.document_id == wa.document_id and wp.subject_person.matches(wa.subject_person) for wp in wire_preparers):
            staff = staff_index.resolve_person(
                name=wa.subject_person.name,
                employee_id=wa.subject_person.employee_id or wa.subject_person.person_id,
            )
            if not staff:
                continue
            key = str(staff.get("Person ID") or staff.get("Employee no") or staff.get("Name"))
            slot = self_approvers.setdefault(
                key,
                {
                    "staff": staff,
                    "doc_ids": [],
                    "facts": [],
                    "dates": [],
                    "amounts": [],
                    "journal_types": ["payment"],
                    "self_approved": True,
                    "override": False,
                },
            )
            slot["self_approved"] = True
            if "payment" not in slot["journal_types"]:
                slot["journal_types"].append("payment")
            if wa.document_id in held_doc_ids and wa.document_id not in slot["doc_ids"]:
                slot["doc_ids"].append(wa.document_id)
            if wa.event_date:
                slot["dates"].append(wa.event_date)
            if wa.amount is not None:
                slot["amounts"].append(wa.amount)

    # Also check over-limit non-self approvals on held docs.
    for f in bundle_analysis.facts:
        if f.kind != "approved" or f.subject_person is None or f.amount is None:
            continue
        staff = staff_index.resolve_person(
            name=f.subject_person.name,
            employee_id=f.subject_person.employee_id or f.subject_person.person_id,
        )
        if not staff:
            continue
        own_lim, own_unlim, _ = _role_approval_limit(staff_index, staff.get("Title"))
        if own_unlim or own_lim is None or f.amount <= own_lim + _AMOUNT_TOLERANCE:
            continue
        # Only add if this person is not already recorded and we have a concrete amount exceeding their role limit
        key = str(staff.get("Person ID") or staff.get("Employee no") or staff.get("Name"))
        if key not in self_approvers and (f.doc_type in {"journal_voucher", "wire_instruction", "approval_record"}):
            self_approvers[key] = {
                "staff": staff,
                "doc_ids": [f.document_id] if f.document_id in held_doc_ids else [],
                "facts": [f],
                "dates": [f.event_date] if f.event_date else [],
                "amounts": [f.amount],
                "journal_types": [journal_type_by_doc.get(f.document_id, "")],
                "self_approved": bool(f.metadata.get("self_approved")),
                "override": _norm(f.metadata.get("approval_route")) == "override",
            }

    # Check if the lead's primary person did NOT approve the held entry (e.g. prepared only, approved by someone else).
    if not self_approvers:
        # Still check if held entry was approved by someone else under valid delegation
        approver_names = [
            all_entries_summary[tx]["approver"]
            for tx in entries_pulled
            if tx in all_entries_summary and all_entries_summary[tx].get("approver")
        ]
        checks.append(
            AppealCheck(
                check_name="delegation_coverage",
                category="delegation",
                status="passed",
                detail=(
                    f"No uncovered self-approval or over-limit approval found on pulled entries "
                    f"({', '.join(entries_pulled)}; approver: {', '.join(dict.fromkeys(approver_names)) or 'workflow'})."
                ),
                record_path="delegations/all.csv",
            )
        )
        return checks, None, None

    # Test each self-approving / over-limit actor on the pulled entries first.
    for slot in self_approvers.values():
        staff = slot["staff"]
        name = str(staff.get("Name") or "")
        own_lim, own_unlim, own_scope = _role_approval_limit(staff_index, staff.get("Title"))
        # Determine entry metadata from held ledger rows
        pulled_metas = [all_entries_summary[tx] for tx in entries_pulled if tx in all_entries_summary]
        first_meta = pulled_metas[0] if pulled_metas else {}
        entry_num = str(first_meta.get("entry_number") or (entries_pulled[0] if entries_pulled else ""))
        entry_dt = (slot["dates"][0] if slot["dates"] else None) or first_meta.get("posting_date")
        entry_amt = (max(slot["amounts"]) if slot["amounts"] else None) or first_meta.get("amount")
        entry_src = str(first_meta.get("source") or "General")
        entry_memo = str(first_meta.get("memo") or "")
        jt = next((x for x in slot["journal_types"] if x), "")
        if not jt and has_wire_doc:
            jt = "payment"

        # Confirm whether this entry was actually self-approved (in held docs OR ledger) or exceeds own role limit.
        ledger_self = bool(
            first_meta
            and first_meta.get("preparer")
            and first_meta.get("approver")
            and _person_matches_staff(staff, name=first_meta.get("preparer"), person_id=first_meta.get("preparer_id"))
            and _person_matches_staff(staff, name=first_meta.get("approver"), person_id=first_meta.get("approver_id"))
        )
        is_self = slot["self_approved"] or ledger_self
        exceeds_own_limit = (
            not own_unlim
            and own_lim is not None
            and entry_amt is not None
            and entry_amt > own_lim + _AMOUNT_TOLERANCE
        )
        requires_delegation = is_self or slot["override"] or exceeds_own_limit
        if not requires_delegation:
            continue

        covered, cov_reason, _ = _evaluate_delegation_for_entry(
            staff_row=staff,
            entry_date=entry_dt,
            amount=entry_amt,
            source=entry_src,
            memo=entry_memo,
            journal_type=jt,
            has_wire_doc=has_wire_doc,
            staff_index=staff_index,
        )
        if not covered:
            # Must hold concrete proving doc(s) (journal_voucher, wire_instruction, entry_change_history, approval_record).
            proving_docs = list(dict.fromkeys(slot["doc_ids"]))
            for d in documents:
                did = str(d.get("document_id") or "")
                dtype = infer_doc_type(str(d.get("filename") or ""))
                if did and dtype in {"journal_voucher", "wire_instruction", "entry_change_history", "approval_record"} and did not in proving_docs:
                    proving_docs.append(did)
            lim_str = "Unlimited" if own_unlim else (f"{own_lim:,.2f}" if own_lim is not None else "unknown")
            fact_detail = (
                f"{name} ({staff.get('Title')}, approval limit {lim_str}) "
                f"{'self-approved' if is_self else 'approved'} {entry_num or 'entry'} "
                f"({entry_dt.isoformat() if entry_dt else 'unknown date'}, "
                f"amount {f'{entry_amt:,.2f}' if entry_amt is not None else 'unknown'}"
                f"{f', journal_type={jt}' if jt else ''}) with no valid delegation: {cov_reason}."
            )
            checks.append(
                AppealCheck(
                    check_name="delegation_coverage",
                    category="delegation",
                    status="failed",
                    detail=fact_detail,
                    document_id=proving_docs[0] if proving_docs else None,
                    record_path="delegations/all.csv",
                    entry_number=entry_num or None,
                )
            )
            overturn = {
                "staff": staff,
                "proving_document_ids": proving_docs[:8],
                "contradicting_fact": fact_detail,
                "category": "delegation",
            }
            return checks, overturn, None

        # Held entry IS covered by a valid delegation. Now check EVERY OTHER entry of the same lead!
        uncovered_other: list[tuple[str, str]] = []
        for other_tx, meta in all_entries_summary.items():
            if other_tx in pulled_set:
                continue
            appr_match = _person_matches_staff(staff, name=meta.get("approver"), person_id=meta.get("approver_id"))
            if not appr_match:
                continue
            prep_match = _person_matches_staff(staff, name=meta.get("preparer"), person_id=meta.get("preparer_id"))
            o_amt = meta.get("amount")
            o_exceeds = not own_unlim and own_lim is not None and o_amt is not None and o_amt > own_lim + _AMOUNT_TOLERANCE
            if not (prep_match or o_exceeds):
                continue
            o_cov, o_reason, _ = _evaluate_delegation_for_entry(
                staff_row=staff,
                entry_date=meta.get("posting_date"),
                amount=o_amt,
                source=str(meta.get("source") or "General"),
                memo=str(meta.get("memo") or ""),
                journal_type="payment" if _is_external_payment_entry(str(meta.get("source") or ""), str(meta.get("memo") or "")) else "",
                has_wire_doc=False,
                staff_index=staff_index,
            )
            if not o_cov:
                uncovered_other.append((other_tx, o_reason))

        if uncovered_other:
            target_tx, o_reason = uncovered_other[0]
            checks.append(
                AppealCheck(
                    check_name="delegation_coverage_all_lead_entries",
                    category="delegation",
                    status="inconclusive",
                    detail=(
                        f"Held entry {entry_num} is {cov_reason}, but {len(uncovered_other)} other entry/entries "
                        f"on this lead for {name} are NOT covered (e.g. {target_tx}: {o_reason}); "
                        "requesting that entry before clearing."
                    ),
                    record_path="delegations/all.csv",
                    entry_number=target_tx,
                )
            )
            return checks, None, (target_tx, "journal_voucher")

        checks.append(
            AppealCheck(
                check_name="delegation_coverage",
                category="delegation",
                status="passed",
                detail=(
                    f"{name}'s approval on {entry_num} ({entry_dt.isoformat() if entry_dt else 'unknown date'}) "
                    f"and all other checked entries of this lead are {cov_reason}."
                ),
                record_path="delegations/all.csv",
                entry_number=entry_num or None,
            )
        )

    return checks, None, None


def _check_disclosure_clearing(
    *,
    lead: dict[str, Any],
    entries_pulled: Sequence[str],
    all_entries_summary: dict[str, dict[str, Any]],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None]:
    """Verify disclosure filing date precedes first related posting AND person took no active role."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    all_dates = sorted(
        {m["posting_date"] for m in all_entries_summary.values() if m.get("posting_date") is not None}
    )
    pulled_dates = sorted(
        {
            all_entries_summary[tx]["posting_date"]
            for tx in entries_pulled
            if tx in all_entries_summary and all_entries_summary[tx].get("posting_date") is not None
        }
    )
    earliest_all = all_dates[0] if all_dates else (pulled_dates[0] if pulled_dates else None)
    earliest_pulled = pulled_dates[0] if pulled_dates else earliest_all

    # Gather every employee who appears as owner/officer in registry_extract OR has a disclosure for this entity.
    candidate_staff: dict[str, tuple[dict[str, Any], list[Fact]]] = {}
    for fact in bundle_analysis.facts:
        if fact.kind not in {"company_ownership", "company_officer"} or fact.subject_person is None:
            continue
        staff = staff_index.resolve_person(
            name=fact.subject_person.name,
            employee_id=fact.subject_person.employee_id or fact.subject_person.person_id,
        )
        if staff:
            key = str(staff.get("Person ID") or staff.get("Name"))
            candidate_staff.setdefault(key, (staff, []))[1].append(fact)

    # Also check primary_person if disclosure-related lead
    pp = lead.get("primary_person") or {}
    if pp.get("name") or pp.get("employee_id") or pp.get("person_id"):
        p_staff = staff_index.resolve_person(
            name=pp.get("name"),
            employee_id=pp.get("employee_id") or pp.get("person_id"),
        )
        if p_staff:
            key = str(p_staff.get("Person ID") or p_staff.get("Name"))
            if key not in candidate_staff:
                disc = _match_disclosures_for_person_entity(
                    staff_row=p_staff,
                    lead=lead,
                    documents=documents,
                    disclosures=staff_index.disclosures,
                )
                if disc:
                    candidate_staff[key] = (p_staff, [])

    if not candidate_staff:
        checks.append(
            AppealCheck(
                check_name="disclosure_timing_and_role",
                category="disclosure",
                status="passed",
                detail="No employee ownership/officer conflict or entity disclosure found on held documents.",
                record_path="disclosures/all.csv",
            )
        )
        return checks, None

    active_conflict_roles = {
        "requester",
        "approver",
        "receiver",
        "supplier_onboarder",
        "changer",
        "instructor",
        "override_actor",
        "beneficiary_account_holder",
    }

    for staff, reg_facts in candidate_staff.values():
        name = str(staff.get("Name") or "")
        prof = bundle_analysis.person_profile(
            name=name,
            person_id=staff.get("Person ID"),
            employee_id=staff.get("Employee no"),
        )
        active_roles = sorted(set(prof.actor_roles) & active_conflict_roles) if prof else []
        if not active_roles:
            # Also check extract_actor_evidence fallback in case a layout wasn't covered by docparse
            ev = extract_actor_evidence(
                name,
                documents,
                candidate_person_id=staff.get("Person ID"),
                candidate_employee_id=staff.get("Employee no"),
            )
            active_roles = sorted(set(ev.roles) - {"claimant"})

        matched_discs = _match_disclosures_for_person_entity(
            staff_row=staff,
            lead=lead,
            documents=documents,
            disclosures=staff_index.disclosures,
        )

        # Case A: Employee owns/directs supplier AND actively ordered/approved/received/onboarded, with ZERO disclosure!
        if reg_facts and not matched_discs:
            if active_roles:
                proving = [f.document_id for f in reg_facts if f.document_id in held_doc_ids]
                if prof:
                    for sf in prof.supporting_facts:
                        if sf.document_id in held_doc_ids and sf.document_id not in proving:
                            proving.append(sf.document_id)
                fact_detail = (
                    f"{name} is listed as owner/officer in registry records with NO matching disclosure "
                    f"in disclosures/all.csv and actively participated as {', '.join(active_roles)}."
                )
                checks.append(
                    AppealCheck(
                        check_name="disclosure_timing_and_role",
                        category="disclosure",
                        status="failed",
                        detail=fact_detail,
                        document_id=proving[0] if proving else None,
                        record_path="disclosures/all.csv",
                    )
                )
                return checks, {
                    "staff": staff,
                    "proving_document_ids": proving[:8],
                    "contradicting_fact": fact_detail,
                    "category": "disclosure",
                }
            checks.append(
                AppealCheck(
                    check_name="disclosure_timing_and_role",
                    category="disclosure",
                    status="passed",
                    detail=f"{name} appears only as passive shareholder/officer with no active role on held entries.",
                    record_path="disclosures/all.csv",
                )
            )
            continue

        # Case B: Disclosure exists — check filing date vs earliest related posting date!
        filed_dates = [
            _to_date(d.get("Filed on") or d.get("filed_on"))
            for d in matched_discs
        ]
        valid_filed = [d for d in filed_dates if d is not None]
        earliest_filed = min(valid_filed) if valid_filed else None

        if earliest_filed is not None and earliest_all is not None and earliest_filed > earliest_all:
            # Late / post-dated disclosure! Check if person actively acted on the held entries.
            if active_roles and (earliest_pulled is None or earliest_filed > earliest_pulled):
                proving = [f.document_id for f in reg_facts if f.document_id in held_doc_ids]
                if prof:
                    for sf in prof.supporting_facts:
                        if sf.document_id in held_doc_ids and sf.document_id not in proving:
                            proving.append(sf.document_id)
                if not proving:
                    proving = [str(d.get("document_id")) for d in documents[:4] if d.get("document_id")]
                fact_detail = (
                    f"{name}'s disclosure in disclosures/all.csv was filed late on {earliest_filed.isoformat()}, "
                    f"AFTER the first related posting ({earliest_all.isoformat()}), and documents show {name} "
                    f"actively acted as {', '.join(active_roles)}."
                )
                checks.append(
                    AppealCheck(
                        check_name="disclosure_timing_and_role",
                        category="disclosure",
                        status="failed",
                        detail=fact_detail,
                        document_id=proving[0] if proving else None,
                        record_path="disclosures/all.csv",
                    )
                )
                return checks, {
                    "staff": staff,
                    "proving_document_ids": proving[:8],
                    "contradicting_fact": fact_detail,
                    "category": "disclosure",
                }
            checks.append(
                AppealCheck(
                    check_name="disclosure_timing_and_role",
                    category="disclosure",
                    status="inconclusive",
                    detail=(
                        f"{name}'s disclosure ({earliest_filed.isoformat()}) post-dates {earliest_all.isoformat()}, "
                        "but no active transactional role was established on the pulled entry."
                    ),
                    record_path="disclosures/all.csv",
                )
            )
            continue

        # Disclosure filed on or before earliest posting!
        checks.append(
            AppealCheck(
                check_name="disclosure_timing_and_role",
                category="disclosure",
                status="passed",
                detail=(
                    f"{name}'s disclosure in disclosures/all.csv "
                    f"(filed {earliest_filed.isoformat() if earliest_filed else 'on file'}) "
                    f"precedes related postings ({earliest_all.isoformat() if earliest_all else 'n/a'})"
                    + ("; no active participation on held entries." if not active_roles else f"; active roles={active_roles} already covered by prior disclosure.")
                ),
                record_path="disclosures/all.csv",
            )
        )

    return checks, None


def _check_policy_allowance_clearing(
    *,
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None]:
    """Verify policy-allowance expense clearing against claim lines, receipts, bank details, and notes."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    claim_facts = [f for f in bundle_analysis.facts if f.kind == "claimed" and f.doc_type == "claim_form"]
    if not claim_facts:
        return checks, None

    claimant_ref = claim_facts[0].subject_person
    claimant_staff = (
        staff_index.resolve_person(
            name=claimant_ref.name,
            employee_id=claimant_ref.employee_id or claimant_ref.person_id,
        )
        if claimant_ref
        else None
    )

    # 1. Check receipt_claim_mismatch or employee_bank_changed_to_third_party
    for sig in bundle_analysis.incriminating_signals():
        if sig.pattern in {"receipt_claim_mismatch", "employee_bank_changed_to_third_party"}:
            target = claimant_staff
            if target is None and sig.implicated_people:
                p0 = sig.implicated_people[0]
                target = staff_index.resolve_person(name=p0.name, employee_id=p0.employee_id or p0.person_id)
            if target is not None:
                proving = [f.document_id for f in sig.supporting_facts if f.document_id in held_doc_ids]
                checks.append(
                    AppealCheck(
                        check_name="policy_allowance_conditions",
                        category="policy_allowance",
                        status="failed",
                        detail=f"Policy-allowance clearance contradicted: {sig.summary}",
                        document_id=proving[0] if proving else None,
                    )
                )
                return checks, {
                    "staff": target,
                    "proving_document_ids": proving[:8],
                    "contradicting_fact": sig.summary,
                    "category": "policy_allowance",
                }

    # 2. Check self-approval on claim_form
    self_app_claims = [
        f for f in bundle_analysis.facts
        if f.kind == "approved" and f.doc_type == "claim_form" and f.metadata.get("self_approved")
    ]
    if self_app_claims and claimant_staff is not None:
        f0 = self_app_claims[0]
        detail = f"{claimant_staff['Name']} self-approved expense claim ({f0.source_span}), violating manager-approval policy."
        checks.append(
            AppealCheck(
                check_name="policy_allowance_conditions",
                category="policy_allowance",
                status="failed",
                detail=detail,
                document_id=f0.document_id if f0.document_id in held_doc_ids else None,
            )
        )
        return checks, {
            "staff": claimant_staff,
            "proving_document_ids": [f0.document_id] if f0.document_id in held_doc_ids else [],
            "contradicting_fact": detail,
            "category": "policy_allowance",
        }

    # 3. Check explicit contradicting text (cancelled trip, did not travel, forged/fabricated/duplicate receipt)
    for doc in documents:
        did = str(doc.get("document_id") or "")
        dtype = infer_doc_type(str(doc.get("filename") or ""))
        if dtype not in {"claim_form", "expense_receipt", "entry_correspondence", "entry_change_history"}:
            continue
        text = str(doc.get("extracted_text") or doc.get("text") or "")
        m = _POLICY_CONTRADICTION_RE.search(text)
        if m and claimant_staff is not None:
            detail = (
                f"Policy-allowance clearance contradicted by {doc.get('filename') or did}: "
                f"matched '{m.group(0)}' on claim by {claimant_staff['Name']}."
            )
            proving = [did] if did in held_doc_ids else []
            for cf in claim_facts:
                if cf.document_id in held_doc_ids and cf.document_id not in proving:
                    proving.append(cf.document_id)
            checks.append(
                AppealCheck(
                    check_name="policy_allowance_conditions",
                    category="policy_allowance",
                    status="failed",
                    detail=detail,
                    document_id=did or None,
                )
            )
            return checks, {
                "staff": claimant_staff,
                "proving_document_ids": proving[:8],
                "contradicting_fact": detail,
                "category": "policy_allowance",
            }

    # 4. Check case's own expense policy allows daily travel allowance without receipt
    policies = (getattr(staff_index, "records", None) or {}).get("policies") or {}
    allowance_ok = any(s.pattern == "pol_exp_travel_allowance_compliant" for s in bundle_analysis.exculpatory_signals())
    if allowance_ok:
        pol_src = (policies.get("sources") or {}).get("expense_daily_allowance_no_receipt", "company expense policy")
        checks.append(
            AppealCheck(
                check_name="policy_allowance_conditions",
                category="policy_allowance",
                status="passed",
                detail=(
                    f"All claim lines satisfy daily travel allowance rules ({pol_src}), "
                    "manager-approved, paid to registered employee/household account, with no receipt or trip contradiction."
                ),
                document_id=claim_facts[0].document_id if claim_facts[0].document_id in held_doc_ids else None,
                record_path=str(pol_src),
            )
        )
    else:
        checks.append(
            AppealCheck(
                check_name="policy_allowance_conditions",
                category="policy_allowance",
                status="passed",
                detail="No receipt mismatch, self-approval, cancelled-trip note, or bank diversion found on expense documents.",
                document_id=claim_facts[0].document_id if claim_facts[0].document_id in held_doc_ids else None,
            )
        )
    return checks, None


def _check_clerk_instruction_chain(
    *,
    lead: dict[str, Any],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None]:
    """When a routine clerk was cleared, identify who instructed/changed behind them and test for concrete fraud."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    pp = lead.get("primary_person") or {}
    cleared_clerk_name = _strip_paren(pp.get("name"))
    cleared_clerk_pid = _norm(pp.get("person_id"))

    incrim_signals = bundle_analysis.incriminating_signals()
    if not incrim_signals:
        checks.append(
            AppealCheck(
                check_name="clerk_instruction_chain",
                category="clerk_followed_instructions",
                status="passed",
                detail="No other employee has a concrete incriminating fact (bank diversion, unauthorized change, or directive) behind the cleared clerk.",
            )
        )
        return checks, None

    # Score candidate non-clerk actors implicated by concrete incriminating signals.
    # Never let a routine clerk's `dup_check` override outrank the bank-detail changer or beneficiary!
    has_non_dup_incrim = any(s.pattern != "duplicate_check_overridden" for s in incrim_signals)
    scored: dict[str, dict[str, Any]] = {}
    for sig in incrim_signals:
        if sig.pattern == "duplicate_check_overridden" and has_non_dup_incrim:
            continue
        # Collect actors from signal.implicated_people AND bank-detail changers / instructors in the bundle if payment_diverted
        actors: list[PersonRef] = list(sig.implicated_people)
        if sig.pattern == "payment_diverted_from_supplier_master":
            for f in bundle_analysis.facts:
                if f.subject_person is None:
                    continue
                if f.kind == "changed_field" and any(
                    tok in _norm(f.field_name) for tok in ("bank", "remittance", "account", "iban")
                ):
                    actors.append(f.subject_person)
                elif f.kind == "correspondence_sent" and set(f.metadata.get("instruction_tags") or []) & {
                    "bank_change_instruction",
                    "duplicate_or_reissue_instruction",
                }:
                    actors.append(f.subject_person)

        for actor in actors:
            staff = staff_index.resolve_person(
                name=actor.name,
                employee_id=actor.employee_id or actor.person_id,
            )
            if not staff:
                continue
            prof = bundle_analysis.person_profile(
                name=staff["Name"],
                person_id=staff.get("Person ID"),
                employee_id=staff.get("Employee no"),
            )
            # Never blame a passive clerk who only followed instructions
            if prof and "posting_clerk_following_instruction" in prof.passive_roles:
                continue
            # Never blame a routine clerk solely for `duplicate_check_overridden`
            if sig.pattern == "duplicate_check_overridden" and _is_routine_clerk_title(staff.get("Title")):
                continue
            # Prefer someone OTHER than the cleared routine clerk unless they themselves did unauthorized bank change
            is_same_as_cleared_clerk = (
                (cleared_clerk_pid and _norm(staff.get("Person ID")) == cleared_clerk_pid)
                or (cleared_clerk_name and _strip_paren(staff.get("Name")) == cleared_clerk_name)
            )
            if is_same_as_cleared_clerk and _is_routine_clerk_title(staff.get("Title")) and sig.pattern not in {
                "unauthorized_bank_detail_change",
                "employee_bank_changed_to_third_party",
            }:
                continue
            if not (prof and prof.has_active_role):
                continue

            key = str(staff.get("Person ID") or staff.get("Name"))
            slot = scored.setdefault(
                key,
                {"staff": staff, "signals": [], "doc_ids": [], "weight": 0},
            )
            if sig.pattern not in [s.pattern for s in slot["signals"]]:
                slot["signals"].append(sig)
                slot["weight"] += 4 if sig.pattern in {
                    "unauthorized_bank_detail_change",
                    "employee_bank_changed_to_third_party",
                } else (3 if sig.pattern in {
                    "instruction_to_override_or_divert",
                    "payment_diverted_from_supplier_master",
                } else 2)
            for sf in sig.supporting_facts:
                if sf.document_id in held_doc_ids and sf.document_id not in slot["doc_ids"]:
                    slot["doc_ids"].append(sf.document_id)

    if not scored:
        checks.append(
            AppealCheck(
                check_name="clerk_instruction_chain",
                category="clerk_followed_instructions",
                status="passed",
                detail="Incriminating document signals could not be linked to an active non-clerk employee.",
            )
        )
        return checks, None

    best = sorted(scored.values(), key=lambda x: (-x["weight"], -len(x["doc_ids"]), str(x["staff"].get("Name"))))[0]
    cand = best["staff"]
    sig_summaries = "; ".join(s.summary for s in best["signals"][:3])
    fact_detail = (
        f"Clearing the routine clerk missed the instructing/acting employee {cand['Name']} "
        f"({cand.get('Title')}, {cand.get('Employee no')}): {sig_summaries}"
    )
    checks.append(
        AppealCheck(
            check_name="clerk_instruction_chain",
            category="clerk_followed_instructions",
            status="failed",
            detail=fact_detail,
            document_id=best["doc_ids"][0] if best["doc_ids"] else None,
        )
    )
    return checks, {
        "staff": cand,
        "proving_document_ids": best["doc_ids"][:8],
        "contradicting_fact": fact_detail,
        "category": "clerk_followed_instructions",
    }


def _check_contract_clause_clearing(
    *,
    entries_pulled: Sequence[str],
    all_entries_summary: dict[str, dict[str, Any]],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None]:
    """Verify contract clause coverage for dates, amounts, and advance-billing / hold-release terms."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    contract_facts = [f for f in bundle_analysis.facts if f.kind == "contract_clause"]
    billing_overrides = [
        f for f in bundle_analysis.facts
        if f.kind == "control_override" and f.metadata.get("override_type") in {"billing_release", "release_hold"}
    ]
    shipments = [f for f in bundle_analysis.facts if f.kind == "shipment_recorded" and f.event_date is not None]
    invoices = [f for f in bundle_analysis.facts if f.kind == "invoice_recorded" and f.doc_type == "customer_invoice"]

    if not contract_facts and not billing_overrides:
        return checks, None

    pulled_metas = [all_entries_summary[tx] for tx in entries_pulled if tx in all_entries_summary]
    entry_dt = (pulled_metas[0].get("posting_date") if pulled_metas else None) or (
        invoices[0].event_date if invoices else None
    )
    entry_amt = (pulled_metas[0].get("amount") if pulled_metas else None) or (
        invoices[0].amount if invoices else None
    )

    # Check if any contract actually authorizes advance billing AND covers the entry date/amount.
    valid_advance_clause: Fact | None = None
    expired_or_mismatch_reasons: list[str] = []
    has_explicit_contract_violation = False

    for cf in contract_facts:
        ctype = _norm(cf.metadata.get("contract_type"))
        quote = _norm(cf.quote)
        is_adv = (
            "advance_billing" in ctype
            or "advance billing" in quote
            or "in advance of delivery" in quote
            or "bill and hold" in quote
            or "bill_and_hold" in ctype
        )
        t_start = _to_date(cf.metadata.get("term_start"))
        t_end = _to_date(cf.metadata.get("term_end"))
        signed_on = cf.event_date
        c_val = cf.amount

        date_ok = True
        if entry_dt is not None:
            if t_start is not None and entry_dt < t_start:
                date_ok = False
                has_explicit_contract_violation = True
                expired_or_mismatch_reasons.append(
                    f"entry date {entry_dt.isoformat()} precedes contract term start {t_start.isoformat()}"
                )
            if t_end is not None and entry_dt > t_end:
                date_ok = False
                has_explicit_contract_violation = True
                expired_or_mismatch_reasons.append(
                    f"entry date {entry_dt.isoformat()} is after contract term end {t_end.isoformat()}"
                )
            if signed_on is not None and signed_on > entry_dt:
                date_ok = False
                has_explicit_contract_violation = True
                expired_or_mismatch_reasons.append(
                    f"contract signed {signed_on.isoformat()} after entry date {entry_dt.isoformat()}"
                )
        amt_ok = True
        if entry_amt is not None and c_val is not None and c_val > Decimal("0") and entry_amt > c_val + _AMOUNT_TOLERANCE:
            amt_ok = False
            has_explicit_contract_violation = True
            expired_or_mismatch_reasons.append(
                f"amount {entry_amt:,.2f} exceeds contract value {c_val:,.2f}"
            )

        if is_adv and date_ok and amt_ok:
            valid_advance_clause = cf

    # Also check raw extracted text of contract_file PDFs/HTMLs (in case a PDF layout parsed partially)
    # when no explicit term/expiry/amount violation was found.
    raw_contract_authorizes_advance = False
    if valid_advance_clause is None and not has_explicit_contract_violation:
        for doc in documents:
            dtype = infer_doc_type(str(doc.get("filename") or ""))
            if dtype not in {"contract_file", "supplier_contract_file"}:
                continue
            txt_low = str(doc.get("extracted_text") or doc.get("text") or "").lower()
            if any(
                phrase in txt_low
                for phrase in (
                    "advance billing",
                    "in advance of delivery",
                    "bill and hold",
                    "bill-and-hold",
                )
            ):
                raw_contract_authorizes_advance = True
                break

    # Only overturn billing-hold override when shipment is demonstrably AFTER invoice/posting date
    # AND no valid advance-billing contract (parsed or extracted text) covers it!
    shipped_after_invoice = bool(
        entry_dt is not None
        and shipments
        and all(sh.event_date is not None and sh.event_date > entry_dt for sh in shipments)
    )
    if billing_overrides and shipped_after_invoice and valid_advance_clause is None and not raw_contract_authorizes_advance:
        bo = billing_overrides[0]
        actor = bo.subject_person
        # Check if a sales rep or manager instructed the hold release via correspondence
        instructors = [
            f for f in bundle_analysis.facts
            if f.kind == "correspondence_sent"
            and "hold_release_instruction" in (f.metadata.get("instruction_tags") or [])
            and f.subject_person is not None
        ]
        target_ref = instructors[0].subject_person if instructors else actor
        staff = (
            staff_index.resolve_person(
                name=target_ref.name,
                employee_id=target_ref.employee_id or target_ref.person_id,
            )
            if target_ref
            else None
        )
        if staff is not None:
            proving = [bo.document_id] if bo.document_id in held_doc_ids else []
            for extra in [*instructors[:1], *shipments[:1], *contract_facts[:1]]:
                if extra.document_id in held_doc_ids and extra.document_id not in proving:
                    proving.append(extra.document_id)
            reason_tail = (
                f" ({'; '.join(dict.fromkeys(expired_or_mismatch_reasons))})"
                if expired_or_mismatch_reasons
                else " (no signed in-term advance-billing clause covers this billing hold release)"
            )
            detail = (
                f"Billing hold overridden before shipment ({shipments[0].event_date.isoformat()} > "
                f"{entry_dt.isoformat() if entry_dt else 'invoice date'}) by/for {staff['Name']}{reason_tail}."
            )
            checks.append(
                AppealCheck(
                    check_name="contract_clause_coverage",
                    category="contract_clause",
                    status="failed",
                    detail=detail,
                    document_id=proving[0] if proving else None,
                )
            )
            return checks, {
                "staff": staff,
                "proving_document_ids": proving[:8],
                "contradicting_fact": detail,
                "category": "contract_clause",
            }

    if valid_advance_clause is not None:
        checks.append(
            AppealCheck(
                check_name="contract_clause_coverage",
                category="contract_clause",
                status="passed",
                detail=f"Contract clause ({valid_advance_clause.source_span}) covers entry dates and terms.",
                document_id=valid_advance_clause.document_id if valid_advance_clause.document_id in held_doc_ids else None,
            )
        )
    else:
        checks.append(
            AppealCheck(
                check_name="contract_clause_coverage",
                category="contract_clause",
                status="passed",
                detail="No unauthorized billing-hold release or contract date/amount violation found on held documents.",
            )
        )
    return checks, None


def _check_typed_fact_contradictions(
    *,
    lead: dict[str, Any],
    entries_pulled: Sequence[str],
    all_entries_summary: dict[str, dict[str, Any]],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None]:
    """Sweep `docparse` incriminating signals for concrete facts that contradict any clearance."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    incrim = bundle_analysis.incriminating_signals()
    if not incrim:
        checks.append(
            AppealCheck(
                check_name="typed_fact_contradiction",
                category="typed_facts",
                status="passed",
                detail="No incriminating typed facts found in held document bundle.",
            )
        )
        return checks, None

    # Prioritize primary wrongdoing signals over secondary clerk overrides (`duplicate_check_overridden`).
    _sig_priority = {
        "unauthorized_bank_detail_change": 0,
        "employee_bank_changed_to_third_party": 0,
        "pay_after_leave_date": 1,
        "receipt_claim_mismatch": 1,
        "instruction_to_override_or_divert": 2,
        "payment_diverted_from_supplier_master": 3,
        "duplicate_check_overridden": 9,
    }
    ordered_incrim = sorted(incrim, key=lambda s: _sig_priority.get(s.pattern, 5))

    for sig in ordered_incrim:
        # Skip approval_outside_limit_or_delegation here because _check_delegation_clearing handles it with full scope/date check
        if sig.pattern == "approval_outside_limit_or_delegation":
            continue

        candidate_refs: list[PersonRef] = list(sig.implicated_people)
        if sig.pattern == "pay_after_leave_date":
            # In ghost/terminated payroll, the culprit is usually the payroll/HR/GL actor who changed payroll bank
            # details or approved off-cycle pay, NOT the terminated employee!
            changers = [
                f.subject_person
                for f in bundle_analysis.facts
                if f.kind in {"changed_field", "correspondence_sent", "prepared"}
                and f.subject_person is not None
            ]
            ben_holders = [
                prof.person
                for prof in bundle_analysis.people.values()
                if "beneficiary_account_holder" in prof.actor_roles
            ]
            candidate_refs = [*changers, *ben_holders, *candidate_refs]
        elif sig.pattern == "payment_diverted_from_supplier_master":
            # Only consider bank-detail changers and directive instructors (never an AP clerk who only changed `dup_check`!)
            bank_changers = [
                f.subject_person
                for f in bundle_analysis.facts
                if f.kind == "changed_field"
                and f.subject_person is not None
                and any(tok in _norm(f.field_name) for tok in ("bank", "remittance", "account", "iban"))
            ]
            instructors = [
                prof.person
                for prof in bundle_analysis.people.values()
                if "instructor" in prof.actor_roles
            ]
            candidate_refs = [*bank_changers, *instructors, *candidate_refs]

        for ref in candidate_refs:
            staff = staff_index.resolve_person(name=ref.name, employee_id=ref.employee_id or ref.person_id)
            if not staff:
                continue
            prof = bundle_analysis.person_profile(
                name=staff["Name"],
                person_id=staff.get("Person ID"),
                employee_id=staff.get("Employee no"),
            )
            if prof and "posting_clerk_following_instruction" in prof.passive_roles:
                continue
            if sig.pattern == "duplicate_check_overridden" and _is_routine_clerk_title(staff.get("Title")):
                continue
            if not (prof and prof.has_active_role):
                continue

            proving = [f.document_id for f in sig.supporting_facts if f.document_id in held_doc_ids]
            for sf in prof.supporting_facts:
                if sf.document_id in held_doc_ids and sf.document_id not in proving:
                    proving.append(sf.document_id)
            if not proving:
                continue
            detail = f"Typed-fact signal '{sig.pattern}' implicates {staff['Name']}: {sig.summary}"
            checks.append(
                AppealCheck(
                    check_name="typed_fact_contradiction",
                    category="typed_facts",
                    status="failed",
                    detail=detail,
                    document_id=proving[0],
                    entry_number=entries_pulled[0] if entries_pulled else None,
                )
            )
            return checks, {
                "staff": staff,
                "proving_document_ids": proving[:8],
                "contradicting_fact": detail,
                "category": "typed_facts",
            }

    checks.append(
        AppealCheck(
            check_name="typed_fact_contradiction",
            category="typed_facts",
            status="passed",
            detail="Incriminating signals did not map to an unexcused active employee in held documents.",
        )
    )
    return checks, None


def _check_approval_override_impersonation(
    *,
    entries_pulled: Sequence[str],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[list[AppealCheck], dict[str, Any] | None]:
    """Test 'approved by X' clearances for approval overrides executed in another person's name."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}

    # 1. Check entry_change_history rows where Changed by != 'approved as <other_pid>'
    for fact in bundle_analysis.facts:
        if fact.kind != "changed_field" or fact.subject_person is None:
            continue
        if _norm(fact.field_name) not in {"approval", "approval_route", "approved_by"}:
            continue
        new_val = str(fact.new_value or "")
        m = _APPROVED_AS_PID_RE.search(new_val)
        if not m:
            continue
        claimed_approver_id = m.group(1).strip()
        changer_staff = staff_index.resolve_person(
            name=fact.subject_person.name,
            employee_id=fact.subject_person.employee_id or fact.subject_person.person_id,
        )
        if not changer_staff:
            continue
        changer_pid = _norm(changer_staff.get("Person ID"))
        changer_emp = _norm(changer_staff.get("Employee no"))
        if _norm(claimed_approver_id) not in {changer_pid, changer_emp}:
            impersonated = staff_index.resolve_person(employee_id=claimed_approver_id)
            imp_label = (
                f"{impersonated['Name']} ({claimed_approver_id})"
                if impersonated
                else claimed_approver_id
            )
            proving = [fact.document_id] if fact.document_id in held_doc_ids else []
            for d in documents:
                did = str(d.get("document_id") or "")
                dtype = infer_doc_type(str(d.get("filename") or ""))
                if did and dtype in {"journal_voucher", "wire_instruction", "entry_change_history"} and did not in proving:
                    proving.append(did)
            detail = (
                f"Approval on {entries_pulled[0] if entries_pulled else 'entry'} was NOT genuinely approved by "
                f"{imp_label}: {fact.filename} shows {changer_staff['Name']} ({changer_staff.get('Person ID')}) "
                f"overrode approval in another person's name ('{fact.old_value}' -> '{new_val}')."
            )
            checks.append(
                AppealCheck(
                    check_name="approval_override_impersonation",
                    category="delegation",
                    status="failed",
                    detail=detail,
                    document_id=proving[0] if proving else None,
                    entry_number=entries_pulled[0] if entries_pulled else None,
                )
            )
            return checks, {
                "staff": changer_staff,
                "proving_document_ids": proving[:8],
                "contradicting_fact": detail,
                "category": "delegation",
            }

    # 2. Check journal_voucher where approval_route == 'override' and approval_recorded_by != approved_by
    parsed_docs = parse_bundle(documents)
    for pdoc in parsed_docs:
        rec = pdoc.record
        if pdoc.doc_type != "journal_voucher" or rec is None:
            continue
        route = _norm(getattr(rec, "approval_route", None))
        rec_by = getattr(rec, "approval_recorded_by", None)
        app_by = getattr(rec, "approved_by", None)
        if route == "override" and rec_by is not None and app_by is not None and not rec_by.matches(app_by):
            actor_staff = staff_index.resolve_person(
                name=rec_by.name,
                employee_id=rec_by.employee_id or rec_by.person_id,
            )
            if actor_staff:
                proving = [pdoc.document_id] if pdoc.document_id in held_doc_ids else []
                detail = (
                    f"Journal voucher {pdoc.filename} shows approval_route=override where "
                    f"{actor_staff['Name']} recorded approval in {app_by.name}'s name."
                )
                checks.append(
                    AppealCheck(
                        check_name="approval_override_impersonation",
                        category="delegation",
                        status="failed",
                        detail=detail,
                        document_id=pdoc.document_id if pdoc.document_id in held_doc_ids else None,
                        entry_number=entries_pulled[0] if entries_pulled else None,
                    )
                )
                return checks, {
                    "staff": actor_staff,
                    "proving_document_ids": proving[:8],
                    "contradicting_fact": detail,
                    "category": "delegation",
                }

    checks.append(
        AppealCheck(
            check_name="approval_override_impersonation",
            category="delegation",
            status="passed",
            detail="No approval override recorded in another employee's name on held documents.",
        )
    )
    return checks, None


def _check_payee_against_staff_records(
    *,
    lead: dict[str, Any],
    entries_pulled: Sequence[str],
    all_entries_summary: dict[str, dict[str, Any]],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
    find_person_payroll_entry_fn: Callable[[dict[str, Any]], str | None] | None = None,
    can_pull_more: bool = False,
) -> tuple[list[AppealCheck], dict[str, Any] | None, tuple[str, str] | None]:
    """Test 'unrelated third-party payee' clearances against staff bank accounts (current/former) and home addresses."""
    checks: list[AppealCheck] = []
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    doc_types_held = {infer_doc_type(str(d.get("filename") or "")) for d in documents}

    # Never flag legitimate employee payroll or expense-claim disbursements for paying the employee's own account!
    pulled_sources = {
        _norm(all_entries_summary[tx].get("source"))
        for tx in entries_pulled
        if tx in all_entries_summary and all_entries_summary[tx].get("source")
    }
    pulled_memos = " ".join(
        _norm(all_entries_summary[tx].get("memo"))
        for tx in entries_pulled
        if tx in all_entries_summary
    )
    if (
        any("payroll" in s or "expense" in s for s in pulled_sources)
        or "claim_form" in doc_types_held
        or ("payroll" in pulled_memos and "wire_instruction" not in doc_types_held and "payment_instruction" not in doc_types_held)
    ):
        return checks, None, None

    # Collect paid beneficiary accounts & payee_setup addresses (only from external vendor/wire payments)
    payee_accounts: dict[str, list[Fact]] = {}
    payee_addresses: dict[str, list[Fact]] = {}
    payee_enterers: list[PersonRef] = []

    for f in bundle_analysis.facts:
        if f.kind == "payment_routed" and f.account and f.metadata.get("direction") != "paid_in":
            if f.metadata.get("source") == "claim_form":
                continue
            desc_low = _norm(f.metadata.get("description") or f.metadata.get("purpose"))
            if any(tok in desc_low for tok in ("payroll", "salary", "wages", "expense claim", "expense reimbursement")):
                continue
            payee_accounts.setdefault(f.account.upper(), []).append(f)
        elif f.kind == "account_held_by" and f.metadata.get("source") == "payee_setup":
            if f.account:
                payee_accounts.setdefault(f.account.upper(), []).append(f)
            addr = _norm_address(f.metadata.get("address"))
            if addr:
                payee_addresses.setdefault(addr, []).append(f)
        elif f.kind == "account_held_by" and f.doc_type == "account_holder":
            addr = _norm_address(f.metadata.get("holder_address"))
            if addr:
                payee_addresses.setdefault(addr, []).append(f)
        elif f.kind == "control_override" and f.metadata.get("override_type") == "manual_payee_account_entry":
            if f.subject_person:
                payee_enterers.append(f.subject_person)

    if not payee_accounts and not payee_addresses:
        return checks, None, None

    # Build staff account index (from personnel_file AND payroll bank_change_history old/new accounts!)
    staff_accts: dict[str, tuple[dict[str, Any], str, str]] = {}  # acct -> (staff, source_label, doc_id)
    staff_addrs: dict[str, tuple[dict[str, Any], str, str]] = {}  # norm_addr -> (staff, source_label, doc_id)
    staff_with_hr_docs: set[str] = set()

    for f in bundle_analysis.facts:
        if f.kind == "employment_record" and f.subject_person is not None:
            st = staff_index.resolve_person(
                name=f.subject_person.name,
                employee_id=f.subject_person.employee_id or f.subject_person.person_id,
            )
            if not st:
                continue
            staff_with_hr_docs.add(_norm(st.get("Person ID") or st.get("Name")))
            for key_name, label in (
                ("payroll_account", "payroll account"),
                ("expense_reimbursement_account", "expense reimbursement account"),
            ):
                acct = str(f.metadata.get(key_name) or "").strip().upper()
                if acct and _norm(acct) not in _EMPTY_MARKERS:
                    staff_accts.setdefault(acct, (st, label, f.document_id))
            home_a = _norm_address(f.metadata.get("home_address"))
            if home_a:
                staff_addrs.setdefault(home_a, (st, "home address", f.document_id))
        elif f.kind == "household_contact" and f.target_person is not None:
            st = staff_index.resolve_person(
                name=f.target_person.name,
                employee_id=f.target_person.employee_id or f.target_person.person_id,
            )
            if st:
                c_addr = _norm_address(f.metadata.get("address"))
                if c_addr:
                    staff_addrs.setdefault(c_addr, (st, "household contact address", f.document_id))

    for bch in _parse_bank_change_history_docs(documents):
        st = staff_index.resolve_person(
            name=bch.get("name"),
            employee_id=bch.get("employee_id") or bch.get("person_id"),
        )
        if not st:
            continue
        staff_with_hr_docs.add(_norm(st.get("Person ID") or st.get("Name")))
        for label, acct, changed_on in bch["accounts"]:
            lbl = f"{label.replace('_', ' ')} (changed {changed_on})" if changed_on else label.replace("_", " ")
            staff_accts.setdefault(acct, (st, lbl, bch["document_id"]))

    # Match 1: Payee bank account == an employee's current or former payroll/expense account!
    for acct, pfacts in payee_accounts.items():
        if acct not in staff_accts:
            continue
        st, lbl, hr_doc_id = staff_accts[acct]
        # Respect timely prior disclosure if the employee disclosed this supplier before the posting!
        discs = _match_disclosures_for_person_entity(
            staff_row=st,
            lead=lead,
            documents=documents,
            disclosures=getattr(staff_index, "disclosures", ()) or (),
        )
        if discs:
            continue
        proving = [f.document_id for f in pfacts if f.document_id in held_doc_ids]
        if hr_doc_id in held_doc_ids and hr_doc_id not in proving:
            proving.append(hr_doc_id)
        detail = (
            f"Payee account {acct} is NOT an unrelated third party: it matches {st['Name']}'s "
            f"{lbl} ({hr_doc_id or 'payroll record'})."
        )
        checks.append(
            AppealCheck(
                check_name="payee_matches_staff_account",
                category="no_evidence_found",
                status="failed",
                detail=detail,
                document_id=proving[0] if proving else None,
                entry_number=entries_pulled[0] if entries_pulled else None,
            )
        )
        return checks, {
            "staff": st,
            "proving_document_ids": proving[:8],
            "contradicting_fact": detail,
            "category": "payee_staff_link",
        }, None

    # Match 2: Payee setup / account holder address == an employee's home address!
    for norm_addr, pfacts in payee_addresses.items():
        if norm_addr not in staff_addrs:
            continue
        st, lbl, hr_doc_id = staff_addrs[norm_addr]
        discs = _match_disclosures_for_person_entity(
            staff_row=st,
            lead=lead,
            documents=documents,
            disclosures=getattr(staff_index, "disclosures", ()) or (),
        )
        if discs:
            continue
        # Only overturn if this employee ALSO has an active role on the entry (e.g. keyed payee, prepared, approved, overrode)
        prof = bundle_analysis.person_profile(
            name=st["Name"], person_id=st.get("Person ID"), employee_id=st.get("Employee no")
        )
        if not (prof and prof.has_active_role):
            continue
        proving = [f.document_id for f in pfacts if f.document_id in held_doc_ids]
        if hr_doc_id in held_doc_ids and hr_doc_id not in proving:
            proving.append(hr_doc_id)
        detail = (
            f"Payee address on {pfacts[0].filename} matches {st['Name']}'s {lbl} "
            f"({hr_doc_id or 'personnel_file'}), and {st['Name']} acted as {', '.join(prof.actor_roles)}."
        )
        checks.append(
            AppealCheck(
                check_name="payee_matches_staff_address",
                category="no_evidence_found",
                status="failed",
                detail=detail,
                document_id=proving[0] if proving else None,
                entry_number=entries_pulled[0] if entries_pulled else None,
            )
        )
        return checks, {
            "staff": st,
            "proving_document_ids": proving[:8],
            "contradicting_fact": detail,
            "category": "payee_staff_link",
        }, None

    # Hop 2 request: if this is an unlisted manual wire with NO registry_extract (or manual payee entry / override)
    # and we have not yet checked the preparer/keyer's own personnel_file / bank_change_history, request 1 payroll entry!
    doc_types_held = {infer_doc_type(str(d.get("filename") or "")) for d in documents}
    is_unverified_wire = (
        "wire_instruction" in doc_types_held
        and "registry_extract" not in doc_types_held
        and (bool(payee_enterers) or any(f.kind == "control_override" for f in bundle_analysis.facts))
    )
    if is_unverified_wire and can_pull_more and find_person_payroll_entry_fn is not None:
        actors_to_check: list[PersonRef] = list(payee_enterers)
        for f in bundle_analysis.facts:
            if f.doc_type in {"wire_instruction", "journal_voucher"} and f.kind in {"prepared", "approved"} and f.subject_person:
                actors_to_check.append(f.subject_person)
        for ref in actors_to_check:
            st = staff_index.resolve_person(name=ref.name, employee_id=ref.employee_id or ref.person_id)
            if not st:
                continue
            if _norm(st.get("Person ID") or st.get("Name")) in staff_with_hr_docs:
                continue
            pay_entry = find_person_payroll_entry_fn(st)
            if pay_entry and pay_entry not in set(entries_pulled):
                checks.append(
                    AppealCheck(
                        check_name="payee_staff_cross_check",
                        category="no_evidence_found",
                        status="inconclusive",
                        detail=(
                            f"Unlisted wire payee has no registry extract; need {st['Name']}'s payroll entry "
                            f"{pay_entry} (bank_change_history / personnel_file) to check account and home address."
                        ),
                        entry_number=pay_entry,
                    )
                )
                return checks, None, (pay_entry, "bank_change_history")

    checks.append(
        AppealCheck(
            check_name="payee_staff_cross_check",
            category="no_evidence_found",
            status="passed",
            detail="No payee account or address matched any held employee payroll/personnel record.",
        )
    )
    return checks, None, None


def _check_missing_decisive_docs(
    *,
    lead: dict[str, Any],
    entries_pulled: Sequence[str],
    all_entries_summary: dict[str, dict[str, Any]],
    documents: Sequence[dict[str, Any]],
    person_screen_row: dict[str, Any] | None,
    can_pull_more: bool,
) -> tuple[list[AppealCheck], tuple[str, str] | None]:
    """Check whether decisive document types were missing or an uncovered linked entry remains unpulled."""
    checks: list[AppealCheck] = []
    pulled_set = set(entries_pulled)
    held_types = {infer_doc_type(str(d.get("filename") or "")) for d in documents if d.get("filename")}

    # Determine unpulled candidate entries on this lead
    all_tx = list(
        dict.fromkeys(
            [*(lead.get("diagnostic_transaction_ids") or []), *(lead.get("all_transaction_ids") or [])]
        )
    )
    unpulled = [str(tx).strip() for tx in all_tx if str(tx).strip() and str(tx).strip() not in pulled_set]

    # 1. Check person_screen uncovered entries not yet pulled
    if person_screen_row and float(person_screen_row.get("total_score") or 0.0) > 0:
        rec_pbc = person_screen_row.get("decisive_recommendation") or {}
        rec_entry = str(rec_pbc.get("entry_number") or "").strip()
        rec_doc_type = str(rec_pbc.get("document_type") or "entry_change_history").strip()
        uncovered_entries = [str(e).strip() for e in (person_screen_row.get("evidence_entries") or []) if str(e).strip()]
        # Only pull an uncovered entry that belongs to THIS lead (avoid jumping to an unrelated lead's entries)
        lead_tx_set = set(all_tx)
        target_uncovered = (
            rec_entry
            if (rec_entry and rec_entry not in pulled_set and rec_entry in lead_tx_set)
            else next((e for e in uncovered_entries if e not in pulled_set and e in lead_tx_set), None)
        )
        if target_uncovered and can_pull_more:
            checks.append(
                AppealCheck(
                    check_name="person_screen_uncovered",
                    category="no_evidence_found",
                    status="inconclusive",
                    detail=(
                        f"Person screen flags uncovered entry {target_uncovered} on this lead "
                        f"({rec_pbc.get('reason') or 'uncovered action'}) which was not yet pulled."
                    ),
                    entry_number=target_uncovered,
                )
            )
            return checks, (target_uncovered, rec_doc_type)

    # 2. Check if the held bundle completely lacked core decisive doc types for its source journal
    first_src = ""
    for tx in entries_pulled:
        if tx in all_entries_summary and all_entries_summary[tx].get("source"):
            first_src = _norm(all_entries_summary[tx]["source"])
            break
    expected = _EXPECTED_DECISIVE_DOCS_BY_SOURCE.get(first_src, ("entry_change_history", "entry_correspondence"))
    missing = [dt for dt in expected if dt not in held_types]

    # Only request one more entry if bundle is empty OR lacks BOTH entry_change_history and entry_correspondence
    # (or lacks the primary proving doc for its source journal) AND an unpulled entry exists.
    lacks_core = (not documents) or (
        "entry_change_history" not in held_types and "entry_correspondence" not in held_types
    )
    if lacks_core and unpulled and can_pull_more:
        # Prefer an unpulled entry from a different source (e.g. AP invoice when Cash Disbursement was pulled)
        preferred = next(
            (
                tx
                for tx in unpulled
                if tx in all_entries_summary and _norm(all_entries_summary[tx].get("source")) != first_src
            ),
            unpulled[0],
        )
        wanted_type = missing[0] if missing else "entry_change_history"
        checks.append(
            AppealCheck(
                check_name="decisive_doc_completeness",
                category="no_evidence_found",
                status="inconclusive",
                detail=(
                    f"Held bundle lacked decisive document types ({', '.join(missing[:3]) or 'core docs'}); "
                    f"linked entry {preferred} may hold {wanted_type}."
                ),
                entry_number=preferred,
            )
        )
        return checks, (preferred, wanted_type)

    checks.append(
        AppealCheck(
            check_name="decisive_doc_completeness",
            category="no_evidence_found",
            status="passed",
            detail=(
                f"Held bundle contains {len(documents)} document(s) including "
                f"{', '.join(sorted(held_types & set(expected))) or 'supporting records'}."
            ),
        )
    )
    return checks, None


# ---------------------------------------------------------------------------
# Optional Prosecutor Free-Text Model Check (Strictly Verified Against Facts)
# ---------------------------------------------------------------------------


def _collect_substantive_free_text(documents: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract only substantive free-text snippets (correspondence bodies, notes, contract clauses)."""
    snippets: list[dict[str, str]] = []
    total_chars = 0
    for doc in documents:
        did = str(doc.get("document_id") or "")
        fn = str(doc.get("filename") or did)
        dtype = infer_doc_type(fn)
        if dtype not in {
            "entry_correspondence",
            "claim_form",
            "contract_file",
            "supplier_contract_file",
            "entry_change_history",
            "vendor_change_history",
            "journal_voucher",
        }:
            continue
        text = str(doc.get("extracted_text") or doc.get("text") or "").strip()
        if not text:
            continue
        low = text.lower()
        # Skip empty mail archive / change history boilerplate
        if dtype == "entry_correspondence" and "messages found" in low and "none recorded" in low:
            continue
        if dtype == "entry_change_history" and "none recorded" in low and len(text) < 400:
            continue
        chunk = text[:2500]
        if total_chars + len(chunk) > APPEAL_FREE_TEXT_MAX_CHARS:
            break
        snippets.append({"document_id": did, "filename": fn, "doc_type": dtype, "text": chunk})
        total_chars += len(chunk)
    return snippets


def make_gemini_free_text_caller(
    *,
    genai_client: Any,
    model_chain: Sequence[str] = (GEMINI_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL, GEMINI_LAST_FALLBACK_MODEL),
    counter: Any | None = None,
    max_calls: int = 0,
    genai_log_path: Path | None = None,
    max_retries: int = 1,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Callable[..., dict[str, Any] | None]:
    """Build a resilient Gemini free-text caller with backoff, fallback, and structured genai logging."""
    chain = list(dict.fromkeys(m for m in model_chain if m))

    def _caller(
        *,
        lead_id: str,
        clearing_reason_kind: str,
        clearing_summary: str,
        free_text_snippets: list[dict[str, str]],
        typed_facts_summary: list[str],
        staff_names: list[str],
    ) -> dict[str, Any] | None:
        """Ask the configured Gemini model chain to check free text against the stated clearing reason."""
        payload = {
            "lead_id": lead_id,
            "clearing_reason_kind": clearing_reason_kind,
            "stated_clearing_reason": clearing_summary,
            "typed_facts_already_extracted": typed_facts_summary[:30],
            "known_staff_in_bundle": staff_names[:20],
            "free_text_documents": free_text_snippets,
        }
        system_instruction = (
            "You are the PROSECUTOR in a forensic audit appeal court. "
            "Deterministic checks already verified dates, limits, delegations, and tables. "
            "Your ONLY job is to read the free-text correspondence, notes, and contract prose to check "
            "whether an explicit verbatim sentence directly contradicts the stated clearing reason "
            "(for example: a cancelled trip contradicting an expense allowance, a hidden instruction to "
            "bypass controls or falsify a record, a post-hoc cover-up, or an unauthorized side agreement). "
            "Do NOT re-argue circumstantial anomalies or speculate. Set contradiction_found=false unless "
            "you copy an exact verbatim quote (>= 15 characters) from one of the provided documents that "
            "factually contradicts the clearing reason."
        )
        prompt = (
            "Test the stated clearing reason against the free-text documents below. Return strict JSON.\n\n"
            + json.dumps(payload, indent=2, ensure_ascii=False)
        )
        gen_config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=GEMINI_TEMPERATURE,
            response_mime_type="application/json",
            response_schema=_ProsecutorFreeTextClaim,
            thinking_config=types.ThinkingConfig(thinking_budget=GEMINI_THINKING_BUDGET),
            max_output_tokens=min(2048, GEMINI_MAX_RESPONSE_TOKENS),
        )
        for model_name in chain:
            for attempt in range(max_retries + 1):
                call_num = counter.consume(model_name, max_calls) if counter is not None else 0
                t0 = time.perf_counter()
                try:
                    resp = genai_client.models.generate_content(
                        model=model_name,
                        contents=[prompt],
                        config=gen_config,
                    )
                    parsed = getattr(resp, "parsed", None)
                    if isinstance(parsed, _ProsecutorFreeTextClaim):
                        claim = parsed
                    elif isinstance(parsed, dict):
                        claim = _ProsecutorFreeTextClaim.model_validate(parsed)
                    else:
                        claim = _ProsecutorFreeTextClaim.model_validate_json(getattr(resp, "text", "") or "{}")
                    result = claim.model_dump()
                    result["model_used"] = model_name
                    if genai_log_path is not None:
                        genai_log_path.parent.mkdir(parents=True, exist_ok=True)
                        with open(genai_log_path, "a", encoding="utf-8") as fh:
                            fh.write(
                                json.dumps(
                                    {
                                        "ts": datetime.now(timezone.utc).isoformat(),
                                        "kind": "appeal_prosecutor_free_text",
                                        "call_number": call_num,
                                        "lead_id": lead_id,
                                        "model": model_name,
                                        "attempt": attempt + 1,
                                        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                                        "prompt_chars": len(prompt),
                                        "output": result,
                                    },
                                    ensure_ascii=False,
                                )
                                + "\n"
                            )
                    return result
                except Exception as exc:
                    if _is_model_unavailable_error(exc):
                        break
                    if _is_transient_gemini_error(exc):
                        if attempt < max_retries:
                            sleep_fn(min(GEMINI_BACKOFF_BASE_SECONDS * (2**attempt), GEMINI_BACKOFF_MAX_SECONDS))
                            continue
                        break
                    return None
        return None

    return _caller


def _verify_free_text_claim_against_facts(
    *,
    claim: dict[str, Any],
    documents: Sequence[dict[str, Any]],
    bundle_analysis: BundleAnalysis,
    staff_index: Any,
) -> tuple[bool, str, dict[str, Any] | None]:
    """Verify a model free-text Prosecutor claim against held documents and typed facts."""
    if not claim.get("contradiction_found"):
        return False, "free-text model found no factual contradiction", None

    cited_id = str(claim.get("cited_document_id") or "").strip()
    quote = str(claim.get("exact_verbatim_quote") or "").strip()
    docs_by_id = {str(d.get("document_id") or ""): d for d in documents if d.get("document_id")}
    doc = docs_by_id.get(cited_id)
    if doc is None:
        return False, f"rejected unverified claim: cited document '{cited_id}' is not in held bundle", None

    doc_text_norm = _norm(doc.get("extracted_text") or doc.get("text") or "")
    quote_norm = _norm(quote)
    if len(quote_norm) < 15 or quote_norm not in doc_text_norm:
        return False, f"rejected unverified claim: quote not found verbatim in {cited_id}", None

    staff = staff_index.resolve_person(
        name=claim.get("candidate_name"),
        employee_id=claim.get("candidate_employee_id"),
    )
    if staff is None:
        return False, f"rejected unverified claim: candidate '{claim.get('candidate_name')}' not in staff directory", None

    prof = bundle_analysis.person_profile(
        name=staff["Name"],
        person_id=staff.get("Person ID"),
        employee_id=staff.get("Employee no"),
    )
    if prof and "posting_clerk_following_instruction" in prof.passive_roles:
        return False, f"rejected claim: {staff['Name']} only followed written instructions as posting clerk", None

    has_active = bool(prof and prof.has_active_role)
    if not has_active:
        ev = extract_actor_evidence(
            staff["Name"],
            documents,
            candidate_person_id=staff.get("Person ID"),
            candidate_employee_id=staff.get("Employee no"),
        )
        has_active = ev.has_active_role
    if not has_active:
        return False, f"rejected claim: {staff['Name']} has no verified active role in typed facts", None

    explanation = str(claim.get("explanation") or claim.get("contradicted_clearing_claim") or "").strip()
    detail = f"Verified free-text contradiction in {cited_id} ({doc.get('filename') or cited_id}): \"{quote}\" — {explanation}"
    return True, detail, {
        "staff": staff,
        "proving_document_ids": [cited_id],
        "contradicting_fact": detail,
        "category": "free_text",
    }


# ---------------------------------------------------------------------------
# Public Entry Point 1: Prosecutor Pass (Challenges Clearances)
# ---------------------------------------------------------------------------


def run_prosecutor_appeal(
    *,
    lead: dict[str, Any],
    original_decision: str,
    clearing_summary: str,
    clearing_reasoning: str = "",
    entries_pulled: Sequence[str],
    documents: Sequence[dict[str, Any]],
    ledger_rows: Sequence[dict[str, Any]],
    staff_index: Any,
    all_lead_ledger_rows: Sequence[dict[str, Any]] | None = None,
    is_only_routine_clerk: bool = False,
    is_disclosed_interest: bool = False,
    gate_blocked_rules: Sequence[str] = (),
    person_screen_index: dict[str, dict[str, Any]] | None = None,
    can_pull_more: bool = False,
    find_person_payroll_entry_fn: Callable[[dict[str, Any]], str | None] | None = None,
    model_caller: Callable[..., dict[str, Any] | None] | None = None,
) -> AppealResult:
    """Challenge a proposed clearance against held documents, typed facts, free records, and other lead entries."""
    prepared_docs = _prepare_documents(documents)
    known_emps = _staff_known_employees(staff_index)
    bundle_analysis = analyze_bundle(
        prepared_docs,
        delegations=getattr(staff_index, "delegations", ()) or (),
        known_employees=known_emps,
    )
    all_rows = list(all_lead_ledger_rows) if all_lead_ledger_rows is not None else list(ledger_rows)
    all_entries_summary = _group_ledger_entries(all_rows)
    # Merge pulled ledger_rows in case all_lead_ledger_rows was partial
    for tx, meta in _group_ledger_entries(ledger_rows).items():
        all_entries_summary.setdefault(tx, meta)

    primary_kind, all_kinds = classify_clearing_reasons(
        lead=lead,
        clearing_summary=clearing_summary,
        clearing_reasoning=clearing_reasoning,
        is_only_routine_clerk=is_only_routine_clerk,
        is_disclosed_interest=is_disclosed_interest,
        gate_blocked_rules=gate_blocked_rules,
    )

    pp = lead.get("primary_person") or {}
    ps_row = _lookup_person_screen(
        person_screen_index,
        name=pp.get("name"),
        person_id=pp.get("person_id"),
        employee_id=pp.get("employee_id"),
    )

    checks: list[AppealCheck] = []
    overturn_payload: dict[str, Any] | None = None
    need_more_req: tuple[str, str] | None = None

    # 1a. Approval override impersonation check (always test "approved by X" against override in someone else's name)
    if overturn_payload is None:
        c_imp, ov_imp = _check_approval_override_impersonation(
            entries_pulled=entries_pulled,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_imp)
        if ov_imp is not None:
            overturn_payload = ov_imp

    # 1b. Delegation check (always run if delegation-classified OR held docs show self-approval/override)
    has_self_or_override_fact = any(
        (f.kind == "approved" and f.metadata.get("self_approved"))
        or (f.kind == "control_override" and f.metadata.get("override_type") == "journal_approval_override")
        for f in bundle_analysis.facts
    )
    if overturn_payload is None and ("delegation" in all_kinds or has_self_or_override_fact):
        c_del, ov_del, nm_del = _check_delegation_clearing(
            lead=lead,
            entries_pulled=entries_pulled,
            all_entries_summary=all_entries_summary,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_del)
        if ov_del is not None:
            overturn_payload = ov_del
        elif nm_del is not None and need_more_req is None:
            need_more_req = nm_del

    # 1c. Payee vs staff accounts (including former payroll accounts) and home addresses
    if overturn_payload is None:
        c_pay, ov_pay, nm_pay = _check_payee_against_staff_records(
            lead=lead,
            entries_pulled=entries_pulled,
            all_entries_summary=all_entries_summary,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
            find_person_payroll_entry_fn=find_person_payroll_entry_fn,
            can_pull_more=can_pull_more and need_more_req is None,
        )
        checks.extend(c_pay)
        if ov_pay is not None:
            overturn_payload = ov_pay
        elif nm_pay is not None and need_more_req is None:
            need_more_req = nm_pay

    # 2. Disclosure check
    if overturn_payload is None and (
        "disclosure" in all_kinds
        or any(f.kind in {"company_ownership", "company_officer"} for f in bundle_analysis.facts)
    ):
        c_disc, ov_disc = _check_disclosure_clearing(
            lead=lead,
            entries_pulled=entries_pulled,
            all_entries_summary=all_entries_summary,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_disc)
        if ov_disc is not None:
            overturn_payload = ov_disc

    # 3. Policy allowance check
    if overturn_payload is None and (
        "policy_allowance" in all_kinds
        or any(f.doc_type == "claim_form" for f in bundle_analysis.facts)
    ):
        c_pol, ov_pol = _check_policy_allowance_clearing(
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_pol)
        if ov_pol is not None:
            overturn_payload = ov_pol

    # 4. Clerk followed instructions check
    if overturn_payload is None and "clerk_followed_instructions" in all_kinds:
        c_clk, ov_clk = _check_clerk_instruction_chain(
            lead=lead,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_clk)
        if ov_clk is not None:
            overturn_payload = ov_clk

    # 5. Contract clause check
    if overturn_payload is None and (
        "contract_clause" in all_kinds
        or any(f.kind == "contract_clause" for f in bundle_analysis.facts)
    ):
        c_con, ov_con = _check_contract_clause_clearing(
            entries_pulled=entries_pulled,
            all_entries_summary=all_entries_summary,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_con)
        if ov_con is not None:
            overturn_payload = ov_con

    # 6. General typed-fact contradiction sweep
    if overturn_payload is None:
        c_tf, ov_tf = _check_typed_fact_contradictions(
            lead=lead,
            entries_pulled=entries_pulled,
            all_entries_summary=all_entries_summary,
            documents=prepared_docs,
            bundle_analysis=bundle_analysis,
            staff_index=staff_index,
        )
        checks.extend(c_tf)
        if ov_tf is not None:
            overturn_payload = ov_tf

    # 7. Decisive document completeness / person_screen uncovered entry check
    if overturn_payload is None and need_more_req is None:
        c_miss, nm_miss = _check_missing_decisive_docs(
            lead=lead,
            entries_pulled=entries_pulled,
            all_entries_summary=all_entries_summary,
            documents=prepared_docs,
            person_screen_row=ps_row,
            can_pull_more=can_pull_more,
        )
        checks.extend(c_miss)
        if nm_miss is not None:
            need_more_req = nm_miss

    # 8. Optional free-text model check ONLY if deterministic checks did not already overturn/request more
    model_used: str | None = None
    if overturn_payload is None and need_more_req is None and model_caller is not None:
        snippets = _collect_substantive_free_text(prepared_docs)
        if snippets:
            typed_summary = [f"[{f.doc_type}:{f.document_id}] {f.kind}: {f.source_span}" for f in bundle_analysis.facts]
            staff_names = sorted({p.person.name for p in bundle_analysis.people.values() if p.person.name})
            claim = model_caller(
                lead_id=str(lead.get("lead_id") or ""),
                clearing_reason_kind=primary_kind,
                clearing_summary=clearing_summary,
                free_text_snippets=snippets,
                typed_facts_summary=typed_summary,
                staff_names=staff_names,
            )
            if isinstance(claim, dict):
                model_used = str(claim.get("model_used") or "model")
                verified, v_msg, ov_ft = _verify_free_text_claim_against_facts(
                    claim=claim,
                    documents=prepared_docs,
                    bundle_analysis=bundle_analysis,
                    staff_index=staff_index,
                )
                checks.append(
                    AppealCheck(
                        check_name="free_text_contradiction",
                        category="free_text",
                        status="failed" if verified else "passed",
                        detail=v_msg,
                        document_id=str(claim.get("cited_document_id") or "") or None if verified else None,
                    )
                )
                if verified and ov_ft is not None:
                    overturn_payload = ov_ft

    if overturn_payload is not None:
        cand = overturn_payload["staff"]
        return AppealResult(
            side="prosecutor",
            original_decision=original_decision,
            clearing_reason_kind=primary_kind,
            outcome="overturned",
            checks=tuple(checks),
            reason=f"Clearance overturned ({overturn_payload['category']}): {overturn_payload['contradicting_fact']}",
            candidate_name=str(cand.get("Name") or "").strip() or None,
            candidate_employee_id=str(cand.get("Employee no") or "").strip() or None,
            candidate_person_id=str(cand.get("Person ID") or "").strip() or None,
            proving_document_ids=tuple(overturn_payload["proving_document_ids"]),
            contradicting_fact=str(overturn_payload["contradicting_fact"]),
            model_used=model_used,
        )

    if need_more_req is not None and can_pull_more:
        req_entry, req_doc_type = need_more_req
        return AppealResult(
            side="prosecutor",
            original_decision=original_decision,
            clearing_reason_kind=primary_kind,
            outcome="needs_one_more_document",
            checks=tuple(checks),
            reason=(
                f"Clearance deferred: linked entry {req_entry} needs inspection "
                f"for {req_doc_type} before clearing."
            ),
            requested_entry_number=req_entry,
            requested_document_type=req_doc_type,
            model_used=model_used,
        )

    passed_names = [c.check_name for c in checks if c.status == "passed"]
    return AppealResult(
        side="prosecutor",
        original_decision=original_decision,
        clearing_reason_kind=primary_kind,
        outcome="upheld",
        checks=tuple(checks),
        reason=(
            f"Clearance upheld ({primary_kind}); passed {len(passed_names)} check(s): "
            f"{', '.join(passed_names) or 'none'}."
        ),
        model_used=model_used,
    )


# ---------------------------------------------------------------------------
# Public Entry Point 2: Defence Pass (Challenges Gate-Allowed Accusations)
# ---------------------------------------------------------------------------


def run_defence_appeal(
    *,
    lead: dict[str, Any],
    candidate_row: dict[str, Any],
    entries_pulled: Sequence[str],
    documents: Sequence[dict[str, Any]],
    ledger_rows: Sequence[dict[str, Any]],
    staff_index: Any,
    all_lead_ledger_rows: Sequence[dict[str, Any]] | None = None,
) -> AppealResult:
    """Challenge a gate-allowed accusation for concrete exonerating facts. Never creates an accusation."""
    prepared_docs = _prepare_documents(documents)
    known_emps = _staff_known_employees(staff_index)
    bundle_analysis = analyze_bundle(
        prepared_docs,
        delegations=getattr(staff_index, "delegations", ()) or (),
        known_employees=known_emps,
    )
    all_rows = list(all_lead_ledger_rows) if all_lead_ledger_rows is not None else list(ledger_rows)
    entries_summary = _group_ledger_entries(ledger_rows)
    all_entries_summary = _group_ledger_entries(all_rows)
    for tx, meta in entries_summary.items():
        all_entries_summary.setdefault(tx, meta)

    cand_name = str(candidate_row.get("Name") or "").strip()
    cand_emp = str(candidate_row.get("Employee no") or "").strip() or None
    cand_pid = str(candidate_row.get("Person ID") or "").strip() or None
    cand_title = str(candidate_row.get("Title") or "").strip()
    held_doc_ids = {str(d.get("document_id") or "") for d in documents if d.get("document_id")}
    typos = {_norm(t) for t in (lead.get("typologies") or [])}

    incrim_patterns = {s.pattern for s in bundle_analysis.incriminating_signals()}
    has_hard_fraud = bool(
        incrim_patterns
        & {
            "payment_diverted_from_supplier_master",
            "unauthorized_bank_detail_change",
            "employee_bank_changed_to_third_party",
            "pay_after_leave_date",
            "receipt_claim_mismatch",
        }
    )

    checks: list[AppealCheck] = []
    downgrade_reason: str | None = None

    # 1. Defence check: Prior disclosure filed on or before earliest related posting
    all_disclosures = list(
        getattr(staff_index, "disclosures", ())
        or (getattr(staff_index, "records", None) or {}).get("disclosures")
        or ()
    )
    matched_discs = _match_disclosures_for_person_entity(
        staff_row=candidate_row,
        lead=lead,
        documents=prepared_docs,
        disclosures=all_disclosures,
    )
    all_dates = sorted(
        {m["posting_date"] for m in all_entries_summary.values() if m.get("posting_date") is not None}
    )
    earliest_dt = all_dates[0] if all_dates else None
    prior_discs = [
        d for d in matched_discs
        if (fd := _to_date(d.get("Filed on") or d.get("filed_on"))) is None
        or earliest_dt is None
        or fd <= earliest_dt
    ]
    # Also check if a related employee filed a timely prior disclosure for the SAME supplier AND goods were logged in stores
    # (prevents accusing a buyer/onboarder when the disclosed employee's vendor shipped verified goods in stores).
    entity_prior_disc: dict[str, Any] | None = None
    has_stores_log = any(
        f.kind == "received" and bool(f.metadata.get("stores_log_entry"))
        for f in bundle_analysis.facts
    )
    if not prior_discs and has_stores_log and not has_hard_fraud:
        ent_id_norm = _norm(lead.get("entity_id"))
        ent_name_norm = _norm(lead.get("entity_name"))
        doc_blob_low = "\n".join(str(d.get("extracted_text") or d.get("text") or "") for d in prepared_docs).lower()
        for drow in all_disclosures:
            if not isinstance(drow, dict):
                continue
            sid = _norm(drow.get("Supplier ID") or drow.get("supplier_id"))
            sname = _norm(drow.get("Supplier") or drow.get("supplier"))
            ent_hit = (
                (ent_id_norm and sid and sid not in _EMPTY_MARKERS and sid == ent_id_norm)
                or (ent_name_norm and sname and sname not in _EMPTY_MARKERS and (ent_name_norm in sname or sname in ent_name_norm))
                or (sname and sname not in _EMPTY_MARKERS and sname in doc_blob_low)
            )
            if not ent_hit:
                continue
            fd = _to_date(drow.get("Filed on") or drow.get("filed_on"))
            if fd is None or earliest_dt is None or fd <= earliest_dt:
                entity_prior_disc = drow
                break

    if (prior_discs or entity_prior_disc is not None) and not has_hard_fraud:
        chosen_disc = prior_discs[0] if prior_discs else entity_prior_disc
        fd_str = str((chosen_disc or {}).get("Filed on") or (chosen_disc or {}).get("filed_on") or "on file")
        filer = str((chosen_disc or {}).get("Employee") or cand_name)
        detail = (
            f"Defence found a prior conflict disclosure in disclosures/all.csv "
            f"(filed {fd_str} by {filer})"
            + (" with verified stores goods receipt" if has_stores_log else "")
            + " and no unrelated bank diversion or falsification."
        )
        checks.append(
            AppealCheck(
                check_name="defence_prior_disclosure",
                category="disclosure",
                status="failed",
                detail=detail,
                record_path="disclosures/all.csv",
            )
        )
        downgrade_reason = detail
    else:
        checks.append(
            AppealCheck(
                check_name="defence_prior_disclosure",
                category="disclosure",
                status="passed",
                detail="No prior disclosure covers this accusation.",
                record_path="disclosures/all.csv",
            )
        )

    # 2. Defence check: Valid delegation covering all cited entries (for authority/delegation/self-approval leads without hard fraud)
    if downgrade_reason is None:
        is_authority_lead = bool(typos & _DELEGATION_TYPOLOGIES)
        has_undisclosed_ownership = any(
            f.kind in {"company_ownership", "company_officer"}
            and f.subject_person is not None
            and _person_matches_staff(
                candidate_row,
                name=f.subject_person.name,
                person_id=f.subject_person.person_id,
                employee_id=f.subject_person.employee_id,
            )
            for f in bundle_analysis.facts
        )
        if is_authority_lead and not has_hard_fraud and not has_undisclosed_ownership and entries_pulled:
            doc_types_held = {infer_doc_type(str(d.get("filename") or "")) for d in prepared_docs}
            has_wire_doc = "wire_instruction" in doc_types_held
            jtypes = [
                str(f.metadata.get("journal_type") or "")
                for f in bundle_analysis.facts
                if f.doc_type == "journal_voucher" and f.metadata.get("journal_type")
            ]
            jt = jtypes[0] if jtypes else ("payment" if has_wire_doc else "")
            all_covered = True
            cov_notes: list[str] = []
            for tx in entries_pulled:
                meta = entries_summary.get(tx) or {}
                ok, msg, _ = _evaluate_delegation_for_entry(
                    staff_row=candidate_row,
                    entry_date=meta.get("posting_date"),
                    amount=meta.get("amount"),
                    source=str(meta.get("source") or "General"),
                    memo=str(meta.get("memo") or ""),
                    journal_type=jt,
                    has_wire_doc=has_wire_doc,
                    staff_index=staff_index,
                )
                if not ok:
                    all_covered = False
                    break
                cov_notes.append(f"{tx}: {msg}")
            if all_covered and cov_notes:
                detail = f"Defence found valid delegation covering all cited entries for {cand_name} ({'; '.join(cov_notes[:2])})."
                checks.append(
                    AppealCheck(
                        check_name="defence_valid_delegation",
                        category="delegation",
                        status="failed",
                        detail=detail,
                        record_path="delegations/all.csv",
                    )
                )
                downgrade_reason = detail
            else:
                checks.append(
                    AppealCheck(
                        check_name="defence_valid_delegation",
                        category="delegation",
                        status="passed",
                        detail="No valid delegation covers the cited entries' dates, scope, and amounts.",
                        record_path="delegations/all.csv",
                    )
                )
        else:
            checks.append(
                AppealCheck(
                    check_name="defence_valid_delegation",
                    category="delegation",
                    status="passed",
                    detail="Accusation is not excused by a standing delegation.",
                    record_path="delegations/all.csv",
                )
            )

    # 3. Defence check: Compliant policy travel allowance
    if downgrade_reason is None:
        compliant_allowance = [
            s for s in bundle_analysis.exculpatory_signals()
            if s.pattern == "pol_exp_travel_allowance_compliant"
        ]
        has_text_contradiction = any(
            _POLICY_CONTRADICTION_RE.search(str(d.get("extracted_text") or d.get("text") or ""))
            for d in prepared_docs
        )
        if compliant_allowance and not has_hard_fraud and not has_text_contradiction:
            detail = f"Defence confirmed compliant policy travel allowance: {compliant_allowance[0].summary}"
            checks.append(
                AppealCheck(
                    check_name="defence_policy_allowance",
                    category="policy_allowance",
                    status="failed",
                    detail=detail,
                )
            )
            downgrade_reason = detail
        else:
            checks.append(
                AppealCheck(
                    check_name="defence_policy_allowance",
                    category="policy_allowance",
                    status="passed",
                    detail="No compliant policy allowance excuses this accusation.",
                )
            )

    # 4. Defence check: Bona fide reversal / voided clerical duplicate (never excuses bank diversion or unshipped revenue cutoff)
    if downgrade_reason is None:
        is_rev_cutoff = bool(typos & {"revenue_cutoff_manipulation", "premature_revenue_cutoff", "early_revenue"})
        has_billing_override = any(
            f.kind == "control_override" and f.metadata.get("override_type") in {"billing_release", "release_hold"}
            for f in bundle_analysis.facts
        )
        reversal_doc: str | None = None
        if not has_hard_fraud and not (is_rev_cutoff and has_billing_override):
            for d in prepared_docs:
                txt = str(d.get("extracted_text") or d.get("text") or "")
                if _REVERSAL_VOID_RE.search(txt):
                    reversal_doc = str(d.get("document_id") or d.get("filename") or "")
                    break
        if reversal_doc is not None:
            detail = f"Defence found documented clerical reversal/void in {reversal_doc} with no bank diversion or fabrication."
            checks.append(
                AppealCheck(
                    check_name="defence_reversal_or_void",
                    category="reversal",
                    status="failed",
                    detail=detail,
                    document_id=reversal_doc if reversal_doc in held_doc_ids else None,
                )
            )
            downgrade_reason = detail
        else:
            checks.append(
                AppealCheck(
                    check_name="defence_reversal_or_void",
                    category="reversal",
                    status="passed",
                    detail="No bona fide clerical reversal or void excuses this accusation.",
                )
            )

    # 5. Defence check: Accused person is a routine clerk who ONLY followed a documented written instruction
    if downgrade_reason is None:
        prof = bundle_analysis.person_profile(name=cand_name, person_id=cand_pid, employee_id=cand_emp)
        is_instructed_clerk = bool(
            prof
            and "posting_clerk_following_instruction" in prof.passive_roles
            and not (set(prof.actor_roles) & {"changer", "instructor", "beneficiary_account_holder", "approver"})
        )
        if is_instructed_clerk and _is_routine_clerk_title(cand_title):
            detail = (
                f"Defence confirmed {cand_name} ({cand_title}) only followed a documented written instruction "
                "as a posting clerk without self-approving, altering bank details, or receiving funds."
            )
            checks.append(
                AppealCheck(
                    check_name="defence_instructed_clerk",
                    category="clerk_followed_instructions",
                    status="failed",
                    detail=detail,
                )
            )
            downgrade_reason = detail
        else:
            checks.append(
                AppealCheck(
                    check_name="defence_instructed_clerk",
                    category="clerk_followed_instructions",
                    status="passed",
                    detail=f"Documents do not reduce {cand_name}'s role to a clerk merely following written instructions.",
                )
            )

    # 6. Defence check: Signed in-term contract clause explicitly authorizes advance billing / hold release
    if downgrade_reason is None:
        adv_signals = [
            s for s in bundle_analysis.exculpatory_signals()
            if s.pattern == "advance_billing_per_contract"
        ]
        if adv_signals and not has_hard_fraud and bool(typos & _REVENUE_CONTRACT_TYPOLOGIES):
            detail = f"Defence confirmed contract authorization: {adv_signals[0].summary}"
            checks.append(
                AppealCheck(
                    check_name="defence_valid_contract",
                    category="contract_clause",
                    status="failed",
                    detail=detail,
                )
            )
            downgrade_reason = detail
        else:
            checks.append(
                AppealCheck(
                    check_name="defence_valid_contract",
                    category="contract_clause",
                    status="passed",
                    detail="No signed contract clause excuses this accusation.",
                )
            )

    # 7. Defence check: Historical supplier onboarding ONLY (years before the period, zero in-period action)
    if downgrade_reason is None and not has_hard_fraud:
        ev = extract_actor_evidence(
            cand_name,
            prepared_docs,
            candidate_person_id=cand_pid,
            candidate_employee_id=cand_emp,
        )
        prof = bundle_analysis.person_profile(name=cand_name, person_id=cand_pid, employee_id=cand_emp)
        combined_roles = set(ev.roles) | (set(prof.actor_roles) if prof else set())
        if combined_roles == {"supplier_onboarder"}:
            onboard_dates = [
                f.event_date
                for f in bundle_analysis.facts
                if f.kind == "onboarded_supplier"
                and f.event_date is not None
                and f.subject_person is not None
                and _person_matches_staff(
                    candidate_row,
                    name=f.subject_person.name,
                    person_id=f.subject_person.person_id,
                    employee_id=f.subject_person.employee_id,
                )
            ]
            # Also check vendor_change_history / vendor_master "Onboarded on" if entry_change_history had no date
            if not onboard_dates:
                for f in bundle_analysis.facts:
                    if f.kind == "account_held_by" and f.metadata.get("source") == "vendor_master" and f.event_date:
                        onboard_dates.append(f.event_date)
            pulled_dates = sorted(
                {m["posting_date"] for m in entries_summary.values() if m.get("posting_date") is not None}
            )
            ref_entry_dt = pulled_dates[0] if pulled_dates else earliest_dt
            if onboard_dates and ref_entry_dt is not None:
                latest_onboard = max(onboard_dates)
                if latest_onboard.year < ref_entry_dt.year and (ref_entry_dt - latest_onboard).days >= 180:
                    detail = (
                        f"Defence downgraded: {cand_name}'s only documented role is historical supplier onboarding "
                        f"on {latest_onboard.isoformat()}, prior to the audited period ({ref_entry_dt.isoformat()}), "
                        "with zero in-period transactional actions on the cited entries."
                    )
                    checks.append(
                        AppealCheck(
                            check_name="defence_historical_onboarding_only",
                            category="in_period_action",
                            status="failed",
                            detail=detail,
                        )
                    )
                    downgrade_reason = detail
        if downgrade_reason is None:
            checks.append(
                AppealCheck(
                    check_name="defence_historical_onboarding_only",
                    category="in_period_action",
                    status="passed",
                    detail=f"{cand_name}'s documented action is not limited to pre-period historical onboarding.",
                )
            )

    # 8. Defence check: Routine correspondence author ONLY (no wrongdoing directive, goods shipped on time / $0 bonus)
    if downgrade_reason is None and not has_hard_fraud:
        ev = extract_actor_evidence(
            cand_name,
            prepared_docs,
            candidate_person_id=cand_pid,
            candidate_employee_id=cand_emp,
        )
        prof = bundle_analysis.person_profile(name=cand_name, person_id=cand_pid, employee_id=cand_emp)
        active_ev_roles = set(ev.roles)
        active_dp_roles = set(prof.actor_roles) if prof else set()
        # Only triggers when correspondence_author is the sole active role in gate AND docparse saw NO directive/override/change/approver
        if active_ev_roles == {"correspondence_author"} and not (
            active_dp_roles
            & {
                "instructor",
                "changer",
                "override_actor",
                "approver",
                "requester",
                "receiver",
                "claimant",
                "beneficiary_account_holder",
            }
        ):
            # Check shipment timing (dispatch_record shipped on or before invoice/posting date)
            shipments = [f for f in bundle_analysis.facts if f.kind == "shipment_recorded" and f.event_date is not None]
            invoices = [f for f in bundle_analysis.facts if f.kind == "invoice_recorded" and f.event_date is not None]
            pulled_dates = sorted(
                {m["posting_date"] for m in entries_summary.values() if m.get("posting_date") is not None}
            )
            inv_dt = (invoices[0].event_date if invoices else None) or (pulled_dates[0] if pulled_dates else None)
            shipped_on_time = bool(
                shipments and inv_dt is not None and all(sh.event_date <= inv_dt for sh in shipments)
            )

            # Check incentive statement motive (missed target and $0 payout)
            missed_target_zero_bonus = False
            for inc in _parse_incentive_statements(prepared_docs):
                if inc["employee_name"] and not _person_matches_staff(
                    candidate_row,
                    name=inc["employee_name"],
                    person_id=inc["person_id"],
                    employee_id=inc["employee_id"],
                ):
                    continue
                for r in inc["rows"]:
                    if (
                        r["payout"] is not None
                        and r["payout"] <= Decimal("0")
                        and (r["target"] is None or r["booked"] is None or r["booked"] < r["target"])
                    ):
                        missed_target_zero_bonus = True

            if shipped_on_time or missed_target_zero_bonus:
                parts: list[str] = []
                if shipped_on_time:
                    parts.append(
                        f"goods shipped on time ({shipments[0].event_date.isoformat()} <= {inv_dt.isoformat()})"
                    )
                if missed_target_zero_bonus:
                    parts.append("incentive statement shows target missed with $0.00 bonus payout")
                detail = (
                    f"Defence downgraded: {cand_name} appears only as author of routine correspondence "
                    f"with no control-override directive, and {'; '.join(parts)}."
                )
                checks.append(
                    AppealCheck(
                        check_name="defence_routine_correspondence_and_motive",
                        category="correspondence_and_motive",
                        status="failed",
                        detail=detail,
                    )
                )
                downgrade_reason = detail
        if downgrade_reason is None:
            checks.append(
                AppealCheck(
                    check_name="defence_routine_correspondence_and_motive",
                    category="correspondence_and_motive",
                    status="passed",
                    detail="Accusation does not rely solely on routine correspondence contradicted by shipping/incentive facts.",
                )
            )

    if downgrade_reason is not None:
        return AppealResult(
            side="defence",
            original_decision="accuse",
            clearing_reason_kind="accusation",
            outcome="downgraded",
            checks=tuple(checks),
            reason=downgrade_reason,
            candidate_name=cand_name,
            candidate_employee_id=cand_emp,
            candidate_person_id=cand_pid,
        )

    return AppealResult(
        side="defence",
        original_decision="accuse",
        clearing_reason_kind="accusation",
        outcome="upheld",
        checks=tuple(checks),
        reason=f"Accusation of {cand_name} upheld by Defence after {len(checks)} check(s); no exonerating fact found.",
        candidate_name=cand_name,
        candidate_employee_id=cand_emp,
        candidate_person_id=cand_pid,
    )


# ---------------------------------------------------------------------------
# Public Entry Point 3: Single Call-Site Coordinator (Loop + Final Driver)
# ---------------------------------------------------------------------------


def apply_appeal_court(
    *,
    lead: dict[str, Any],
    original_decision: Literal["accuse", "clear", "need_more", "gate_blocked"],
    clearing_summary: str,
    clearing_reasoning: str = "",
    is_only_routine_clerk: bool = False,
    is_disclosed_interest: bool = False,
    gate_result: AccusationGateResult | None,
    candidate_row: dict[str, Any] | None,
    cited_document_ids: Sequence[str],
    entries_pulled: Sequence[str],
    documents: Sequence[dict[str, Any]],
    ledger_rows: Sequence[dict[str, Any]],
    staff_index: Any,
    fetch_ledger_rows_fn: Callable[[Sequence[str]], list[dict[str, Any]]] | None = None,
    pull_one_entry_fn: Callable[[str], tuple[list[dict[str, Any]] | None, int]] | None = None,
    find_person_payroll_entry_fn: Callable[[dict[str, Any]], str | None] | None = None,
    person_screen_index: dict[str, dict[str, Any]] | None = None,
    model_caller: Callable[..., dict[str, Any] | None] | None = None,
    gate_fn: Callable[..., AccusationGateResult] = evaluate_accusation_gate,
    can_pull_more: bool = False,
    enabled: bool = True,
) -> AppealCourtDisposition:
    """Run Prosecutor (on clearances) or Defence (on accusations) behind one config flag.

    Enforces two hard invariants:
      1. Prosecutor overturns ALWAYS go back through `evaluate_accusation_gate` AND
         `run_defence_appeal` before becoming an accusation.
      2. Defence NEVER creates a new accusation; it can only uphold or downgrade.
    """
    cur_entries = list(entries_pulled)
    cur_docs = _prepare_documents(documents)
    cur_ledger = list(ledger_rows)
    cur_cited = list(cited_document_ids)
    cur_cand = candidate_row
    cur_gate = gate_result

    if not enabled:
        return AppealCourtDisposition(
            original_decision=original_decision,
            final_decision=original_decision,
            appeal_side="none",
            appeal_outcome="skipped",
            clearing_reason_kind="disabled",
            candidate_row=cur_cand,
            candidate_name=str(cur_cand.get("Name") or "").strip() if cur_cand else None,
            candidate_employee_id=str(cur_cand.get("Employee no") or "").strip() if cur_cand else None,
            candidate_person_id=str(cur_cand.get("Person ID") or "").strip() if cur_cand else None,
            cited_document_ids=tuple(cur_cited),
            entries_pulled=tuple(cur_entries),
            documents=tuple(cur_docs),
            gate_result=cur_gate,
            checks=(),
            written_reason=clearing_summary,
            units_spent=0,
        )

    # Fetch ledger rows for ALL entries of this lead (zero PBC cost, ClickHouse case-database lookup)
    all_lead_tx = list(
        dict.fromkeys(
            [
                *cur_entries,
                *(str(x).strip() for x in (lead.get("diagnostic_transaction_ids") or []) if str(x).strip()),
                *(str(x).strip() for x in (lead.get("all_transaction_ids") or []) if str(x).strip()),
            ]
        )
    )
    all_lead_rows = list(cur_ledger)
    if fetch_ledger_rows_fn is not None and all_lead_tx:
        try:
            fetched = fetch_ledger_rows_fn(all_lead_tx[:200])
            if fetched:
                all_lead_rows = fetched
        except Exception:
            all_lead_rows = list(cur_ledger)

    # Branch A: Gate-allowed accusation -> run DEFENCE pass
    if original_decision == "accuse" and cur_cand is not None:
        defence_res = run_defence_appeal(
            lead=lead,
            candidate_row=cur_cand,
            entries_pulled=cur_entries,
            documents=cur_docs,
            ledger_rows=cur_ledger,
            staff_index=staff_index,
            all_lead_ledger_rows=all_lead_rows,
        )
        if defence_res.outcome == "downgraded":
            return AppealCourtDisposition(
                original_decision=original_decision,
                final_decision="clear",
                appeal_side="defence",
                appeal_outcome="downgraded",
                clearing_reason_kind="accusation",
                candidate_row=None,
                candidate_name=None,
                candidate_employee_id=None,
                candidate_person_id=None,
                cited_document_ids=tuple(cur_cited),
                entries_pulled=tuple(cur_entries),
                documents=tuple(cur_docs),
                gate_result=cur_gate,
                checks=defence_res.checks,
                written_reason=f"Downgraded by Defence appeal: {defence_res.reason}",
                units_spent=0,
                defence_result=defence_res,
            )
        return AppealCourtDisposition(
            original_decision=original_decision,
            final_decision="accuse",
            appeal_side="defence",
            appeal_outcome="upheld",
            clearing_reason_kind="accusation",
            candidate_row=cur_cand,
            candidate_name=str(cur_cand.get("Name") or "").strip() or None,
            candidate_employee_id=str(cur_cand.get("Employee no") or "").strip() or None,
            candidate_person_id=str(cur_cand.get("Person ID") or "").strip() or None,
            cited_document_ids=tuple(cur_cited),
            entries_pulled=tuple(cur_entries),
            documents=tuple(cur_docs),
            gate_result=cur_gate,
            checks=defence_res.checks,
            written_reason=f"{clearing_summary} | {defence_res.reason}".strip(" |"),
            units_spent=0,
            defence_result=defence_res,
        )

    # Branch B: Proposed clearance / gate_blocked / need_more -> run PROSECUTOR pass
    blocked_rules = cur_gate.blocked_rules if cur_gate is not None else ()
    units_spent_appeal = 0

    pros_res = run_prosecutor_appeal(
        lead=lead,
        original_decision=original_decision,
        clearing_summary=clearing_summary,
        clearing_reasoning=clearing_reasoning,
        entries_pulled=cur_entries,
        documents=cur_docs,
        ledger_rows=cur_ledger,
        staff_index=staff_index,
        all_lead_ledger_rows=all_lead_rows,
        is_only_routine_clerk=is_only_routine_clerk,
        is_disclosed_interest=is_disclosed_interest,
        gate_blocked_rules=blocked_rules,
        person_screen_index=person_screen_index,
        can_pull_more=can_pull_more and pull_one_entry_fn is not None and APPEAL_MAX_EXTRA_UNITS_PER_LEAD > 0,
        find_person_payroll_entry_fn=find_person_payroll_entry_fn,
        model_caller=model_caller,
    )

    # Handle single bounded extra document pull when Prosecutor requests one specific entry
    if (
        pros_res.outcome == "needs_one_more_document"
        and pros_res.requested_entry_number
        and pros_res.requested_entry_number not in cur_entries
        and can_pull_more
        and pull_one_entry_fn is not None
        and units_spent_appeal < APPEAL_MAX_EXTRA_UNITS_PER_LEAD
    ):
        req_entry = pros_res.requested_entry_number
        new_docs, spent = pull_one_entry_fn(req_entry)
        units_spent_appeal += int(spent or 0)
        if new_docs is not None:
            cur_entries.append(req_entry)
            existing_ids = {str(d.get("document_id") or "") for d in cur_docs}
            for nd in _prepare_documents(new_docs):
                did = str(nd.get("document_id") or "")
                if not did or did not in existing_ids:
                    cur_docs.append(nd)
                    if did:
                        existing_ids.add(did)
            if fetch_ledger_rows_fn is not None:
                try:
                    cur_ledger = fetch_ledger_rows_fn(cur_entries)
                except Exception:
                    pass
            # Re-run Prosecutor with the new document (no further pulls)
            pros_res = run_prosecutor_appeal(
                lead=lead,
                original_decision=original_decision,
                clearing_summary=clearing_summary,
                clearing_reasoning=clearing_reasoning,
                entries_pulled=cur_entries,
                documents=cur_docs,
                ledger_rows=cur_ledger,
                staff_index=staff_index,
                all_lead_ledger_rows=all_lead_rows,
                is_only_routine_clerk=is_only_routine_clerk,
                is_disclosed_interest=is_disclosed_interest,
                gate_blocked_rules=blocked_rules,
                person_screen_index=person_screen_index,
                can_pull_more=False,
                model_caller=model_caller,
            )
        pros_res = AppealResult(
            **{**pros_res.__dict__, "units_spent": units_spent_appeal}
        )

    if pros_res.outcome == "overturned" and pros_res.candidate_name:
        new_staff = staff_index.resolve_person(
            name=pros_res.candidate_name,
            employee_id=pros_res.candidate_employee_id or pros_res.candidate_person_id,
        )
        if new_staff is not None:
            new_name = str(new_staff.get("Name") or "").strip()
            new_emp = str(new_staff.get("Employee no") or "").strip() or None
            new_pid = str(new_staff.get("Person ID") or "").strip() or None
            new_title = str(new_staff.get("Title") or "").strip() or None
            # Send overturned candidate BACK THROUGH evaluate_accusation_gate (gate still decides!)
            re_gate = gate_fn(
                lead=lead,
                candidate_name=new_name,
                documents=cur_docs,
                disclosures=getattr(staff_index, "disclosures", ()) or (),
                ledger_rows=cur_ledger,
                candidate_person_id=new_pid,
                candidate_employee_id=new_emp,
                candidate_title=new_title,
                model_flagged_routine_clerk=False,
            )
            if re_gate.allowed:
                # Also test overturned accusation through DEFENCE pass
                def_res = run_defence_appeal(
                    lead=lead,
                    candidate_row=new_staff,
                    entries_pulled=cur_entries,
                    documents=cur_docs,
                    ledger_rows=cur_ledger,
                    staff_index=staff_index,
                    all_lead_ledger_rows=all_lead_rows,
                )
                combined_checks = tuple([*pros_res.checks, *def_res.checks])
                if def_res.outcome == "upheld":
                    proving_ids = list(pros_res.proving_document_ids) or cur_cited
                    return AppealCourtDisposition(
                        original_decision=original_decision,
                        final_decision="accuse",
                        appeal_side="prosecutor",
                        appeal_outcome="overturned",
                        clearing_reason_kind=pros_res.clearing_reason_kind,
                        candidate_row=new_staff,
                        candidate_name=new_name,
                        candidate_employee_id=new_emp,
                        candidate_person_id=new_pid,
                        cited_document_ids=tuple(proving_ids[:20]),
                        entries_pulled=tuple(cur_entries),
                        documents=tuple(cur_docs),
                        gate_result=re_gate,
                        checks=combined_checks,
                        written_reason=f"{pros_res.reason} | Gate passed; {def_res.reason}",
                        units_spent=units_spent_appeal,
                        prosecutor_result=pros_res,
                        defence_result=def_res,
                    )
                # Defence downgraded the overturned candidate -> stay cleared
                return AppealCourtDisposition(
                    original_decision=original_decision,
                    final_decision="clear",
                    appeal_side="defence",
                    appeal_outcome="downgraded",
                    clearing_reason_kind=pros_res.clearing_reason_kind,
                    candidate_row=None,
                    candidate_name=None,
                    candidate_employee_id=None,
                    candidate_person_id=None,
                    cited_document_ids=tuple(cur_cited),
                    entries_pulled=tuple(cur_entries),
                    documents=tuple(cur_docs),
                    gate_result=re_gate,
                    checks=combined_checks,
                    written_reason=f"Prosecutor challenged clearance, but Defence downgraded: {def_res.reason}",
                    units_spent=units_spent_appeal,
                    prosecutor_result=pros_res,
                    defence_result=def_res,
                )

            # Gate blocked the overturned candidate -> stay cleared
            gate_msg = " ".join(re_gate.reasons)
            return AppealCourtDisposition(
                original_decision=original_decision,
                final_decision="clear",
                appeal_side="prosecutor",
                appeal_outcome="upheld",
                clearing_reason_kind=pros_res.clearing_reason_kind,
                candidate_row=None,
                candidate_name=None,
                candidate_employee_id=None,
                candidate_person_id=None,
                cited_document_ids=tuple(cur_cited),
                entries_pulled=tuple(cur_entries),
                documents=tuple(cur_docs),
                gate_result=re_gate,
                checks=pros_res.checks,
                written_reason=(
                    f"Prosecutor challenged clearance for {new_name}, but accusation gate blocked "
                    f"({', '.join(re_gate.blocked_rules)}): {gate_msg}"
                ),
                units_spent=units_spent_appeal,
                prosecutor_result=pros_res,
            )

    # Clearance upheld (or needs_one_more_document with no budget left)
    final_dec: Literal["accuse", "clear", "need_more", "gate_blocked"] = (
        "need_more" if pros_res.outcome == "needs_one_more_document" else (
            "gate_blocked" if original_decision == "gate_blocked" else "clear"
        )
    )
    written = f"{clearing_summary} | {pros_res.reason}".strip(" |")
    return AppealCourtDisposition(
        original_decision=original_decision,
        final_decision=final_dec,
        appeal_side="prosecutor",
        appeal_outcome=pros_res.outcome,
        clearing_reason_kind=pros_res.clearing_reason_kind,
        candidate_row=None,
        candidate_name=None,
        candidate_employee_id=None,
        candidate_person_id=None,
        cited_document_ids=tuple(cur_cited),
        entries_pulled=tuple(cur_entries),
        documents=tuple(cur_docs),
        gate_result=cur_gate,
        checks=pros_res.checks,
        written_reason=written,
        units_spent=units_spent_appeal,
        prosecutor_result=pros_res,
    )
