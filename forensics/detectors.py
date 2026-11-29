"""Zero-PBC forensic typology detectors for Cortea ledger and corporate records.

Overview:
    Turns a company general ledger (`ledger.csv.gz`) plus free corporate records (`records/`)
    into deterministically ordered, risk-ranked suspect leads and cleared innocent look-alikes
    at zero Cortea PBC cost.

Use Cases:
    - Generating entity- and rep-grouped leads (by normalized vendor/payee for AP, wires, and
      capex; by sales rep for revenue cut-off and credit notes; by affected employee for
      post-termination/gap payroll) while keeping routine posting clerks as context rather
      than naming them as primary suspects.
    - Deriving fiscal year and year-end cut-off boundaries directly from ledger posting dates
      so the engine works across different companies and fiscal years.
    - Producing byte-identical lead lists across repeated runs and scaling cleanly to ~1M rows.
"""

from __future__ import annotations

import datetime as dt
import math
import logging
import re
import statistics
from pathlib import Path
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from statistics import median
from typing import Any

from forensics.config import (
    AP_BANK_CHANGE_RIGHTS,
    DUP_INVOICE_MAX_GAP_DAYS,
    DUP_INVOICE_MIN_EXPOSURE,
    EXPENSE_PEER_MIN_EXCESS_AMT,
    EXPENSE_PEER_MIN_GROUP_SIZE,
    EXPENSE_PEER_RATIO_THRESHOLD,
    FAST_PAY_CHRONIC_MIN_AMT,
    FAST_PAY_CHRONIC_MIN_COUNT,
    FAST_PAY_MIN_BASE_RISK,
    FAST_PAY_OVERRIDE_MIN_AMT,
    FAST_PAY_OVERRIDE_MIN_COUNT,
    MAX_CANDIDATE_ACTORS_IN_GRAPH,
    MAX_CLEARED_IN_GRAPH,
    MAX_LEADS_PER_DETECTOR,
    MAX_PAYMENT_TIMING_LEADS,
    PAYROLL_CANDIDATE_RIGHTS,
    PAYROLL_EXIT_MEMO_KEYWORDS,
    PAYROLL_MIN_GAP_MONTHS,
    PRICE_DRIFT_MIN_BASE_RISK,
    PRICE_DRIFT_MIN_PEARSON_R,
    PRICE_DRIFT_MIN_RATIO,
    PRICE_DRIFT_MIN_TOTAL,
    ROUTINE_AP_VOLUME_THRESHOLD,
    ROUTINE_AR_VOLUME_THRESHOLD,
    ROUTINE_CLERK_TITLE_SUBSTRINGS,
    ROUTINE_GL_VOLUME_THRESHOLD,
    SENSITIVE_RIGHTS,
    SPLIT_PURCHASE_MIN_BASE_RISK,
    UNLISTED_WIRE_MIN_COUNT,
    UNLISTED_WIRE_MIN_TOTAL,
    get_typology_weight,
)
from forensics.records_parser import extract_documented_entries, load_records
from forensics.round_trips import find_round_trip_candidates
from forensics.case_ids import find_references, learn_identifier_pattern, ledger_id_profile, trailing_employee_id
from forensics.case_memos import MemoDirectory, shared_posting_reference
from forensics.case_policy import resolve_case_policies
from forensics.pull_evidence import evidence_target
from forensics.ledger_roles import read_ledger_role_conflicts, read_ledger_roles
from forensics.scan_metrics import DetectorRows, ap_input_rows
from forensics.sql_engine import get_ledger_connection, read_ledger_profile

_AFFIX_PREFIX_RE = re.compile(r"^(?:A|R|CR|DUP|REV|COPY)-", flags=re.IGNORECASE)
_AFFIX_SUFFIX_RE = re.compile(r"(?:-[A0-9]|/[0-9]+|R)$", flags=re.IGNORECASE)
_YEAR_PREFIX_RE = re.compile(r"^(?:20\d{2}|19\d{2})[-/]")
_WIRE_PAYEE_RE = re.compile(
    r"^Wire payment\s*-\s*(.+?)(?:\s+(?:settlement of account|settlement instalment|per agreement|"
    r"monthly retainer|membership dues|service fee|relocation allowance|payroll withholdings|"
    r"sales tax|rent|premium|settlement|retainer|instalment|deposit|advance|refund|"
    r"reimbursement|distribution|dividend)\b|$)",
    flags=re.IGNORECASE,
)


@lru_cache(maxsize=65536)
def _norm_name(value: str | None) -> str:
    """Normalize an entity or person name to lowercase single-spaced form (cached)."""
    if not value:
        return ""
    s = value.strip().lower()
    if "  " not in s and "\t" not in s and "\n" not in s:
        return s
    return " ".join(s.split())


def _surname(name: str | None) -> str:
    """Return the normalized final whitespace-separated token of a person's name."""
    if not name:
        return ""
    parts = name.split()
    return parts[-1].lower() if parts else ""


@lru_cache(maxsize=65536)
def _strip_invoice_affixes(doc_no: str) -> str:
    """Strip common duplicate-invoice prefixes/suffixes (cached)."""
    s = doc_no.strip().upper()
    s = _AFFIX_PREFIX_RE.sub("", s)
    s = _AFFIX_SUFFIX_RE.sub("", s)
    return s


@lru_cache(maxsize=65536)
def _invoice_core(doc_no: str) -> tuple[str, str, str]:
    """Return (upper, affix_stripped, year_stripped_core) for fast invoice similarity checks."""
    u = doc_no.strip().upper()
    s = _strip_invoice_affixes(u)
    c = _YEAR_PREFIX_RE.sub("", s)
    return u, s, c


def _edit_distance_le_2(a: str, b: str) -> bool:
    """Return True if Levenshtein edit distance between strings a and b is <= 2."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 2:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr.append(val)
            if val < row_min:
                row_min = val
        if row_min > 2:
            return False
        prev = curr
    return prev[-1] <= 2


def _invoice_refs_similar(doc1: str, doc2: str) -> bool:
    """Return True if two invoice document numbers are identical, affix-variants, or within edit distance 2."""
    u1, s1, c1 = _invoice_core(doc1)
    u2, s2, c2 = _invoice_core(doc2)
    if not u1 or not u2:
        return False
    if u1 == u2:
        return True
    if len(s1) >= 4 and s1 == s2:
        return True
    if len(c1) >= 5 and len(c2) >= 5:
        if c1 == c2:
            return True
        if len(c1) == len(c2) and sorted(c1) == sorted(c2) and sum(x != y for x, y in zip(c1, c2)) <= 3:
            return True
        if _edit_distance_le_2(c1, c2):
            return True
    return False


def _any_similar_invoice_refs(doc_nos: list[str]) -> bool:
    """Check if any pair in doc_nos is similar, avoiding O(N^2) work on distinct-stem buckets."""
    seen_u: set[str] = set()
    seen_s: set[str] = set()
    seen_c: set[str] = set()
    cores_by_len: dict[int, list[str]] = defaultdict(list)

    for doc in doc_nos:
        u, s, c = _invoice_core(doc)
        if not u:
            continue
        if u in seen_u:
            return True
        seen_u.add(u)
        if len(s) >= 4:
            if s in seen_s:
                return True
            seen_s.add(s)
        if len(c) >= 5:
            if c in seen_c:
                return True
            seen_c.add(c)
            clen = len(c)
            for l_cand in (clen - 2, clen - 1, clen, clen + 1, clen + 2):
                for other in cores_by_len.get(l_cand, ()):
                    if l_cand == clen and sorted(c) == sorted(other) and sum(x != y for x, y in zip(c, other)) <= 3:
                        return True
                    if _edit_distance_le_2(c, other):
                        return True
            cores_by_len[clen].append(c)
    return False


def _to_date(val: Any) -> dt.date | None:
    """Parse a date/datetime object or YYYY-MM-DD / MM/DD/YYYY string into a dt.date."""
    if val is None:
        return None
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    text = str(val).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def _sorted_counts(counter: Counter[str]) -> list[tuple[str, int]]:
    """Return Counter items sorted deterministically by (-count, key)."""
    return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))


def _dedup_people(people: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate person dicts by (person_id, role) while preserving order."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for p in people:
        key = (str(p.get("person_id") or p.get("name") or ""), str(p.get("role") or ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(p))
    return out


def _is_exit_payroll_memo(memo: str) -> bool:
    """Return True if a payroll memo marks final pay, severance, or termination pay."""
    memo_l = memo.lower()
    return any(kw in memo_l for kw in PAYROLL_EXIT_MEMO_KEYWORDS)


def _is_policy_daily_allowance(amt: float, second_limit: float) -> bool:
    """Return True for whole-dollar expense claims below the second-approval limit (POL-EXP daily allowance)."""
    return 0.0 < amt < second_limit and abs(amt - round(amt)) < 1e-6


def _derive_fiscal_boundaries(
    min_date: dt.date,
    max_date: dt.date,
    modal_year: int | None,
    opening_dates: list[dt.date],
) -> tuple[int, dt.date, dt.date, dt.date]:
    """Derive (fiscal_year, fiscal_year_end, post_year_end_start, cutoff_window_start) from ledger dates."""
    fy = modal_year if modal_year is not None else min_date.year

    # Check if an opening balance entry indicates a non-January fiscal year start (e.g., April 1)
    fiscal_start_month = 1
    for od in sorted(opening_dates):
        if od.day == 1 and od.year in (fy, fy - 1):
            fiscal_start_month = od.month
            break

    if fiscal_start_month == 1:
        fy_end = dt.date(fy, 12, 31)
    else:
        next_start = dt.date(fy + 1, fiscal_start_month, 1)
        fy_end = next_start - dt.timedelta(days=1)

    post_start = fy_end + dt.timedelta(days=1)
    cutoff_start = dt.date(fy_end.year, fy_end.month, 1)
    return fy, fy_end, post_start, cutoff_start


@dataclass
class _CandidateLead:
    title: str
    status: str = "suspect"
    primary_person: dict[str, Any] | None = None
    related_people: list[dict[str, Any]] = field(default_factory=list)
    candidate_actors: list[dict[str, Any]] = field(default_factory=list)
    entity_name: str | None = None
    entity_id: str | None = None
    entity_type: str = "supplier"
    typologies: list[str] = field(default_factory=list)
    base_risk: float = 50.0
    evoi_bonus: float = 0.0
    all_transaction_ids: list[str] = field(default_factory=list)
    diagnostic_transaction_ids: list[str] = field(default_factory=list)
    signals: list[dict[str, str]] = field(default_factory=list)
    ap_clerk_trap_warning: str | None = None
    cleared_reason: str | None = None
    exposure_override: float | None = None
    merge_key: str | None = None
    evidence_by_entry: dict[str, dict[str, str]] = field(default_factory=dict)
    allow_clerk_primary: bool = False


@dataclass
class _AuditContext:
    dataset: str
    records: dict[str, Any]
    entry_amounts: dict[str, float]
    ledger_rows: int
    unique_entries: int
    min_date: dt.date
    max_date: dt.date
    fiscal_year: int
    fiscal_year_end: dt.date
    post_year_end_start: dt.date
    cutoff_window_start: dt.date
    opening_entry_numbers: set[str]
    staff_by_pid: dict[str, dict[str, str]]
    staff_by_empno: dict[str, dict[str, str]]
    staff_by_name: dict[str, dict[str, str]]
    suppliers_by_name: dict[str, dict[str, str]]
    customers_by_name: dict[str, dict[str, str]]
    limit_by_title: dict[str, float | None]
    rights_by_title: dict[str, list[str]]
    disclosures_by_sid: dict[str, list[dict[str, Any]]]
    disclosures_by_entity: dict[str, list[dict[str, Any]]]
    delegations_by_to: dict[str, list[dict[str, Any]]]
    ap_clerk_pids: set[str]
    routine_clerk_pids: set[str]
    known_non_supplier_norm: set[str]
    documented_entries: set[str]
    site_headcounts: dict[str, int]
    covenants: list[dict[str, Any]]
    policies: dict[str, Any]
    roles: dict[str, dict[str, list[str]]]
    identifier_shapes: dict[str, Any]
    memo_staff: MemoDirectory
    memo_suppliers: MemoDirectory

    def person_dict(self, pid_or_empno: str | None, fallback_name: str | None = None) -> dict[str, Any] | None:
        """Build a standardized PersonRef dict from Person ID, Employee no, or Name."""
        row = None
        if pid_or_empno:
            row = self.staff_by_pid.get(pid_or_empno) or self.staff_by_empno.get(pid_or_empno)
        if row is None and fallback_name:
            row = self.staff_by_name.get(_norm_name(fallback_name))
        if row is None:
            if not pid_or_empno and not fallback_name:
                return None
            return {
                "person_id": pid_or_empno or "unknown",
                "employee_id": pid_or_empno or "",
                "name": fallback_name or str(pid_or_empno),
                "title": "Unknown",
                "department": "Unknown",
            }
        return {
            "person_id": row.get("Person ID", ""),
            "employee_id": row.get("Employee no", ""),
            "name": row.get("Name", ""),
            "title": row.get("Title", ""),
            "department": row.get("Department", ""),
        }

    def is_routine_clerk(self, pid: str | None) -> bool:
        """Return True if pid belongs to a routine AP/AR/GL/payroll posting clerk role."""
        return bool(pid and pid in self.routine_clerk_pids)

    def risky_rights_for(self, pid: str | None) -> list[str]:
        """Return sensitive ERP access rights held by pid's job title (sorted)."""
        if not pid:
            return []
        row = self.staff_by_pid.get(pid)
        if not row:
            return []
        title_key = _norm_name(row.get("Title", ""))
        return sorted({r for r in self.rights_by_title.get(title_key, []) if r.lower() in SENSITIVE_RIGHTS})

    def holders_of_rights(
        self,
        right_substrings: tuple[str, ...],
        role: str = "candidate_actor",
        note_prefix: str = "Holds access right(s)",
    ) -> list[dict[str, Any]]:
        """Return all staff members whose Title holds any of right_substrings in access-rights.csv."""
        targets = tuple(s.lower() for s in right_substrings)
        matching_titles: dict[str, list[str]] = {}
        for title_key, rights in self.rights_by_title.items():
            hits = sorted({r for r in rights if any(sub in r.lower() for sub in targets)})
            if hits:
                matching_titles[title_key] = hits

        actors: list[dict[str, Any]] = []
        for pid in sorted(self.staff_by_pid.keys()):
            row = self.staff_by_pid[pid]
            tkey = _norm_name(row.get("Title", ""))
            hits = matching_titles.get(tkey)
            if not hits:
                continue
            po = self.person_dict(pid)
            if po:
                po["role"] = role
                po["note"] = f"{note_prefix}: {', '.join(hits)}"
                actors.append(po)
        return actors

    def approval_limit_for(self, pid: str | None) -> tuple[bool, float]:
        """Return (is_unlimited, finite_limit) for pid's own title from authority-matrix.csv."""
        if not pid:
            return False, 0.0
        row = self.staff_by_pid.get(pid)
        if not row:
            return False, 0.0
        title_key = _norm_name(row.get("Title", ""))
        if title_key not in self.limit_by_title:
            return False, 0.0
        val = self.limit_by_title[title_key]
        if val is None:
            return True, float("inf")
        return False, float(val)

    def effective_approval_limit_for(
        self,
        pid: str | None,
        post_date: dt.date | None,
        scope_substr: str | None = None,
    ) -> tuple[bool, float]:
        """Return (is_unlimited, finite_limit) accounting for active delegations covering post_date."""
        is_unlim, limit_amt = self.approval_limit_for(pid)
        if is_unlim or not pid or post_date is None:
            return is_unlim, limit_amt
        scope_l = scope_substr.lower() if scope_substr is not None else None
        for d in self.delegations_by_to.get(pid, ()):
            vf = d.get("_vf_date")
            vt = d.get("_vt_date")
            if vf and vt and vf <= post_date <= vt:
                if scope_l is None or scope_l in d.get("_scope_l", ""):
                    from_unlim, from_lim = self.approval_limit_for(d.get("from_id"))
                    if from_unlim:
                        return True, float("inf")
                    if from_lim > limit_amt:
                        limit_amt = from_lim
        return False, limit_amt

    def has_delegation(self, pid: str | None, post_date: dt.date | None, scope_substr: str | None = None) -> bool:
        """Return True if pid holds an active delegation covering post_date."""
        if not pid or post_date is None:
            return False
        scope_l = scope_substr.lower() if scope_substr is not None else None
        for d in self.delegations_by_to.get(pid, ()):
            vf = d.get("_vf_date")
            vt = d.get("_vt_date")
            if vf is None and vt is None:
                vf = _to_date(d.get("valid_from"))
                vt = _to_date(d.get("valid_to"))
            if vf and vt and vf <= post_date <= vt:
                if scope_l is None or scope_l in d.get("_scope_l", d.get("scope", "").lower()):
                    return True
        return False

    def match_disclosure(self, entity_name: str | None, supplier_id: str | None = None) -> dict[str, Any] | None:
        """Return matching disclosure record from disclosures/all.csv by supplier ID or normalized entity name."""
        if supplier_id and supplier_id in self.disclosures_by_sid:
            return self.disclosures_by_sid[supplier_id][0]
        norm = _norm_name(entity_name)
        if norm and norm in self.disclosures_by_entity:
            return self.disclosures_by_entity[norm][0]
        return None

    def build_ap_trap_warning(
        self,
        preparer_pids: list[str],
        approver_pids: list[str] | None = None,
        direct_bypass_by_preparer: bool = False,
    ) -> str | None:
        """Build an AP-clerk trap warning noting that routine AP preparers are context, not primary suspects."""
        unique_pids = sorted({p for p in preparer_pids if p in self.ap_clerk_pids and p in self.staff_by_pid})
        if not unique_pids:
            return None
        clerks = [self.staff_by_pid[p] for p in unique_pids]
        names = ", ".join(c["Name"] for c in clerks)
        if direct_bypass_by_preparer:
            rights = sorted({r for c in clerks for r in self.risky_rights_for(c["Person ID"])})
            rights_txt = ", ".join(rights) if rights else "AP invoice entry"
            return (
                f"AP specialist(s) {names} posted lines and hold sensitive ERP rights ({rights_txt}); "
                f"verify entry_change_history, correspondence, and requester/bank-notice author before accusing."
            )
        app_pids = sorted({a for a in (approver_pids or []) if a and a in self.staff_by_pid and a not in self.ap_clerk_pids})
        app_names = [self.staff_by_pid[a]["Name"] for a in app_pids]
        app_hint = f" (approved by {', '.join(app_names)})" if app_names else ""
        return (
            f"Preparer {names} entered routine AP invoice/payment lines{app_hint}; "
            f"verify requester/approver and PBC supporting documents before accusing the AP clerk."
        )


def _build_context(dataset: str) -> tuple[_AuditContext, Any]:
    """Load corporate records and ledger summary metadata into an _AuditContext."""
    records = load_records(dataset)
    con = get_ledger_connection(dataset)
    cur = con.cursor()

    totals = cur.execute(
        'SELECT COUNT(*), COUNT(DISTINCT "Entry number"), MIN("Posting date"), MAX("Posting date") FROM ledger'
    ).fetchone()
    ledger_rows = int(totals[0] or 0)
    unique_entries = int(totals[1] or 0)
    min_date = _to_date(totals[2]) or dt.date.today().replace(month=1, day=1)
    max_date = _to_date(totals[3]) or min_date

    modal_row = cur.execute(
        """
        SELECT EXTRACT(YEAR FROM "Posting date")::INT AS yr, COUNT(*) AS cnt
        FROM ledger
        WHERE "Posting date" IS NOT NULL
        GROUP BY 1
        ORDER BY cnt DESC, yr ASC
        LIMIT 1
        """
    ).fetchone()
    modal_year = int(modal_row[0]) if modal_row and modal_row[0] is not None else min_date.year

    opening_rows = cur.execute(
        """
        SELECT DISTINCT "Entry number", "Posting date"
        FROM ledger
        WHERE lowerUTF8(COALESCE(Memo, '')) LIKE 'opening balance%'
        ORDER BY 1, 2
        """
    ).fetchall()
    opening_entry_numbers = {str(r[0]) for r in opening_rows if r[0]}
    opening_dates = [d for r in opening_rows if (d := _to_date(r[1])) is not None]

    fiscal_year, fiscal_year_end, post_year_end_start, cutoff_window_start = _derive_fiscal_boundaries(
        min_date, max_date, modal_year, opening_dates
    )

    entry_amounts: dict[str, float] = {}
    for entry_no, amt in cur.execute(
        'SELECT "Entry number", ROUND(SUM(COALESCE(Debit, 0.0)), 2) FROM ledger GROUP BY 1 ORDER BY 1'
    ).fetchall():
        entry_amounts[str(entry_no)] = float(amt or 0.0)

    staff_by_pid: dict[str, dict[str, str]] = {}
    staff_by_empno: dict[str, dict[str, str]] = {}
    staff_by_name: dict[str, dict[str, str]] = {}
    ap_clerk_pids: set[str] = set()
    routine_clerk_pids: set[str] = set()
    for row in records["staff"]:
        pid = row.get("Person ID", "").strip()
        empno = row.get("Employee no", "").strip()
        name = row.get("Name", "").strip()
        title = row.get("Title", "").strip().lower()
        if pid:
            staff_by_pid[pid] = row
        if empno:
            staff_by_empno[empno] = row
        if name:
            staff_by_name[_norm_name(name)] = row
        if pid and ("accounts payable specialist" in title or "accounts payable clerk" in title):
            ap_clerk_pids.add(pid)
        if pid and any(sub in title for sub in ROUTINE_CLERK_TITLE_SUBSTRINGS):
            routine_clerk_pids.add(pid)

    # Dynamically classify high-volume AP, GL, and AR preparers as routine posting clerks
    for pid, _cnt in cur.execute(
        f"""
        SELECT "Preparer ID", COUNT(DISTINCT "Entry number")
        FROM ledger
        WHERE (journal_is(Source, 'supplier_invoices') OR journal_is(Source, 'supplier_payments')) AND "Preparer ID" IS NOT NULL
        GROUP BY 1
        HAVING COUNT(DISTINCT "Entry number") >= {int(ROUTINE_AP_VOLUME_THRESHOLD)}
        ORDER BY 1
        """
    ).fetchall():
        if pid:
            ap_clerk_pids.add(str(pid))
            routine_clerk_pids.add(str(pid))

    for pid, _cnt in cur.execute(
        f"""
        SELECT "Preparer ID", COUNT(DISTINCT "Entry number")
        FROM ledger
        WHERE journal_is(Source, 'general') AND "Preparer ID" IS NOT NULL
        GROUP BY 1
        HAVING COUNT(DISTINCT "Entry number") >= {int(ROUTINE_GL_VOLUME_THRESHOLD)}
        ORDER BY 1
        """
    ).fetchall():
        if pid:
            routine_clerk_pids.add(str(pid))

    for pid, _cnt in cur.execute(
        f"""
        SELECT "Preparer ID", COUNT(DISTINCT "Entry number")
        FROM ledger
        WHERE journal_is(Source, 'sales') AND "Preparer ID" IS NOT NULL
        GROUP BY 1
        HAVING COUNT(DISTINCT "Entry number") >= {int(ROUTINE_AR_VOLUME_THRESHOLD)}
        ORDER BY 1
        """
    ).fetchall():
        if pid:
            routine_clerk_pids.add(str(pid))

    suppliers_by_name = {_norm_name(r.get("Name")): r for r in records["suppliers"] if r.get("Name")}
    customers_by_name = {_norm_name(r.get("Name")): r for r in records["customers"] if r.get("Name")}

    limit_by_title: dict[str, float | None] = {}
    for r in records["authority_matrix"]:
        t = _norm_name(r.get("Title"))
        if t:
            limit_by_title[t] = None if r.get("is_unlimited") else float(r.get("limit_amount") or 0.0)

    rights_by_title: dict[str, list[str]] = defaultdict(list)
    for r in records["access_rights"]:
        t = _norm_name(r.get("Title"))
        right = r.get("Right", "").strip()
        if t and right:
            rights_by_title[t].append(right)

    disclosures_by_sid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    disclosures_by_entity: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in records["disclosures"]:
        sid = d.get("Supplier ID", "").strip()
        if sid and sid != "-":
            disclosures_by_sid[sid].append(d)
        for ent in d.get("mentioned_entities", []):
            disclosures_by_entity[_norm_name(ent)].append(d)

    delegations_by_to: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in records["delegations"]:
        to_id = d.get("to_id")
        if to_id:
            delegations_by_to[to_id].append(
                {
                    **d,
                    "_vf_date": _to_date(d.get("valid_from")),
                    "_vt_date": _to_date(d.get("valid_to")),
                    "_scope_l": d.get("scope", "").lower(),
                }
            )

    known_non_supplier_norm = {_norm_name(p) for p in records.get("known_non_supplier_payees", []) if p}

    ctx = _AuditContext(
        dataset=dataset,
        records=records,
        entry_amounts=entry_amounts,
        ledger_rows=ledger_rows,
        unique_entries=unique_entries,
        min_date=min_date,
        max_date=max_date,
        fiscal_year=fiscal_year,
        fiscal_year_end=fiscal_year_end,
        post_year_end_start=post_year_end_start,
        cutoff_window_start=cutoff_window_start,
        opening_entry_numbers=opening_entry_numbers,
        staff_by_pid=staff_by_pid,
        staff_by_empno=staff_by_empno,
        staff_by_name=staff_by_name,
        suppliers_by_name=suppliers_by_name,
        customers_by_name=customers_by_name,
        limit_by_title=limit_by_title,
        rights_by_title=dict(rights_by_title),
        disclosures_by_sid=dict(disclosures_by_sid),
        disclosures_by_entity=dict(disclosures_by_entity),
        delegations_by_to=dict(delegations_by_to),
        ap_clerk_pids=ap_clerk_pids,
        routine_clerk_pids=routine_clerk_pids,
        known_non_supplier_norm=known_non_supplier_norm,
        documented_entries=set(extract_documented_entries(
            records["documents"], records["loan_statements"], records["rent_schedules"],
            records["tax_filings"], entry_amounts,
        )),
        site_headcounts=records.get("site_headcounts", {}),
        covenants=records.get("covenants", []),
        policies=resolve_case_policies(cur, records["policies"], records["authority_matrix"]),
        identifier_shapes=ledger_id_profile(cur, records["staff"]),
        memo_staff=MemoDirectory(records["staff"], "Employee no"),
        memo_suppliers=MemoDirectory(records["suppliers"], "Name"),
        roles=read_ledger_roles(cur),
    )
    return ctx, cur


def _fetch_ap_cd_rows(cur: Any, ctx: _AuditContext | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch deterministically aggregated Accounts Payable and Cash Disbursements entries."""
    ap_rows = cur.execute(
        """
        SELECT
            "Entry number" AS entry_no,
            "Posting date" AS dt,
            "Document number" AS doc_no,
            MIN(Memo) AS memo,
            TRIM(regexp_extract(MIN(Memo), '^(.+?)\\s+(?:inv|credit note|cn|reversal)\\s+', 1)) AS vendor_raw,
            ROUND(SUM(CASE WHEN account_is(Account, 'payables') THEN COALESCE(Credit, 0) - COALESCE(Debit, 0) ELSE 0 END), 2) AS net_ap,
            MAX(CASE WHEN NOT account_is(Account, 'payables') THEN Account END) AS exp_acct,
            MIN(Preparer) AS prep,
            MIN("Preparer ID") AS prep_id,
            MIN(Approver) AS app,
            MIN("Approver ID") AS app_id
        FROM ledger
        WHERE journal_is(Source, 'supplier_invoices')
        GROUP BY 1, 2, 3
        ORDER BY 1, 2, 3
        """
    ).fetchall()
    ap_list = []
    for r in ap_rows:
        vendor = str(r[4] or "").strip()
        doc_no = str(r[2] or "")
        memo = str(r[3] or "")
        reference = doc_no.upper()
        if not vendor and ctx:
            vendor = ctx.memo_suppliers.find(memo)
            if vendor:
                reference = shared_posting_reference(memo) or reference
        ap_list.append(
            {
                "entry_no": str(r[0]),
                "dt": r[1] if isinstance(r[1], dt.date) and not isinstance(r[1], dt.datetime) else _to_date(r[1]),
                "doc_no": doc_no,
                "doc_upper": reference,
                "memo": str(r[3] or ""),
                "vendor": vendor,
                "vnorm": _norm_name(vendor) if vendor else "",
                "net_ap": float(r[5] or 0.0),
                "exp_acct": str(r[6] or ""),
                "prep": str(r[7] or ""),
                "prep_id": str(r[8]) if r[8] else None,
                "app": str(r[9]) if r[9] else None,
                "app_id": str(r[10]) if r[10] else None,
            }
        )

    cd_rows = cur.execute(
        """
        SELECT
            "Entry number" AS entry_no,
            "Posting date" AS dt,
            "Document number" AS doc_no,
            MIN(Memo) AS memo,
            TRIM(regexp_extract(MIN(Memo), '^AP pymt - (.+?)\\s+inv\\s+(.+)$', 1)) AS vendor_raw,
            TRIM(regexp_extract(MIN(Memo), '^AP pymt - (.+?)\\s+inv\\s+(.+)$', 2)) AS inv_ref,
            ROUND(SUM(CASE WHEN account_is(Account, 'payables') THEN COALESCE(Debit, 0) - COALESCE(Credit, 0) ELSE 0 END), 2) AS net_paid,
            MIN(Preparer) AS prep,
            MIN("Preparer ID") AS prep_id,
            MIN(Approver) AS app,
            MIN("Approver ID") AS app_id
        FROM ledger
        WHERE journal_is(Source, 'supplier_payments')
        GROUP BY 1, 2, 3
        ORDER BY 1, 2, 3
        """
    ).fetchall()
    cd_list = []
    for r in cd_rows:
        vendor = str(r[4] or "").strip()
        inv_ref = str(r[5] or "").strip()
        if not vendor and ctx:
            memo = str(r[3] or "")
            vendor = ctx.memo_suppliers.find(memo)
            if vendor:
                inv_ref = shared_posting_reference(memo)
        cd_list.append(
            {
                "entry_no": str(r[0]),
                "dt": r[1] if isinstance(r[1], dt.date) and not isinstance(r[1], dt.datetime) else _to_date(r[1]),
                "doc_no": str(r[2] or ""),
                "memo": str(r[3] or ""),
                "vendor": vendor,
                "vnorm": _norm_name(vendor) if vendor else "",
                "inv_ref": inv_ref,
                "inv_upper": inv_ref.upper(),
                "net_paid": float(r[6] or 0.0),
                "prep": str(r[7] or ""),
                "prep_id": str(r[8]) if r[8] else None,
                "app": str(r[9]) if r[9] else None,
                "app_id": str(r[10]) if r[10] else None,
            }
        )
    return ap_list, cd_list


def _detect_duplicate_invoices(
    ctx: _AuditContext,
    ap_list: list[dict[str, Any]],
    cd_list: list[dict[str, Any]],
) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect unreversed double-paid AP invoices grouped by normalized vendor name."""
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []

    paid_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for cd in cd_list:
        if cd["net_paid"] > 0 and cd["vnorm"] and cd["inv_upper"]:
            paid_by_key[(cd["vnorm"], cd["inv_upper"])].append(cd)

    reversals_by_vendor_amt: dict[tuple[str, float], list[dict[str, Any]]] = defaultdict(list)
    pos_by_vendor_amt: dict[tuple[str, float], list[dict[str, Any]]] = defaultdict(list)
    for ap in ap_list:
        vnorm = ap["vnorm"]
        if not vnorm:
            continue
        amt = round(ap["net_ap"], 2)
        if amt < 0:
            reversals_by_vendor_amt[(vnorm, round(-amt, 2))].append(ap)
        elif amt > 0:
            pos_by_vendor_amt[(vnorm, amt)].append(ap)

    double_paid_pairs: list[dict[str, Any]] = []
    voided_by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    recurring_cleared: list[tuple[str, float, list[dict[str, Any]]]] = []

    for (vnorm, amt), rows in sorted(pos_by_vendor_amt.items()):
        if len(rows) < 2:
            continue
        rows_sorted = sorted(rows, key=lambda x: (x["dt"] or dt.date.min, x["entry_no"]))
        rev_pool = sorted(
            reversals_by_vendor_amt.get((vnorm, amt), []),
            key=lambda x: (x["dt"] or dt.date.min, x["entry_no"]),
        )

        # Identify recurring fixed-fee service contracts (>=4 identical amounts across >=3 months, no similar refs)
        if len(rows_sorted) >= 4 and not rev_pool:
            months = {(r["dt"].year, r["dt"].month) for r in rows_sorted if r["dt"]}
            if len(months) >= 3 and not _any_similar_invoice_refs([r["doc_no"] for r in rows_sorted]):
                recurring_cleared.append((rows_sorted[0]["vendor"], amt, rows_sorted))
                continue

        # Check pairs within DUP_INVOICE_MAX_GAP_DAYS (sorted by dt, so break once gap exceeds window)
        n_rows = len(rows_sorted)
        for i in range(n_rows):
            a = rows_sorted[i]
            a_dt = a["dt"]
            if not a_dt:
                continue
            for j in range(i + 1, n_rows):
                b = rows_sorted[j]
                b_dt = b["dt"]
                if not b_dt:
                    continue
                gap = (b_dt - a_dt).days
                if gap > DUP_INVOICE_MAX_GAP_DAYS:
                    break
                similar = _invoice_refs_similar(a["doc_no"], b["doc_no"])
                paid_a = paid_by_key.get((vnorm, a["doc_upper"]), ())
                paid_b = paid_by_key.get((vnorm, b["doc_upper"]), ())

                has_reversal = False
                for rv in rev_pool:
                    if rv["dt"] and abs((rv["dt"] - a_dt).days) <= DUP_INVOICE_MAX_GAP_DAYS:
                        has_reversal = True
                        break
                if has_reversal or not (paid_a and paid_b):
                    if similar or gap <= 14:
                        voided_by_vendor[vnorm].append({"vendor": a["vendor"], "a": a, "b": b, "rev": rev_pool[:2]})
                    continue

                double_paid_pairs.append(
                    {
                        "vnorm": vnorm,
                        "vendor": a["vendor"],
                        "amt": amt,
                        "a": a,
                        "b": b,
                        "cd_a": paid_a[0],
                        "cd_b": paid_b[0],
                        "similar_ref": similar,
                        "gap_days": gap,
                    }
                )

    # Cleared: voided duplicate invoice pairs (deterministically sorted)
    for vnorm, items in sorted(voided_by_vendor.items()):
        items_sorted = sorted(items, key=lambda it: (it["a"]["entry_no"], it["b"]["entry_no"]))
        vendor = items_sorted[0]["vendor"]
        sup = ctx.suppliers_by_name.get(vnorm, {})
        entries = list(
            dict.fromkeys(
                e
                for it in items_sorted
                for e in (it["a"]["entry_no"], it["b"]["entry_no"], *(r["entry_no"] for r in it["rev"]))
            )
        )
        first_prep = items_sorted[0]["a"]["prep_id"]
        first_app = items_sorted[0]["b"]["app_id"] or items_sorted[0]["a"]["app_id"]
        cleared.append(
            _CandidateLead(
                title=f"Cleared Duplicate Look-Alike: {vendor} (Voided Reversals)",
                status="cleared",
                primary_person=ctx.person_dict(first_app or first_prep, items_sorted[0]["a"]["prep"]),
                entity_name=vendor,
                entity_id=sup.get("Supplier ID") or f"vendor-{vnorm}",
                typologies=["duplicate_invoice_voided"],
                base_risk=12.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "VOIDED_DUPLICATE",
                        "severity": "info",
                        "summary": f"{len(items_sorted)} duplicate invoice pair(s) properly voided via negative AP reversal entries without double payment.",
                    }
                ],
                cleared_reason=(
                    f"Innocent look-alike: {len(items_sorted)} duplicate AP posting(s) for {vendor} were offset by "
                    f"negative reversal entries ('Void duplicate entry') and only paid once in Cash Disbursements."
                ),
            )
        )

    # Cleared: recurring fixed-fee contracts
    for vendor, amt, rows_sorted in sorted(recurring_cleared, key=lambda x: (_norm_name(x[0]), x[1])):
        vnorm = _norm_name(vendor)
        sup = ctx.suppliers_by_name.get(vnorm, {})
        entries = [r["entry_no"] for r in rows_sorted]
        cleared.append(
            _CandidateLead(
                title=f"Cleared Recurring Fixed-Fee Contract: {vendor}",
                status="cleared",
                primary_person=ctx.person_dict(rows_sorted[0]["app_id"] or rows_sorted[0]["prep_id"], rows_sorted[0]["prep"]),
                entity_name=vendor,
                entity_id=sup.get("Supplier ID") or f"vendor-{vnorm}",
                typologies=["recurring_fixed_fee"],
                base_risk=10.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "RECURRING_FIXED_FEE",
                        "severity": "info",
                        "summary": f"{len(rows_sorted)} distinct monthly invoices at fixed contract amount ${amt:,.2f} with unrelated invoice numbers.",
                    }
                ],
                cleared_reason=(
                    f"Innocent look-alike: {vendor} has {len(rows_sorted)} regular invoices at ${amt:,.2f} across "
                    f"multiple months with non-similar invoice numbers (recurring fixed-fee schedule)."
                ),
            )
        )

    # Group unreversed double-paid pairs by normalized vendor name (NOT by AP clerk Preparer ID)
    by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pair in double_paid_pairs:
        by_vendor[pair["vnorm"]].append(pair)

    dup_weight = get_typology_weight("duplicate_double_paid_invoice")["base_risk"]
    vendor_candidates: list[tuple[float, str, _CandidateLead]] = []

    for vnorm, pairs in sorted(by_vendor.items()):
        pairs_sorted = sorted(
            pairs,
            key=lambda p: (-int(p["similar_ref"]), -p["amt"], p["b"]["entry_no"], p["a"]["entry_no"]),
        )
        vendor_name = pairs_sorted[0]["vendor"]
        sup = ctx.suppliers_by_name.get(vnorm, {})
        sid = sup.get("Supplier ID") or f"vendor-{vnorm}"
        dup_entries = list(dict.fromkeys(p["b"]["entry_no"] for p in pairs_sorted))
        total_dup_exposure = round(sum(ctx.entry_amounts.get(e, 0.0) for e in dup_entries), 2)
        if total_dup_exposure < DUP_INVOICE_MIN_EXPOSURE:
            continue

        diag_ids = dup_entries[:2]
        similar_cnt = sum(1 for p in pairs_sorted if p["similar_ref"])

        ap_prep_counts = Counter(p["b"]["prep_id"] for p in pairs_sorted if p["b"]["prep_id"])
        cd_prep_counts = Counter(p["cd_b"]["prep_id"] for p in pairs_sorted if p["cd_b"]["prep_id"])
        ap_app_counts = Counter(
            (p["b"]["app_id"] or p["a"]["app_id"])
            for p in pairs_sorted
            if (p["b"]["app_id"] or p["a"]["app_id"])
        )

        related: list[dict[str, Any]] = []
        candidates_actors: list[dict[str, Any]] = []
        for aid, cnt in _sorted_counts(ap_app_counts):
            po = ctx.person_dict(aid)
            if po:
                role = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "ap_approver"
                po["role"] = role
                po["note"] = f"Approved {cnt} duplicate AP posting(s) for {vendor_name}"
                related.append(po)
                if not ctx.is_routine_clerk(aid):
                    candidates_actors.append(dict(po, role="candidate_actor"))

        for pid, cnt in _sorted_counts(ap_prep_counts):
            po = ctx.person_dict(pid)
            if po:
                rights = ctx.risky_rights_for(pid)
                rights_note = f"; rights: {', '.join(rights)}" if rights else ""
                po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "posting_clerk"
                po["note"] = f"Posted {cnt} duplicate AP invoice(s) for {vendor_name}{rights_note}"
                related.append(po)
                if any(r in ("override duplicate check", "edit payment bank details") for r in rights):
                    candidates_actors.append(
                        dict(
                            po,
                            role="candidate_actor",
                            note=f"Posted {cnt} duplicate AP invoice(s) and holds {', '.join(rights)} (verify bank-notice/requester in PBC)",
                        )
                    )

        for pid, cnt in _sorted_counts(cd_prep_counts):
            if pid in ap_prep_counts:
                continue
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "cash_disbursement_preparer"
                po["note"] = f"Prepared {cnt} Cash Disbursement(s) for duplicate invoice(s)"
                related.append(po)

        # Include holders of supplier bank-notice / master maintenance rights as candidate actors context
        bank_right_holders = ctx.holders_of_rights(
            ("file supplier bank notice", "maintain supplier master"),
            role="candidate_actor",
            note_prefix="Can file bank notice / edit supplier master",
        )
        # Keep non-clerk approvers and clerks with override rights first; append supplier-master/bank-notice holders
        candidates_actors = _dedup_people(candidates_actors + bank_right_holders)

        signals = [
            {
                "code": "DOUBLE_PAID_INVOICE",
                "severity": "critical" if similar_cnt >= 1 or total_dup_exposure >= 25000.0 else "high",
                "summary": (
                    f"{vendor_name}: {len(pairs_sorted)} unreversed double-paid AP invoice pair(s) "
                    f"(${total_dup_exposure:,.2f} duplicate exposure; {similar_cnt} with altered/affixed invoice numbers "
                    f"such as {pairs_sorted[0]['a']['doc_no']} -> {pairs_sorted[0]['b']['doc_no']}). "
                    f"Suspect unknown from ledger alone; inspect entry_change_history and correspondence for bank-detail diversion."
                ),
            }
        ]
        if similar_cnt >= 1:
            signals.append(
                {
                    "code": "ALTERED_INVOICE_REF_DIVERSION_RISK",
                    "severity": "critical",
                    "summary": (
                        f"{similar_cnt} of {len(pairs_sorted)} duplicate pair(s) use altered invoice numbers "
                        f"(top pair: {pairs_sorted[0]['a']['entry_no']} / {pairs_sorted[0]['b']['entry_no']} for ${pairs_sorted[0]['amt']:,.2f}), "
                        f"a primary indicator of supplier bank-detail diversion or duplicate-check bypass."
                    ),
                }
            )

        prep_pids = [pid for pid, _ in _sorted_counts(ap_prep_counts)]
        app_pids = [aid for aid, _ in _sorted_counts(ap_app_counts)]
        direct_override = any("override duplicate check" in ctx.risky_rights_for(p) for p in prep_pids)
        warning = ctx.build_ap_trap_warning(prep_pids, app_pids, direct_bypass_by_preparer=direct_override)

        # Score favors vendors with altered invoice refs + large single/total duplicate exposure
        base_r = dup_weight + min(
            7.0,
            (3.0 if similar_cnt >= 1 else 0.0)
            + min(2.5, similar_cnt * 0.35)
            + math.log1p(pairs_sorted[0]["amt"] / 5000.0) * 0.75,
        )
        lead = _CandidateLead(
            title=f"Double-Paid Invoices & Bank-Diversion Risk ({vendor_name})",
            status="suspect",
            primary_person=None,
            related_people=_dedup_people(related),
            candidate_actors=candidates_actors,
            entity_name=vendor_name,
            entity_id=sid,
            typologies=["duplicate_double_paid_invoice"],
            base_risk=base_r,
            evoi_bonus=8.0 if similar_cnt >= 1 else 3.0,
            all_transaction_ids=dup_entries,
            diagnostic_transaction_ids=diag_ids,
            signals=signals,
            ap_clerk_trap_warning=warning,
            exposure_override=total_dup_exposure,
            merge_key=f"vendor|{sid}",
        )
        rank_score = base_r + (20.0 if similar_cnt >= 1 else 0.0) + math.log1p(total_dup_exposure)
        vendor_candidates.append((rank_score, vnorm, lead))

    vendor_candidates.sort(key=lambda x: (-x[0], x[1]))
    for _, _, lead in vendor_candidates[:MAX_LEADS_PER_DETECTOR]:
        suspects.append(lead)

    return suspects, cleared


def _detect_fast_pay_and_disclosures(
    ctx: _AuditContext,
    ap_list: list[dict[str, Any]],
    cd_list: list[dict[str, Any]],
) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect off-cycle payment runs, disclosed conflicts (cleared), and fast-pay anomalies by vendor."""
    offcycle_candidates: list[tuple[float, str, _CandidateLead]] = []
    cleared: list[_CandidateLead] = []

    ap_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    ap_by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ap in ap_list:
        if ap["net_ap"] > 0 and ap["vnorm"]:
            vnorm = ap["vnorm"]
            ap_by_key[(vnorm, ap["doc_upper"])] = ap
            ap_by_vendor[vnorm].append(ap)

    matched_by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_lags: list[int] = []
    offcycle_cds: list[dict[str, Any]] = []
    payments_by_vendor: Counter[str] = Counter()
    payment_policy = ctx.policies.get("policy_ids", {}).get("payment_run_days", "the case payment policy")
    allowed_days = {d.lower() for d in ctx.policies.get("payment_run_days", [])}
    _WEEKDAY_MAP = {
        "monday": 0,
        "tuesday": 1,
        "wednesday": 2,
        "thursday": 3,
        "friday": 4,
        "saturday": 5,
        "sunday": 6,
    }
    allowed_weekdays = {_WEEKDAY_MAP[d] for d in allowed_days if d in _WEEKDAY_MAP}

    for cd in cd_list:
        if cd["net_paid"] <= 0 or not cd["vnorm"]:
            continue
        payments_by_vendor[cd["vnorm"]] += 1
        cd_dt = cd["dt"]
        if cd_dt and allowed_weekdays and cd_dt.weekday() not in allowed_weekdays:
            offcycle_cds.append(cd)
        vnorm = cd["vnorm"]
        ap = ap_by_key.get((vnorm, cd["inv_upper"]))
        if ap and ap["dt"] and cd_dt:
            lag = (cd_dt - ap["dt"]).days
            all_lags.append(lag)
            matched_by_vendor[vnorm].append({"ap": ap, "cd": cd, "lag": lag})

    # Off-cycle payment runs grouped by normalized vendor name (NOT by AP clerk Preparer ID)
    if offcycle_cds:
        by_v: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for cd in offcycle_cds:
            by_v[cd["vnorm"]].append(cd)
        off_weight = get_typology_weight("off_cycle_payment_run")["base_risk"]
        for vnorm, rows in sorted(by_v.items()):
            rows_sorted = sorted(rows, key=lambda r: (-r["net_paid"], r["entry_no"]))
            vendor_name = rows_sorted[0]["vendor"]
            sid = ctx.suppliers_by_name.get(vnorm, {}).get("Supplier ID") or f"vendor-{vnorm}"
            entries = [r["entry_no"] for r in rows_sorted]
            prep_pids = sorted({r["prep_id"] for r in rows_sorted if r["prep_id"]})
            app_pids = sorted({r["app_id"] for r in rows_sorted if r["app_id"]})
            related = []
            cand_actors = []
            for pid in app_pids:
                po = ctx.person_dict(pid)
                if po:
                    po["role"] = "payment_approver"
                    po["note"] = "Approved off-cycle payment run"
                    related.append(po)
                    if not ctx.is_routine_clerk(pid):
                        cand_actors.append(dict(po, role="candidate_actor"))
            for pid in prep_pids:
                po = ctx.person_dict(pid)
                if po:
                    po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "posting_clerk"
                    po["note"] = "Prepared off-cycle Cash Disbursement line"
                    related.append(po)
            exposure = sum(row["net_paid"] for row in rows_sorted)
            frequency = len(rows_sorted) / payments_by_vendor[vnorm]
            score = math.log1p(exposure) * frequency
            lead = _CandidateLead(
                title=f"Off-Cycle Payment Runs Outside Policy Days ({vendor_name})",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=vendor_name,
                entity_id=sid,
                typologies=["off_cycle_payment_run"],
                base_risk=off_weight,
                evoi_bonus=2.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "OFF_CYCLE_PAYMENT",
                        "severity": "medium",
                        "summary": f"{len(rows_sorted)} payment run entries for {vendor_name} posted outside {payment_policy} allowed days ({', '.join(sorted(allowed_days))}).",
                    }
                ],
                ap_clerk_trap_warning=ctx.build_ap_trap_warning(prep_pids, app_pids),
                merge_key=f"vendor|{sid}",
            )
            offcycle_candidates.append((score, vnorm, lead))

    all_lags_sorted = sorted(all_lags)
    company_median = float(all_lags_sorted[len(all_lags_sorted) // 2]) if all_lags_sorted else 30.0

    # 1. Explicitly clear all disclosed suppliers present in AP
    seen_disclosed_vendors: set[str] = set()
    for vnorm, ap_rows in sorted(ap_by_vendor.items()):
        sup = ctx.suppliers_by_name.get(vnorm, {})
        sid = sup.get("Supplier ID")
        disc = ctx.match_disclosure(ap_rows[0]["vendor"], sid)
        if not disc:
            continue
        seen_disclosed_vendors.add(vnorm)
        vendor_name = ap_rows[0]["vendor"]
        matches = matched_by_vendor.get(vnorm, [])
        avg_lag = sum(m["lag"] for m in matches) / len(matches) if matches else None
        sorted_ap = sorted(ap_rows, key=lambda x: (-x["net_ap"], x["entry_no"]))
        entries = [r["entry_no"] for r in sorted_ap]
        cleared.append(
            _CandidateLead(
                title=f"Cleared Disclosed Supplier Interest: {vendor_name}",
                status="cleared",
                primary_person=ctx.person_dict(disc.get("person_id"), disc.get("employee_name")),
                entity_name=vendor_name,
                entity_id=sid or f"vendor-{vnorm}",
                typologies=["disclosed_conflict_cleared"],
                base_risk=15.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "DISCLOSED_INTEREST",
                        "severity": "info",
                        "summary": (
                            f"Employee {disc.get('Employee')} disclosed '{disc.get('Nature')}' on "
                            f"{disc.get('Filed on')} in disclosures/all.csv"
                            + (f" (avg pay {avg_lag:.1f}d)." if avg_lag is not None else ".")
                        ),
                    }
                ],
                cleared_reason=(
                    f"Disclosed outside interest: {disc.get('Employee')} filed disclosure on {disc.get('Filed on')} "
                    f"covering {vendor_name} ({sid or 'unlisted'}): {disc.get('Nature')}."
                ),
            )
        )

    terms_days = ctx.policies.get("payment_terms_days")
    if terms_days is None and all_lags:
        terms_days = int(statistics.median(all_lags))
        ctx.policies["payment_terms_days"] = terms_days
        ctx.policies["sources"]["payment_terms_days"] = "ledger estimate"
        logging.getLogger(__name__).warning("Payment terms inferred from observed invoice-to-payment timing.")

    # 2. Within-vendor outliers and chronic early payment relative to applicable terms.
    supplier_terms = ctx.policies.get("supplier_payment_terms_days", {})
    conflicts = set(ctx.policies.get("supplier_payment_terms_conflicts", ()))
    fp_base = get_typology_weight("fast_pay_terms_violation")["base_risk"]
    fast_candidates: list[tuple[float, str, _CandidateLead]] = []

    for vnorm, matches in sorted(matched_by_vendor.items()):
        if vnorm in seen_disclosed_vendors or len(matches) < 5:
            continue
        lags = sorted(m["lag"] for m in matches)
        med_lag = float(lags[len(lags) // 2])
        avg_lag = sum(lags) / len(lags)
        vendor_name = matches[0]["ap"]["vendor"]
        sup = ctx.suppliers_by_name.get(vnorm, {})
        sid = sup.get("Supplier ID") or f"vendor-{vnorm}"
        category = sup.get("Category", "unknown")
        if sid.casefold() in conflicts:
            continue
        contract_days = supplier_terms.get(sid.casefold())
        applicable_days = contract_days if contract_days is not None else terms_days
        # Net days are a settlement deadline. With explicit supplier terms,
        # routine payments near that deadline do not indicate preferential treatment.
        fast_threshold = min(4, contract_days * 0.25) if contract_days is not None else 4
        chronic_baseline = contract_days if contract_days is not None else company_median

        fast_outliers = [
            m for m in matches if m["lag"] <= fast_threshold and (applicable_days is None or m["lag"] < applicable_days)
        ]
        fast_amt = sum(m["ap"]["net_ap"] for m in fast_outliers)
        if (
            med_lag >= 14.0
            and len(fast_outliers) >= FAST_PAY_OVERRIDE_MIN_COUNT
            and fast_amt >= FAST_PAY_OVERRIDE_MIN_AMT
        ):
            fast_sorted = sorted(fast_outliers, key=lambda m: (-m["ap"]["net_ap"], m["lag"], m["cd"]["entry_no"]))
            cd_entries = [m["cd"]["entry_no"] for m in fast_sorted]
            ap_preps = sorted({m["ap"]["prep_id"] for m in fast_sorted if m["ap"]["prep_id"]})
            cd_preps = sorted({m["cd"]["prep_id"] for m in fast_sorted if m["cd"]["prep_id"]})
            app_counts = Counter(m["ap"]["app_id"] for m in fast_sorted if m["ap"]["app_id"])
            cd_app_counts = Counter(m["cd"]["app_id"] for m in fast_sorted if m["cd"]["app_id"])

            related = []
            cand_actors = []
            for aid, cnt in _sorted_counts(app_counts) + _sorted_counts(cd_app_counts):
                po = ctx.person_dict(aid)
                if po:
                    po["role"] = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "ap_approver"
                    po["note"] = f"Approved {cnt} fast-paid invoice/payment line(s)"
                    related.append(po)
                    if not ctx.is_routine_clerk(aid):
                        cand_actors.append(dict(po, role="candidate_actor"))
            for pid in sorted(set(ap_preps + cd_preps)):
                po = ctx.person_dict(pid)
                if po:
                    po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "preparer"
                    po["note"] = "Prepared AP/payment lines; verify approval and delivery evidence"
                    related.append(po)

            base_r = fp_base + 4.0 + min(6.0, len(fast_outliers) * 1.0 + math.log1p(fast_amt / 10000.0) * 1.0)
            if base_r >= FAST_PAY_MIN_BASE_RISK:
                lead = _CandidateLead(
                    title=f"Fast-Pay Terms Override vs Vendor Baseline ({vendor_name})",
                    primary_person=None,
                    related_people=_dedup_people(related),
                    candidate_actors=_dedup_people(cand_actors),
                    entity_name=vendor_name,
                    entity_id=sid,
                    typologies=["fast_pay_terms_violation"],
                    base_risk=base_r,
                    evoi_bonus=2.0,
                    all_transaction_ids=cd_entries,
                    diagnostic_transaction_ids=cd_entries[:2],
                    signals=[
                        {
                            "code": "FAST_PAY_OVERRIDE",
                            "severity": "medium",
                            "summary": (
                                f"{len(fast_outliers)} of {len(matches)} invoices paid in <={fast_threshold:g} days (vendor median {med_lag:.0f}d, "
                                f"company median {company_median:.0f}d), totaling ${fast_amt:,.2f} ({category})."
                            ),
                        }
                    ],
                    ap_clerk_trap_warning=ctx.build_ap_trap_warning(ap_preps + cd_preps, [a for a, _ in _sorted_counts(app_counts)]),
                    merge_key=f"vendor|{sid}",
                )
                score_rank = fast_amt * (1.3 if category == "services" else 1.0) * (1.0 + len(fast_outliers) * 0.1)
                fast_candidates.append((score_rank, vnorm, lead))
            continue

        # 3. Consistently ultra-fast paid undisclosed suppliers
        if (
            len(matches) >= FAST_PAY_CHRONIC_MIN_COUNT
            and avg_lag <= min(7.0, 0.25 * chronic_baseline)
            and (applicable_days is None or avg_lag < applicable_days)
        ):
            tot_amt = sum(m["ap"]["net_ap"] for m in matches)
            if tot_amt < FAST_PAY_CHRONIC_MIN_AMT:
                continue
            matches_sorted = sorted(matches, key=lambda m: (m["lag"], -m["ap"]["net_ap"], m["ap"]["entry_no"]))
            ap_entries = [m["ap"]["entry_no"] for m in matches_sorted]
            ap_preps = sorted({m["ap"]["prep_id"] for m in matches_sorted if m["ap"]["prep_id"]})
            app_counts = Counter(m["ap"]["app_id"] for m in matches_sorted if m["ap"]["app_id"])
            app_sorted = _sorted_counts(app_counts)
            conc = (app_sorted[0][1] / sum(app_counts.values())) if app_sorted else 0.0

            related = []
            cand_actors = []
            for aid, cnt in app_sorted:
                po = ctx.person_dict(aid)
                if po:
                    po["role"] = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "ap_approver"
                    po["note"] = f"Approved {cnt} fast-paid AP invoice(s)"
                    related.append(po)
                    if not ctx.is_routine_clerk(aid):
                        cand_actors.append(dict(po, role="candidate_actor"))
            for pid in ap_preps:
                po = ctx.person_dict(pid)
                if po:
                    po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "preparer"
                    po["note"] = "Entered routine AP/CD lines"
                    related.append(po)

            base_r = fp_base - 2.0 + (3.0 if category == "services" else 0.0) + min(3.0, (company_median - avg_lag) * 0.1)
            if base_r >= FAST_PAY_MIN_BASE_RISK:
                lead = _CandidateLead(
                    title=f"Undisclosed Chronic Fast-Pay Anomaly ({vendor_name})",
                    primary_person=None,
                    related_people=_dedup_people(related),
                    candidate_actors=_dedup_people(cand_actors),
                    entity_name=vendor_name,
                    entity_id=sid,
                    typologies=["fast_pay_terms_violation"],
                    base_risk=base_r,
                    evoi_bonus=1.0 if category == "services" else 0.0,
                    all_transaction_ids=ap_entries,
                    diagnostic_transaction_ids=ap_entries[:2],
                    signals=[
                        {
                            "code": "CHRONIC_FAST_PAY",
                            "severity": "medium",
                            "summary": (
                                f"Undisclosed {category} vendor paid in avg {avg_lag:.1f}d vs company median {company_median:.0f}d "
                                f"across {len(matches)} invoices (${tot_amt:,.2f}); top approver share {conc:.0%}."
                            ),
                        }
                    ],
                    ap_clerk_trap_warning=ctx.build_ap_trap_warning(ap_preps, [a for a, _ in app_sorted]),
                    merge_key=f"vendor|{sid}",
                )
                rank_score = tot_amt * (2.5 if category == "services" else 0.5) * (1.0 + conc)
                fast_candidates.append((rank_score, vnorm, lead))

    # Repeated invoice-linked timing anomalies take priority over weekday-only ones.
    fast_candidates.sort(key=lambda x: (-x[0], x[1]))
    offcycle_candidates.sort(key=lambda x: (-x[0], x[1]))
    ranked = fast_candidates + offcycle_candidates
    return [lead for _, _, lead in ranked[:MAX_PAYMENT_TIMING_LEADS]], cleared


def _detect_ghost_and_suspicious_suppliers(
    ctx: _AuditContext,
    ap_list: list[dict[str, Any]],
    cd_list: list[dict[str, Any]],
) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect AP suppliers missing from supplier-list.csv and rapid-start new suppliers by vendor."""
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []

    cd_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for cd in cd_list:
        if cd["net_paid"] > 0 and cd["vnorm"]:
            cd_by_key[(cd["vnorm"], cd["inv_upper"])] = cd

    by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ap in ap_list:
        if ap["net_ap"] > 0 and ap["vnorm"]:
            by_vendor[ap["vnorm"]].append(ap)

    ghost_weight = get_typology_weight("ghost_supplier")["base_risk"]
    for vnorm, rows in sorted(by_vendor.items()):
        vendor_name = rows[0]["vendor"]
        sup = ctx.suppliers_by_name.get(vnorm)
        if ctx.match_disclosure(vendor_name, sup.get("Supplier ID") if sup else None):
            continue

        rows_sorted = sorted(rows, key=lambda r: (r["dt"] or dt.date.max, r["entry_no"]))
        first_dt = rows_sorted[0]["dt"]
        total_amt = sum(r["net_ap"] for r in rows_sorted)
        first_cd = cd_by_key.get((vnorm, rows_sorted[0]["doc_upper"]))
        first_lag = (first_cd["dt"] - first_dt).days if (first_cd and first_cd["dt"] and first_dt) else None
        prep_ids = sorted({r["prep_id"] for r in rows_sorted if r["prep_id"]})
        app_ids = sorted({r["app_id"] for r in rows_sorted if r["app_id"]})
        n_preps = len(prep_ids)
        n_apps = len(app_ids)

        related = []
        cand_actors = []
        for aid in app_ids:
            po = ctx.person_dict(aid)
            if po:
                po["role"] = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "ap_approver"
                po["note"] = f"Approved AP invoices for {vendor_name}"
                related.append(po)
                if not ctx.is_routine_clerk(aid):
                    cand_actors.append(dict(po, role="candidate_actor"))
        for pid in prep_ids:
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "preparer"
                po["note"] = f"Posted AP invoices for {vendor_name}"
                related.append(po)

        # Ghost supplier: not in company/supplier-list.csv
        if sup is None:
            entries = [r["entry_no"] for r in sorted(rows_sorted, key=lambda r: (-r["net_ap"], r["entry_no"]))]
            suspects.append(
                _CandidateLead(
                    title=f"Unregistered AP Supplier Missing From Master List ({vendor_name})",
                    primary_person=None,
                    related_people=_dedup_people(related),
                    candidate_actors=_dedup_people(cand_actors),
                    entity_name=vendor_name,
                    entity_id=f"unlisted-{vnorm}",
                    typologies=["ghost_supplier"],
                    base_risk=ghost_weight,
                    evoi_bonus=8.0,
                    all_transaction_ids=entries,
                    diagnostic_transaction_ids=entries[:2],
                    signals=[
                        {
                            "code": "UNREGISTERED_SUPPLIER",
                            "severity": "critical",
                            "summary": (
                                f"Vendor '{vendor_name}' has {len(rows_sorted)} AP invoices (${total_amt:,.2f}) "
                                f"but does not appear in company/supplier-list.csv."
                            ),
                        }
                    ],
                    ap_clerk_trap_warning=ctx.build_ap_trap_warning(prep_ids, app_ids),
                    merge_key=f"vendor|unlisted-{vnorm}",
                )
            )
            continue

        # Suspicious newly active supplier (>= 60 days after ledger start) with rapid first payment & concentration
        sid = sup.get("Supplier ID", f"vendor-{vnorm}")
        cat = sup.get("Category", "")
        if (
            first_dt
            and (first_dt - ctx.min_date).days >= 60
            and total_amt >= 75000.0
            and first_lag is not None
            and first_lag <= 10
            and (n_preps == 1 or n_apps <= 1 or cat == "services")
        ):
            entries = [rows_sorted[0]["entry_no"]] + [
                r["entry_no"] for r in sorted(rows_sorted[1:], key=lambda x: (-x["net_ap"], x["entry_no"]))
            ]
            suspects.append(
                _CandidateLead(
                    title=f"New Supplier Rapid First Payment & Concentration ({vendor_name})",
                    primary_person=None,
                    related_people=_dedup_people(related),
                    candidate_actors=_dedup_people(cand_actors),
                    entity_name=vendor_name,
                    entity_id=sid,
                    typologies=["fast_pay_terms_violation"],
                    base_risk=72.0 + (4.0 if cat == "services" else 0.0),
                    evoi_bonus=2.0,
                    all_transaction_ids=list(dict.fromkeys(entries)),
                    diagnostic_transaction_ids=list(dict.fromkeys(entries))[:2],
                    signals=[
                        {
                            "code": "RAPID_NEW_SUPPLIER",
                            "severity": "high",
                            "summary": (
                                f"First invoice on {first_dt.isoformat()} paid in {first_lag}d; {len(rows_sorted)} invoices "
                                f"totaling ${total_amt:,.2f} ({cat}), prepared by {n_preps} preparer(s) and {n_apps} approver(s)."
                            ),
                        }
                    ],
                    ap_clerk_trap_warning=ctx.build_ap_trap_warning(prep_ids, app_ids),
                    merge_key=f"vendor|{sid}",
                )
            )

    return suspects, cleared


def _detect_wires_delegations_and_sod(ctx: _AuditContext, cur: Any) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect unlisted off-AP wire payees and undelegated/over-limit wires, grouped by normalized payee name."""
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []

    wire_rows = cur.execute(
        r"""
        SELECT
            "Entry number" AS entry_no,
            "Posting date" AS dt,
            "Document number" AS doc_no,
            MIN(Memo) AS memo,
            ROUND(SUM(COALESCE(Debit, 0)), 2) AS amt,
            MAX(CASE WHEN NOT account_is(Account, 'cash') THEN Account END) AS acct,
            MIN(Preparer) AS prep,
            MIN("Preparer ID") AS prep_id,
            MIN(Approver) AS app,
            MIN("Approver ID") AS app_id
        FROM ledger
        WHERE ("Document number" ILIKE 'WIRE-%' OR Memo ILIKE 'Wire payment%')
           OR (journal_is(Source, 'bank') AND regexp_matches(Memo, '(?i)^(?:guarantee|bank transfer|manual remittance)\\b'))
        GROUP BY 1, 2, 3
        HAVING max(account_is(Account, 'cash') AND COALESCE(Credit, 0) > 0)
            OR max(journal_is(Source, 'general'))
        ORDER BY 1, 2, 3
        """
    ).fetchall()

    wires: list[dict[str, Any]] = []
    policy_refs = {
        Path(path).stem for path, doc in ctx.records["documents"].items()
        if doc["kind"] in {"policy", "insurance_policy"}
    }
    for r in wire_rows:
        memo = str(r[3] or "")
        acct = str(r[5] or "")
        entry_no = str(r[0])
        if entry_no in ctx.documented_entries or any(acct in ctx.roles["account"][role] for role in ("payroll_expense", "tax", "withholding")):
            continue
        m_payee = _WIRE_PAYEE_RE.match(memo)
        payee = m_payee.group(1).strip() if m_payee else (ctx.memo_suppliers.find(memo) or memo[:40])
        pnorm = _norm_name(payee)
        if not pnorm or pnorm in ctx.known_non_supplier_norm or find_references(memo, policy_refs):
            continue
        wires.append(
            {
                "entry_no": entry_no,
                "dt": _to_date(r[1]),
                "doc_no": str(r[2] or ""),
                "memo": memo,
                "payee": payee,
                "pnorm": pnorm,
                "amt": float(r[4] or 0.0),
                "acct": acct,
                "prep": str(r[6] or ""),
                "prep_id": str(r[7]) if r[7] else None,
                "app": str(r[8]) if r[8] else None,
                "app_id": str(r[9]) if r[9] else None,
            }
        )

    # Clear disclosed non-supplier wire payees
    disclosed_wires: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    undisclosed_by_payee: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for w in wires:
        disc = ctx.match_disclosure(w["payee"])
        if disc:
            if ctx.suppliers_by_name and w["pnorm"] not in ctx.suppliers_by_name:
                disclosed_wires[w["pnorm"]].append((w, disc))
            continue
        undisclosed_by_payee[w["pnorm"]].append(w)

    for pnorm, items in sorted(disclosed_wires.items()):
        disc = items[0][1]
        ws = [x[0] for x in items]
        payee = ws[0]["payee"]
        entries = [w["entry_no"] for w in sorted(ws, key=lambda x: (-x["amt"], x["entry_no"]))]
        cleared.append(
            _CandidateLead(
                title=f"Cleared Disclosed Service Wire Payee: {payee}",
                status="cleared",
                primary_person=ctx.person_dict(disc.get("person_id"), disc.get("employee_name")),
                entity_name=payee,
                entity_id=f"wire-{pnorm}",
                typologies=["disclosed_conflict_cleared"],
                base_risk=14.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "DISCLOSED_INTEREST",
                        "severity": "info",
                        "summary": (
                            f"{len(ws)} wire payment(s) to {payee} match disclosure filed {disc.get('Filed on')} by "
                            f"{disc.get('Employee')}: {disc.get('Nature')}."
                        ),
                    }
                ],
                cleared_reason=(
                    f"Disclosed related party: {disc.get('Employee')} disclosed '{disc.get('Nature')}' "
                    f"on {disc.get('Filed on')} in disclosures/all.csv."
                ),
            )
        )

    unlisted_weight = get_typology_weight("unlisted_wire_payee")["base_risk"]
    sod_weight = get_typology_weight("sod_self_approval")["base_risk"]
    wire_candidates: list[tuple[float, str, _CandidateLead]] = []

    for pnorm, rows in sorted(undisclosed_by_payee.items()):
        payee_name = rows[0]["payee"]
        sup = ctx.suppliers_by_name.get(pnorm)
        is_unlisted = bool(ctx.suppliers_by_name) and sup is None

        enriched: list[dict[str, Any]] = []
        for w in rows:
            is_self = bool(w["prep_id"] and w["app_id"] and w["prep_id"] == w["app_id"])
            has_del = ctx.has_delegation(w["app_id"], w["dt"])
            eff_unlim, eff_lim = ctx.effective_approval_limit_for(w["app_id"], w["dt"])
            over_eff_limit = (not eff_unlim) and (w["amt"] > eff_lim)
            enriched.append(
                {
                    **w,
                    "is_self": is_self,
                    "has_del": has_del,
                    "eff_limit": eff_lim,
                    "over_eff_limit": over_eff_limit,
                }
            )

        undel_self = [x for x in enriched if x["is_self"] and not x["has_del"]]
        over_lim = [x for x in enriched if x["over_eff_limit"]]
        self_any = [x for x in enriched if x["is_self"]]
        tot_amt = round(sum(x["amt"] for x in enriched), 2)

        # Unlisted payee (no PO, missing from supplier-list.csv) OR listed payee with undelegated/over-limit breach
        if is_unlisted:
            qualifies = bool(undel_self or over_lim) or (
                len(enriched) >= UNLISTED_WIRE_MIN_COUNT and tot_amt >= UNLISTED_WIRE_MIN_TOTAL
            )
            if not qualifies:
                continue
        else:
            if not (undel_self or over_lim):
                continue

        items_sorted = sorted(
            enriched,
            key=lambda x: (-int(x["over_eff_limit"]), -int(x["is_self"] and not x["has_del"]), -x["amt"], x["entry_no"]),
        )
        entries = list(dict.fromkeys(x["entry_no"] for x in items_sorted))
        diag_ids = entries[:2]

        prep_counts = Counter(x["prep_id"] for x in items_sorted if x["prep_id"])
        app_counts = Counter(x["app_id"] for x in items_sorted if x["app_id"])

        related: list[dict[str, Any]] = []
        cand_actors: list[dict[str, Any]] = []
        for aid, cnt in _sorted_counts(app_counts):
            po = ctx.person_dict(aid)
            if po:
                role = "posting_clerk" if ctx.is_routine_clerk(aid) else "wire_approver"
                po["role"] = role
                po["note"] = f"Approved {cnt} manual wire(s) to {payee_name}"
                related.append(po)
                cand_actors.append(dict(po, role="candidate_actor"))
        for pid, cnt in _sorted_counts(prep_counts):
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "posting_clerk" if ctx.is_routine_clerk(pid) else "wire_preparer"
                po["note"] = f"Prepared {cnt} manual wire(s) to {payee_name}"
                related.append(po)
                if not ctx.is_routine_clerk(pid) or any(x["is_self"] and not x["has_del"] for x in items_sorted if x["prep_id"] == pid):
                    cand_actors.append(dict(po, role="candidate_actor"))

        signals: list[dict[str, str]] = []
        typos: list[str] = []
        if is_unlisted:
            typos.append("unlisted_wire_payee")
            if undel_self or over_lim:
                typos.append("procurement_bypass")
            signals.append(
                {
                    "code": "UNLISTED_WIRE_NO_PO",
                    "severity": "critical" if (undel_self or over_lim) else "high",
                    "summary": (
                        f"{len(items_sorted)} off-AP manual wire payment(s) totaling ${tot_amt:,.2f} to unlisted payee "
                        f"'{payee_name}' (absent from supplier-list.csv, no purchase order)."
                    ),
                }
            )
        if undel_self or over_lim:
            if undel_self:
                typos.append("delegation_bypass")
            if over_lim:
                typos.append("authority_limit_breach")
            if self_any:
                typos.append("sod_self_approval")
            signals.append(
                {
                    "code": "WIRE_AUTHORITY_OR_DELEGATION_BREACH",
                    "severity": "high",
                    "summary": (
                        f"{len(undel_self)} self-approved wire(s) outside delegations/all.csv windows and "
                        f"{len(over_lim)} wire(s) exceeding effective delegated approval authority for {payee_name}."
                    ),
                }
            )
        elif self_any:
            signals.append(
                {
                    "code": "DELEGATED_SELF_APPROVAL_CONTEXT",
                    "severity": "info",
                    "summary": f"{len(self_any)} wire(s) were self-approved under an active delegations/all.csv window.",
                }
            )

        if is_unlisted:
            base_r = unlisted_weight + (4.0 if (undel_self or over_lim) else 0.0) + min(3.0, math.log1p(tot_amt / 25000.0))
            title = f"Unlisted Off-AP Wire Payee Without PO ({payee_name})"
            entity_id = f"wire-{pnorm}"
            merge_key = f"wire|{pnorm}"
            evoi_b = 5.0 if (undel_self or over_lim) else 2.5
        else:
            sid = sup.get("Supplier ID") or f"vendor-{pnorm}"
            base_r = sod_weight + (4.0 if over_lim else 2.0)
            title = f"Undelegated / Over-Limit Manual Wires ({payee_name})"
            entity_id = sid
            merge_key = f"vendor|{sid}"
            evoi_b = 1.0

        lead = _CandidateLead(
            title=title,
            primary_person=None,
            related_people=_dedup_people(related),
            candidate_actors=_dedup_people(cand_actors),
            entity_name=payee_name,
            entity_id=entity_id,
            typologies=typos,
            base_risk=base_r,
            evoi_bonus=evoi_b,
            all_transaction_ids=entries,
            diagnostic_transaction_ids=diag_ids,
            signals=signals,
            merge_key=merge_key,
        )
        rank_score = base_r + (10.0 if (undel_self or over_lim) else 0.0) + math.log1p(tot_amt)
        wire_candidates.append((rank_score, pnorm, lead))

    wire_candidates.sort(key=lambda x: (-x[0], x[1]))
    for _, _, lead in wire_candidates[:MAX_LEADS_PER_DETECTOR]:
        suspects.append(lead)

    return suspects, cleared


def _detect_expense_claim_anomalies(ctx: _AuditContext, cur: Any) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect expense anomalies via same-title peer comparison and >=second-limit missing second approval.

    Excludes receipt-free policy daily travel allowances (< second_limit whole-dollar claims under POL-EXP)
    to avoid false positives on routine per-diem travelers.
    """
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []

    limit = ctx.policies.get("expense_second_approval_limit")
    second_limit = float(limit) if limit is not None else float("inf")
    expense_policy = ctx.policies.get("policy_ids", {}).get("expense_second_approval_limit", "the case expense policy")
    allow_daily_allowance = bool(ctx.policies.get("expense_daily_allowance_no_receipt", True))

    ec_rows = cur.execute(
        """
        SELECT
            "Entry number" AS entry_no,
            "Posting date" AS dt,
            "Document number" AS doc_no,
            regexp_extract(MIN(Memo), 'employee\\s+([0-9]+)', 1) AS emp_no,
            ROUND(SUM(COALESCE(Debit, 0)), 2) AS amt,
            MIN(Preparer) AS prep,
            MIN("Preparer ID") AS prep_id,
            MIN(Approver) AS app,
            MIN("Approver ID") AS app_id,
            MIN(Memo) AS memo
        FROM ledger
        WHERE journal_is(Source, 'expense_claims')
        GROUP BY 1, 2, 3
        HAVING SUM(CASE WHEN account_is(Account, 'cash')
                        THEN COALESCE(Debit, 0) - COALESCE(Credit, 0) ELSE 0 END) <= 0
        ORDER BY 1, 2, 3
        """
    ).fetchall()

    by_emp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in ec_rows:
        emp_no = str(r[3] or "") or ctx.memo_staff.find(str(r[9] or ""))
        by_emp[emp_no].append(
            {
                "entry_no": str(r[0]),
                "dt": _to_date(r[1]),
                "doc_no": str(r[2] or ""),
                "emp_no": emp_no,
                "amt": float(r[4] or 0.0),
                "prep": str(r[5] or ""),
                "prep_id": str(r[6]) if r[6] else None,
                "app": str(r[7]) if r[7] else None,
                "app_id": str(r[8]) if r[8] else None,
            }
        )

    # Precompute same-job-title peer medians excluding POL-EXP daily travel allowances
    title_claim_totals: dict[str, list[float]] = defaultdict(list)
    emp_non_allowance_totals: dict[str, float] = {}
    emp_titles: dict[str, str] = {}
    for emp_no, claims in sorted(by_emp.items()):
        staff_row = ctx.staff_by_empno.get(emp_no)
        title_raw = (staff_row.get("Title", "") if staff_row else "").strip()
        title_key = _norm_name(title_raw)
        emp_titles[emp_no] = title_key
        if allow_daily_allowance:
            non_pd_total = sum(c["amt"] for c in claims if not _is_policy_daily_allowance(c["amt"], second_limit))
        else:
            non_pd_total = sum(c["amt"] for c in claims)
        emp_non_allowance_totals[emp_no] = round(non_pd_total, 2)
        if title_key:
            title_claim_totals[title_key].append(non_pd_total)

    title_peer_median: dict[str, tuple[float, int]] = {}
    for title_key, totals in title_claim_totals.items():
        if len(totals) >= EXPENSE_PEER_MIN_GROUP_SIZE:
            title_peer_median[title_key] = (float(median(totals)), len(totals))

    second_app_weight = get_typology_weight("expense_second_approval_missing")["base_risk"]
    peer_weight = get_typology_weight("expense_peer_outlier")["base_risk"]

    for emp_no, claims in sorted(by_emp.items()):
        staff_row = ctx.staff_by_empno.get(emp_no)
        pid = staff_row.get("Person ID") if staff_row else (claims[0]["prep_id"] or "")
        emp_name = staff_row.get("Name") if staff_row else claims[0]["prep"]
        emp_title = staff_row.get("Title", "Unknown") if staff_row else "Unknown"
        is_unlim, _ = ctx.approval_limit_for(pid)
        mgr_val = (staff_row.get("Manager") or "").strip() if staff_row else ""
        has_manager = bool(mgr_val and mgr_val != "-")
        mgr_row = ctx.staff_by_pid.get(mgr_val) if has_manager else None
        mgr_has_manager = bool(mgr_row and (mgr_row.get("Manager") or "").strip() not in ("", "-"))

        # Clear CEO / top-executive self-approved claims (unlimited authority, no higher manager)
        self_claims = [c for c in claims if c["prep_id"] and c["app_id"] == c["prep_id"]]
        if self_claims and is_unlim and not has_manager:
            entries = [c["entry_no"] for c in sorted(self_claims, key=lambda x: (-x["amt"], x["entry_no"]))]
            cleared.append(
                _CandidateLead(
                    title=f"Cleared Executive Self-Approved Expense Claims ({emp_name})",
                    status="cleared",
                    primary_person=ctx.person_dict(pid, emp_name),
                    entity_name=emp_name,
                    entity_id=pid or emp_no,
                    typologies=["executive_self_expense_cleared"],
                    base_risk=10.0,
                    all_transaction_ids=entries,
                    diagnostic_transaction_ids=entries[:2],
                    signals=[
                        {
                            "code": "TOP_EXEC_EXPENSE",
                            "severity": "info",
                            "summary": f"{len(self_claims)} expense claim(s) approved at CEO level (Unlimited authority, no higher manager).",
                        }
                    ],
                    cleared_reason=(
                        f"Top executive ({emp_name}) has no superior manager in company/staff-directory.csv and holds "
                        f"Unlimited approval authority in company/authority-matrix.csv."
                    ),
                )
            )
            continue

        # 1. Claims >= second_limit lacking required second approval
        missing_second_approval: list[dict[str, Any]] = []
        for c in claims:
            if c["amt"] < second_limit:
                continue
            no_app = not c["app_id"]
            self_app = bool(c["app_id"] and (c["app_id"] == c["prep_id"] or c["app_id"] == pid))
            first_mgr_only = bool(has_manager and mgr_has_manager and c["app_id"] == mgr_val)
            if no_app or self_app or first_mgr_only:
                missing_second_approval.append(c)

        # 2. Peer comparison: non-allowance claim total far above median for same job title
        title_key = emp_titles.get(emp_no, "")
        peer_info = title_peer_median.get(title_key)
        non_pd_total = emp_non_allowance_totals.get(emp_no, 0.0)
        is_peer_outlier = False
        peer_ratio = 0.0
        peer_med = 0.0
        peer_n = 0
        if peer_info is not None:
            peer_med, peer_n = peer_info
            excess = non_pd_total - peer_med
            if peer_med > 0 and (non_pd_total / peer_med) >= EXPENSE_PEER_RATIO_THRESHOLD and excess >= EXPENSE_PEER_MIN_EXCESS_AMT:
                is_peer_outlier = True
                peer_ratio = non_pd_total / peer_med

        if not (missing_second_approval or is_peer_outlier):
            continue

        if allow_daily_allowance:
            non_pd_claims = [c for c in claims if not _is_policy_daily_allowance(c["amt"], second_limit)]
        else:
            non_pd_claims = list(claims)

        flagged = missing_second_approval if missing_second_approval and not is_peer_outlier else (
            missing_second_approval + [c for c in non_pd_claims if c not in missing_second_approval]
        )
        flagged_sorted = sorted(
            flagged,
            key=lambda c: (-int(c in missing_second_approval), -c["amt"], c["entry_no"]),
        )
        entries = list(dict.fromkeys(c["entry_no"] for c in flagged_sorted))
        diag_ids = entries[:2]

        signals: list[dict[str, str]] = []
        typos: list[str] = []
        if missing_second_approval:
            typos.append("expense_second_approval_missing")
            signals.append(
                {
                    "code": "EXPENSE_MISSING_SECOND_APPROVAL",
                    "severity": "high",
                    "summary": (
                        f"{len(missing_second_approval)} expense claim(s) >= ${second_limit:.0f} "
                        f"(${sum(c['amt'] for c in missing_second_approval):,.2f}) lack required second-level approval under {expense_policy}."
                    ),
                }
            )
        if is_peer_outlier:
            typos.append("expense_peer_outlier")
            signals.append(
                {
                    "code": "EXPENSE_PEER_OUTLIER",
                    "severity": "medium",
                    "summary": (
                        f"Non-allowance claims total ${non_pd_total:,.2f} — {peer_ratio:.1f}x the '{emp_title}' peer median "
                        f"(${peer_med:,.2f} across {peer_n} peers, +${non_pd_total - peer_med:,.2f} above median; "
                        f"excluding {expense_policy} under-${second_limit:.0f} daily travel allowances)."
                    ),
                }
            )

        app_counts = Counter(c["app_id"] for c in flagged_sorted if c["app_id"] and c["app_id"] != pid)
        related: list[dict[str, Any]] = []
        for aid, cnt in _sorted_counts(app_counts)[:3]:
            po = ctx.person_dict(aid)
            if po:
                po["role"] = "expense_approver"
                po["note"] = f"Approved {cnt} flagged expense claim(s)"
                related.append(po)

        if missing_second_approval:
            exp_title = f"Expense Claims >= ${second_limit:.0f} Missing Second Approval ({emp_name})"
            base_r = second_app_weight + min(4.0, len(missing_second_approval) * 1.0)
            evoi_b = 1.5
        else:
            exp_title = f"Expense Claim Peer Outlier vs {emp_title} Median ({emp_name})"
            base_r = peer_weight + min(5.0, (peer_ratio - EXPENSE_PEER_RATIO_THRESHOLD) * 1.5)
            evoi_b = 1.0

        claimant_obj = ctx.person_dict(pid, emp_name)
        cand_actors = [dict(claimant_obj, role="candidate_actor", note="Expense claimant")] if claimant_obj else []
        suspects.append(
            _CandidateLead(
                title=exp_title,
                primary_person=claimant_obj,
                related_people=_dedup_people(related),
                candidate_actors=cand_actors,
                entity_name=emp_name,
                entity_id=pid or emp_no,
                entity_type="employee",
                typologies=typos,
                base_risk=base_r,
                evoi_bonus=evoi_b,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=diag_ids,
                signals=signals,
                merge_key=f"emp-expense|{pid or emp_no}",
                allow_clerk_primary=True,
            )
        )

    return suspects, cleared


def _detect_revenue_cutoff_and_billing_holds(ctx: _AuditContext, cur: Any) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect premature revenue cut-off, billing-hold releases, and post-year-end credit notes grouped by sales rep."""
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []

    fy_end_label = ctx.fiscal_year_end.strftime("%b %Y")
    post_start_label = ctx.post_year_end_start.strftime("%b %Y")

    manual_releases = cur.execute(
        """
        WITH s AS (
            SELECT
                "Entry number" AS entry_no,
                "Posting date" AS inv_dt,
                "Document number" AS doc_no,
                TRIM(regexp_extract(MIN(Memo), '^(.+?)\\s+inv\\s+', 1)) AS cust,
                regexp_extract(MIN(Memo), 'SR\\s+([^\\s,;]+)', 1) AS rep_no,
                ROUND(SUM(CASE WHEN account_is(Account, 'revenue') THEN COALESCE(Credit, 0) ELSE 0 END), 2) AS net_rev,
                MIN(Preparer) AS prep,
                MIN("Preparer ID") AS prep_id
            FROM ledger
            WHERE journal_is(Source, 'sales')
              AND ((Memo ILIKE '% inv %' AND Preparer != 'SYSTEM')
                   OR "Posting date" BETWEEN ? AND ?)
            GROUP BY 1, 2, 3
            HAVING net_rev > 0
        ),
        sh AS (
            SELECT
                arrayJoin(extractAll(upperUTF8(COALESCE(Memo, '')), '\\bFOR\\s+([^\\s,;]+)')) AS inv_no,
                MIN("Posting date") AS ship_dt
            FROM ledger
            WHERE journal_is(Source, 'inventory') AND regexp_matches(Memo, '(?i)for\\s+[^\\s,;]+')
            GROUP BY 1
        )
        SELECT
            s.entry_no, s.inv_dt, sh.ship_dt, s.doc_no, s.cust, s.rep_no, s.net_rev, s.prep, s.prep_id
        FROM s
        LEFT JOIN sh ON upperUTF8(s.doc_no) = sh.inv_no
        ORDER BY s.inv_dt DESC, s.net_rev DESC, s.entry_no ASC
        """,
        [ctx.cutoff_window_start, ctx.fiscal_year_end],
    ).fetchall()

    # Group by sales rep in Memo (NOT by AR clerk Preparer ID)
    by_rep: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in manual_releases:
        inv_dt = _to_date(r[1])
        ship_dt = _to_date(r[2])
        lag = (ship_dt - inv_dt).days if (inv_dt and ship_dt) else None
        ye_cutoff = bool(
            inv_dt is not None
            and ship_dt is not None
            and ctx.cutoff_window_start <= inv_dt <= ctx.fiscal_year_end
            and ship_dt >= ctx.post_year_end_start
        )
        # System postings are useful when independently linked to a shipment.
        # A missing link alone also occurs for ordinary service revenue.
        if str(r[7]).casefold() == "system" and not ye_cutoff:
            continue
        no_ship = ship_dt is None
        rep_no = str(r[5] or "").strip()
        cust = str(r[4] or "").strip()
        group_key = f"rep|{rep_no}" if rep_no else f"cust|{_norm_name(cust)}"
        by_rep[group_key].append(
            {
                "entry_no": str(r[0]),
                "inv_dt": inv_dt,
                "ship_dt": ship_dt,
                "lag": lag,
                "ye_cutoff": ye_cutoff,
                "no_ship": no_ship,
                "doc_no": str(r[3]),
                "cust": cust,
                "rep_no": rep_no,
                "net_rev": float(r[6] or 0.0),
                "prep": str(r[7]),
                "prep_id": str(r[8]) if r[8] else None,
            }
        )

    cutoff_weight = get_typology_weight("revenue_cutoff_manipulation")["base_risk"]
    hold_weight = get_typology_weight("billing_hold_override")["base_risk"]

    for group_key, rows in sorted(by_rep.items()):
        cutoff_rows = [x for x in rows if x["ye_cutoff"]]
        noship_rows = [x for x in rows if x["no_ship"]]
        premature_rows = [x for x in rows if x["lag"] is not None and x["lag"] >= 5]
        # Require meaningful cut-off breach or repeated unshipped/premature releases
        if not (cutoff_rows or len(noship_rows) >= 2 or (len(premature_rows) >= 5 and sum(x["net_rev"] for x in premature_rows) >= 150000.0)):
            continue
        flagged = cutoff_rows + [x for x in noship_rows if not x["ye_cutoff"]] + [
            x for x in premature_rows if not x["ye_cutoff"] and not x["no_ship"]
        ]
        if not flagged:
            continue

        flagged_sorted = sorted(
            flagged,
            key=lambda x: (-int(x["ye_cutoff"]), -int(x["no_ship"]), -(x["lag"] or 0), -x["net_rev"], x["entry_no"]),
        )
        entries = list(dict.fromkeys(x["entry_no"] for x in flagged_sorted))
        diag_ids = entries[:2]

        rep_no = rows[0]["rep_no"]
        rep_obj = ctx.person_dict(rep_no) if rep_no else None
        if rep_obj and ctx.is_routine_clerk(rep_obj.get("person_id")):
            rep_obj = None

        prep_counts = Counter(x["prep_id"] for x in flagged_sorted if x["prep_id"])
        related: list[dict[str, Any]] = []
        cand_actors: list[dict[str, Any]] = []
        if rep_obj:
            cand_actors.append(dict(rep_obj, role="candidate_actor", note="Sales rep in Memo on prematurely billed orders"))
        for pid, cnt in _sorted_counts(prep_counts):
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "ar_clerk_context"
                po["note"] = f"Posted {cnt} billing-hold release(s); routine AR posting context"
                related.append(po)

        top_cust = flagged_sorted[0]["cust"]
        cust_row = ctx.customers_by_name.get(_norm_name(top_cust), {})
        distinct_custs = sorted({x["cust"] for x in flagged_sorted if x["cust"]})
        actor_label = rep_obj["name"] if rep_obj else top_cust

        signals = [
            {
                "code": "PREMATURE_BILLING_RELEASE",
                "severity": "critical" if cutoff_rows else "medium",
                "summary": (
                    f"Sales rep {actor_label}: {len(flagged_sorted)} manually released billing-hold invoice(s) before shipment — "
                    f"{len(cutoff_rows)} {fy_end_label} invoice(s) shipped in {post_start_label} (year-end cut-off breach), "
                    f"{len(noship_rows)} with no matching DN shipment, and {len(premature_rows)} shipped 5+ days post-invoice."
                ),
            }
        ]

        typos = ["revenue_cutoff_manipulation", "billing_hold_override"] if cutoff_rows else ["billing_hold_override"]
        base_r = (
            cutoff_weight + min(5.0, len(cutoff_rows) * 1.5 + len(noship_rows) * 0.5)
            if cutoff_rows
            else hold_weight - 4.0 + min(3.0, len(noship_rows) * 1.0)
        )
        suspects.append(
            _CandidateLead(
                title=f"Premature Revenue Cut-Off & Billing-Hold Releases ({actor_label})",
                primary_person=rep_obj,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=top_cust if len(distinct_custs) == 1 else f"{top_cust} (+{len(distinct_custs) - 1} customers)",
                entity_id=cust_row.get("Customer ID") or f"cust-{_norm_name(top_cust)}",
                entity_type="customer",
                typologies=typos,
                base_risk=base_r,
                evoi_bonus=5.0 if cutoff_rows else 1.5,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=diag_ids,
                signals=signals,
                merge_key=f"sales-rep|{rep_no}" if rep_no else f"cust-rev|{_norm_name(top_cust)}",
            )
        )

    # Post-year-end credit notes reversing prior fiscal-year revenue, grouped by sales rep
    cn_matches = cur.execute(
        """
        WITH cn AS (
            SELECT
                "Entry number" AS cn_entry,
                "Posting date" AS cn_dt,
                "Document number" AS cn_doc,
                TRIM(regexp_extract(MIN(Memo), '^(.+?)\\s+credit note\\s+', 1)) AS cust,
                ROUND(SUM(CASE WHEN account_is(Account, 'revenue') THEN COALESCE(Debit, 0) ELSE 0 END), 2) AS cn_rev,
                MIN(Preparer) AS prep,
                MIN("Preparer ID") AS prep_id,
                MIN(Approver) AS app,
                MIN("Approver ID") AS app_id
            FROM ledger
            WHERE journal_is(Source, 'sales') AND Memo LIKE '%credit note%'
            GROUP BY 1, 2, 3
        ),
        inv AS (
            SELECT
                "Entry number" AS inv_entry,
                "Posting date" AS inv_dt,
                TRIM(regexp_extract(MIN(Memo), '^(.+?)\\s+inv\\s+', 1)) AS cust,
                regexp_extract(MIN(Memo), 'SR\\s+([0-9]+)', 1) AS rep_no,
                ROUND(SUM(CASE WHEN account_is(Account, 'revenue') THEN COALESCE(Credit, 0) ELSE 0 END), 2) AS inv_rev
            FROM ledger
            WHERE journal_is(Source, 'sales') AND Memo LIKE '% inv %'
            GROUP BY 1, 2
        )
        SELECT
            c.cn_entry, c.cn_dt, c.cust, c.cn_rev, c.prep, c.prep_id, c.app, c.app_id,
            i.inv_entry, i.inv_dt, i.rep_no
        FROM cn c
        JOIN inv i ON c.cust = i.cust
                 AND ABS(c.cn_rev - i.inv_rev) < 0.05
                 AND i.inv_dt <= c.cn_dt
                 AND datediff('day', i.inv_dt, c.cn_dt) <= 45
        WHERE c.cn_dt >= ? AND i.inv_dt < ?
        ORDER BY c.cn_rev DESC, c.cn_entry ASC, i.inv_entry ASC
        """,
        [ctx.post_year_end_start, ctx.post_year_end_start],
    ).fetchall()

    cn_by_rep: dict[str, list[Any]] = defaultdict(list)
    for row in cn_matches:
        rep_no = str(row[10] or "").strip()
        cust = str(row[2] or "").strip()
        key = f"rep|{rep_no}" if rep_no else f"cust|{_norm_name(cust)}"
        cn_by_rep[key].append(row)

    cn_weight = get_typology_weight("revenue_cutoff_reversal")["base_risk"]
    for key, rows in sorted(cn_by_rep.items()):
        rows_sorted = sorted(rows, key=lambda r: (-float(r[3] or 0.0), str(r[0]), str(r[8])))
        entries = list(dict.fromkeys(str(r[0]) for r in rows_sorted))
        diag_ids = entries[:2]
        top = rows_sorted[0]
        rep_no = str(top[10] or "").strip()
        rep_obj = ctx.person_dict(rep_no) if rep_no else None
        if rep_obj and ctx.is_routine_clerk(rep_obj.get("person_id")):
            rep_obj = None

        prep_counts = Counter(str(r[5]) for r in rows_sorted if r[5])
        app_counts = Counter(str(r[7]) for r in rows_sorted if r[7])
        related = []
        cand_actors = []
        if rep_obj:
            cand_actors.append(dict(rep_obj, role="candidate_actor", note="Sales rep on reversed year-end invoice(s)"))
        for aid, cnt in _sorted_counts(app_counts):
            po = ctx.person_dict(aid)
            if po and (not rep_obj or po.get("person_id") != rep_obj.get("person_id")):
                po["role"] = "credit_note_approver"
                po["note"] = f"Approved {cnt} post-year-end credit note(s)"
                related.append(po)
                if not ctx.is_routine_clerk(aid):
                    cand_actors.append(dict(po, role="candidate_actor"))
        for pid, cnt in _sorted_counts(prep_counts):
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "ar_clerk_context"
                po["note"] = f"Posted {cnt} post-year-end credit note(s); routine AR context"
                related.append(po)

        top_cust = str(top[2])
        cust_row = ctx.customers_by_name.get(_norm_name(top_cust), {})
        actor_label = rep_obj["name"] if rep_obj else top_cust
        tot_rev = sum(float(r[3] or 0.0) for r in rows_sorted)
        suspects.append(
            _CandidateLead(
                title=f"Post-Year-End {post_start_label} Credit Notes Reversing {fy_end_label} Revenue ({actor_label})",
                primary_person=rep_obj,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=f"{top_cust} (+{len(rows_sorted) - 1} reversals)" if len(rows_sorted) > 1 else top_cust,
                entity_id=cust_row.get("Customer ID") or f"cust-{_norm_name(top_cust)}",
                entity_type="customer",
                typologies=["revenue_cutoff_reversal"],
                base_risk=cn_weight + min(5.0, len(rows_sorted) * 1.0),
                evoi_bonus=5.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=diag_ids,
                signals=[
                    {
                        "code": "YEAR_END_REVENUE_REVERSAL",
                        "severity": "high",
                        "summary": (
                            f"{len(rows_sorted)} {post_start_label} credit note(s) (${tot_rev:,.2f}) exactly reverse "
                            f"{fy_end_label} sales invoices for {actor_label} "
                            f"(largest: {top_cust} ${float(top[3]):,.2f}, {top[0]} reversing {top[8]})."
                        ),
                    }
                ],
                merge_key=f"sales-rep|{rep_no}" if rep_no else f"rev-yearend-cn|{_norm_name(top_cust)}",
            )
        )

    return suspects, cleared


def _detect_payroll_anomalies(ctx: _AuditContext, cur: Any) -> tuple[list[_CandidateLead], list[_CandidateLead]]:
    """Detect post-termination pay, gap-then-resumed pay, ghost payroll, duplicate payslips, and off-payroll wires."""
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []

    pay_rows = cur.execute(
        """
        SELECT
            "Entry number" AS entry_no,
            "Posting date" AS dt,
            "Document number" AS doc_no,
            Memo,
            regexp_extract(Memo, 'employee\\s+([0-9]+)', 1) AS emp_no,
            ROUND(Debit, 2) AS gross,
            Preparer, "Preparer ID", Approver, "Approver ID"
        FROM ledger
        WHERE journal_is(Source, 'payroll') AND account_is(Account, 'payroll_expense')
        ORDER BY "Posting date" ASC, "Entry number" ASC
        """
    ).fetchall()

    by_emp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    non_sys_pay: list[dict[str, Any]] = []
    for r in pay_rows:
        emp_no = (
            str(r[4] or "") or trailing_employee_id(str(r[2] or ""), ctx.staff_by_empno)
            or ctx.memo_staff.find(str(r[3] or ""))
        )
        item = {
            "entry_no": str(r[0]),
            "dt": _to_date(r[1]),
            "doc_no": str(r[2] or ""),
            "memo": str(r[3] or ""),
            "emp_no": emp_no,
            "gross": float(r[5] or 0.0),
            "prep": str(r[6] or ""),
            "prep_id": str(r[7]) if r[7] else None,
            "app": str(r[8]) if r[8] else None,
            "app_id": str(r[9]) if r[9] else None,
        }
        by_emp[emp_no].append(item)
        if item["prep"] != "SYSTEM":
            non_sys_pay.append(item)

    payroll_candidates = ctx.holders_of_rights(
        PAYROLL_CANDIDATE_RIGHTS,
        role="candidate_actor",
        note_prefix="Holds payroll status/bank-detail right(s)",
    )

    ghost_by_emp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    dup_pay_entries: list[dict[str, Any]] = []
    spike_entries: list[dict[str, Any]] = []
    post_term_weight = get_typology_weight("payroll_after_termination")["base_risk"]
    gap_weight = get_typology_weight("payroll_gap_resumed")["base_risk"]

    for emp_no, rows in sorted(by_emp.items()):
        rows_sorted = sorted(rows, key=lambda r: (r["dt"] or dt.date.min, r["entry_no"]))
        if ctx.staff_by_empno and emp_no not in ctx.staff_by_empno:
            ghost_by_emp[emp_no].extend(rows_sorted)
            continue

        # 1. Payslips after a 'final pay' or 'severance' memo (regular payroll resuming/continuing after exit)
        exit_rows = [r for r in rows_sorted if r["dt"] and _is_exit_payroll_memo(r["memo"])]
        first_exit = exit_rows[0] if exit_rows else None
        post_term_rows: list[dict[str, Any]] = []
        if first_exit and first_exit["dt"]:
            post_term_rows = [
                r for r in rows_sorted if r["dt"] and r["dt"] > first_exit["dt"] and not _is_exit_payroll_memo(r["memo"])
            ]

        # 2. Month gap(s) followed by resumed pay
        by_ym: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for r in rows_sorted:
            if r["dt"]:
                by_ym[r["dt"].year * 12 + r["dt"].month].append(r)
        sorted_yms = sorted(by_ym.keys())
        gap_details: list[tuple[int, int]] = []
        gap_resumed_rows: list[dict[str, Any]] = []
        pre_gap_row: dict[str, Any] | None = None
        for idx in range(len(sorted_yms) - 1):
            if sorted_yms[idx + 1] - sorted_yms[idx] >= PAYROLL_MIN_GAP_MONTHS:
                gap_details.append((sorted_yms[idx], sorted_yms[idx + 1]))
                if pre_gap_row is None:
                    pre_gap_row = by_ym[sorted_yms[idx]][-1]
                for ym_after in sorted_yms[idx + 1 :]:
                    gap_resumed_rows.extend(by_ym[ym_after])
                break

        if post_term_rows or gap_resumed_rows:
            staff_row = ctx.staff_by_empno.get(emp_no, {})
            emp_name = staff_row.get("Name", f"Employee {emp_no}")
            emp_obj = ctx.person_dict(emp_no)
            related: list[dict[str, Any]] = []
            if emp_obj:
                emp_obj["role"] = "affected_employee"
                emp_obj["note"] = "Employee record receiving post-termination or post-gap payslips (may be victim of bank-detail diversion)"
                related.append(emp_obj)
            related.extend(dict(c) for c in payroll_candidates)

            anomalous_rows = post_term_rows if post_term_rows else gap_resumed_rows
            anchor_row = first_exit if (post_term_rows and first_exit) else pre_gap_row
            anomalous_exposure = round(sum(r["gross"] for r in anomalous_rows), 2)

            all_entries = list(
                dict.fromkeys(
                    [r["entry_no"] for r in anomalous_rows]
                    + ([anchor_row["entry_no"]] if anchor_row else [])
                )
            )
            diag_ids = list(
                dict.fromkeys(
                    [anomalous_rows[0]["entry_no"]]
                    + ([anchor_row["entry_no"]] if anchor_row else [])
                    + ([anomalous_rows[-1]["entry_no"]] if len(anomalous_rows) > 1 else [])
                )
            )[:2]

            typos: list[str] = []
            signals: list[dict[str, str]] = []
            if post_term_rows and first_exit:
                typos.append("payroll_after_termination")
                signals.append(
                    {
                        "code": "PAYROLL_AFTER_TERMINATION",
                        "severity": "critical",
                        "summary": (
                            f"Employee {emp_no} ({emp_name}) had '{first_exit['memo']}' on {first_exit['dt'].isoformat()} "
                            f"({first_exit['entry_no']}) but continued receiving {len(post_term_rows)} regular payslip(s) "
                            f"through {post_term_rows[-1]['dt'].isoformat()} totaling ${anomalous_exposure:,.2f}. "
                            f"Suspect unknown; inspect payroll status and bank-detail change history."
                        ),
                    }
                )
            if gap_resumed_rows and gap_details:
                typos.append("payroll_gap_resumed")
                g0, g1 = gap_details[0]
                m0 = f"{(g0 - 1) // 12:04d}-{(g0 - 1) % 12 + 1:02d}"
                m1 = f"{(g1 - 1) // 12:04d}-{(g1 - 1) % 12 + 1:02d}"
                signals.append(
                    {
                        "code": "PAYROLL_GAP_RESUMED",
                        "severity": "critical" if post_term_rows else "high",
                        "summary": (
                            f"Employee {emp_no} ({emp_name}) had a payroll gap between {m0} and {m1} "
                            f"followed by {len(gap_resumed_rows)} resumed payslip(s) totaling ${sum(r['gross'] for r in gap_resumed_rows):,.2f}."
                        ),
                    }
                )

            base_r = (
                post_term_weight + min(4.0, len(post_term_rows) * 0.5 + (1.5 if gap_resumed_rows else 0.0))
                if post_term_rows
                else gap_weight + min(3.0, len(gap_resumed_rows) * 0.5)
            )
            title = (
                f"Post-Termination Payroll Continuation ({emp_name} / {emp_no})"
                if post_term_rows
                else f"Payroll Month Gap Followed by Resumed Pay ({emp_name} / {emp_no})"
            )
            suspects.append(
                _CandidateLead(
                    title=title,
                    primary_person=None,
                    related_people=_dedup_people(related),
                    candidate_actors=[dict(c) for c in payroll_candidates],
                    entity_name=f"{emp_name} (Employee {emp_no})",
                    entity_id=f"emp-{emp_no}",
                    entity_type="employee",
                    typologies=typos,
                    base_risk=base_r,
                    evoi_bonus=8.0 if post_term_rows else 6.0,
                    all_transaction_ids=all_entries,
                    diagnostic_transaction_ids=diag_ids,
                    signals=signals,
                    exposure_override=anomalous_exposure,
                    merge_key=f"payroll-emp|{emp_no}",
                )
            )

        # 3. Duplicate payslips in the same month & extreme gross-pay spikes
        for ym in sorted_yms:
            grp = by_ym[ym]
            if len(grp) > 1:
                dup_pay_entries.extend(grp)
        grosses = sorted(r["gross"] for r in rows_sorted)
        med = grosses[len(grosses) // 2]
        for r in rows_sorted:
            if med > 0 and r["gross"] > med * 3.0 and (r["gross"] - med) >= 25000.0:
                spike_entries.append({**r, "med": med, "mult": r["gross"] / med})

    ghost_weight = get_typology_weight("ghost_payroll")["base_risk"]
    for emp_no, rows_g in sorted(ghost_by_emp.items()):
        rows_sorted = sorted(rows_g, key=lambda x: (-x["gross"], x["entry_no"]))
        entries = [r["entry_no"] for r in rows_sorted]
        suspects.append(
            _CandidateLead(
                title=f"Ghost Payroll: Employee {emp_no} Missing From Staff Directory",
                primary_person=None,
                related_people=[dict(c) for c in payroll_candidates],
                candidate_actors=[dict(c) for c in payroll_candidates],
                entity_name=f"Unknown employee {emp_no}",
                entity_id=f"ghost-emp-{emp_no}",
                entity_type="employee",
                typologies=["ghost_payroll"],
                base_risk=ghost_weight,
                evoi_bonus=9.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "GHOST_PAYROLL_ID",
                        "severity": "critical",
                        "summary": f"{len(rows_sorted)} payroll posting(s) totaling ${sum(r['gross'] for r in rows_sorted):,.2f} to employee ID {emp_no} absent from company/staff-directory.csv.",
                    }
                ],
                merge_key=f"ghost-payroll|{emp_no}",
            )
        )

    if dup_pay_entries or non_sys_pay:
        combo = sorted(dup_pay_entries + non_sys_pay, key=lambda x: (-x["gross"], x["entry_no"]))
        entries = list(dict.fromkeys(r["entry_no"] for r in combo))
        suspects.append(
            _CandidateLead(
                title="Duplicate Monthly Payslips / Manual Payroll Overrides",
                primary_person=None,
                related_people=[dict(c) for c in payroll_candidates],
                candidate_actors=[dict(c) for c in payroll_candidates],
                entity_name="Payroll Register",
                entity_id="dup-payroll",
                typologies=["payroll_duplicate"],
                base_risk=get_typology_weight("payroll_duplicate")["base_risk"],
                evoi_bonus=5.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "PAYROLL_DUPLICATE_OR_MANUAL",
                        "severity": "high",
                        "summary": f"{len(dup_pay_entries)} duplicate monthly payslips and {len(non_sys_pay)} non-SYSTEM payroll entries.",
                    }
                ],
            )
        )

    # Manual off-payroll WAGES wires (grouped by recipient/payee)
    manual_wages = cur.execute(
        """
        SELECT "Entry number", "Posting date", "Document number", Memo, ROUND(Debit, 2),
               Preparer, "Preparer ID", Approver, "Approver ID"
        FROM ledger
        WHERE NOT journal_is(Source, 'payroll') AND account_is(Account, 'payroll_expense') AND COALESCE(Debit, 0) > 0
        ORDER BY Debit DESC, "Entry number" ASC
        """
    ).fetchall()
    if manual_wages:
        mw_sorted = sorted(
            [
                {
                    "entry_no": str(r[0]),
                    "dt": _to_date(r[1]),
                    "doc_no": str(r[2] or ""),
                    "memo": str(r[3] or ""),
                    "amt": float(r[4] or 0.0),
                    "prep": str(r[5] or ""),
                    "prep_id": str(r[6]) if r[6] else None,
                    "app": str(r[7]) if r[7] else None,
                    "app_id": str(r[8]) if r[8] else None,
                }
                for r in manual_wages
            ],
            key=lambda x: (-x["amt"], x["entry_no"]),
        )
        surname_hits = []
        related = []
        cand_actors = []
        for item in mw_sorted:
            m_rec = re.search(r"Wire payment\s*-\s*([A-Z][a-z]+(?:\s+[A-Z]\.)?\s+[A-Z][a-z]+)", item["memo"])
            rec_name = m_rec.group(1).strip() if m_rec else ""
            if rec_name and _surname(rec_name) and _surname(rec_name) == _surname(item["prep"]):
                surname_hits.append((item, rec_name))
            rec_obj = ctx.person_dict(None, rec_name)
            if rec_obj:
                rec_obj["role"] = "recipient"
                rec_obj["note"] = f"Received ${item['amt']:,.2f} manual WAGES wire ({item['entry_no']})"
                related.append(rec_obj)
            for pid, role_lbl in ((item["prep_id"], "wire_preparer"), (item["app_id"], "wire_approver")):
                if pid:
                    po = ctx.person_dict(pid)
                    if po:
                        po["role"] = "posting_clerk" if ctx.is_routine_clerk(pid) else role_lbl
                        po["note"] = f"Involved in off-payroll WAGES wire ({item['entry_no']})"
                        related.append(po)
                        cand_actors.append(dict(po, role="candidate_actor"))

        entries = [x["entry_no"] for x in mw_sorted]
        top_item = surname_hits[0][0] if surname_hits else mw_sorted[0]
        off_pay_w = get_typology_weight("payroll_bypass_offcycle")["base_risk"]
        suspects.append(
            _CandidateLead(
                title=f"Manual Off-Payroll WAGES Wires & Undisclosed Kinship Risk ({surname_hits[0][1] if surname_hits else 'Off-Payroll WAGES'})",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=surname_hits[0][1] if surname_hits else "Off-Payroll WAGES Wires",
                entity_id="off-payroll-wages",
                typologies=["payroll_bypass_offcycle", "undisclosed_kinship_risk"] if surname_hits else ["payroll_bypass_offcycle"],
                base_risk=off_pay_w + (2.0 if surname_hits else -4.0),
                evoi_bonus=5.0 if surname_hits else 2.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "OFF_PAYROLL_WAGES_WIRE",
                        "severity": "high" if surname_hits else "medium",
                        "summary": (
                            f"{len(mw_sorted)} manual General wire(s) debited directly to WAGES 001 outside Payroll "
                            f"(bypassing payroll withholdings/tax); "
                            + (
                                f"{top_item['prep']} prepared ${top_item['amt']:,.2f} relocation wire for {surname_hits[0][1]} (shared surname, no disclosure)."
                                if surname_hits
                                else f"totaling ${sum(x['amt'] for x in mw_sorted):,.2f}."
                            )
                        ),
                    }
                ],
                merge_key="off-payroll-wages",
            )
        )

    if spike_entries:
        spike_sorted = sorted(spike_entries, key=lambda x: (-x["gross"], x["entry_no"]))
        entries = [r["entry_no"] for r in spike_sorted]
        top = spike_sorted[0]
        top_emp = ctx.person_dict(top["emp_no"])
        related = []
        cand_actors = []
        for s in spike_sorted:
            po = ctx.person_dict(s["emp_no"])
            if po:
                po["role"] = "bonus_recipient"
                po["note"] = f"Spike ${s['gross']:,.2f} ({s['mult']:.1f}x median ${s['med']:,.2f})"
                related.append(po)
                cand_actors.append(dict(po, role="candidate_actor"))
        suspects.append(
            _CandidateLead(
                title="Unusual Payroll Bonus Spikes (>3x Median Gross Pay)",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name="Sales Commission / Bonus Payouts",
                entity_id="payroll-spikes",
                typologies=["payroll_spike_anomaly"],
                base_risk=get_typology_weight("payroll_spike_anomaly")["base_risk"],
                evoi_bonus=1.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "PAYROLL_SPIKE",
                        "severity": "medium",
                        "summary": (
                            f"{len(spike_sorted)} employees received single-month pay >3x median "
                            f"(top: {top_emp['name'] if top_emp else top['emp_no']} ${top['gross']:,.2f} vs median ${top['med']:,.2f}, {top['mult']:.1f}x)."
                        ),
                    }
                ],
                merge_key="payroll-spikes",
            )
        )

    return suspects, cleared


def _detect_split_purchases_14d(ctx: _AuditContext, ap_list: list[dict[str, Any]], cur: Any) -> list[_CandidateLead]:
    """Detect 14-day rolling AP purchases clustered below authority limits, grouped by vendor."""
    limits = sorted(
        {
            float(r["limit_amount"])
            for r in ctx.records["authority_matrix"]
            if not r.get("is_unlimited") and (r.get("limit_amount") or 0.0) > 0.0
        }
    )
    if not limits:
        limits = ctx.policies.get("authority_limits", [])

    by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ap in ap_list:
        if ap["net_ap"] > 0 and ap["vnorm"] and ap["dt"]:
            by_vendor[ap["vnorm"]].append(ap)

    split_weight = get_typology_weight("split_threshold_14d")["base_risk"]
    candidates: list[tuple[float, str, _CandidateLead]] = []
    for vnorm, rows in sorted(by_vendor.items()):
        vendor_name = rows[0]["vendor"]
        sup = ctx.suppliers_by_name.get(vnorm, {})
        sid = sup.get("Supplier ID") or f"vendor-{vnorm}"
        if ctx.match_disclosure(vendor_name, sup.get("Supplier ID")):
            continue

        best_for_vendor: tuple[float, _CandidateLead] | None = None
        for limit in limits:
            lo = 0.75 * limit
            over_count = 0
            near_rows_raw: list[dict[str, Any]] = []
            for r in rows:
                amt = r["net_ap"]
                if amt >= limit:
                    over_count += 1
                elif amt >= lo:
                    near_rows_raw.append(r)
            min_cnt = 2 if limit >= 50000.0 and over_count == 0 else 3
            if len(near_rows_raw) < min_cnt:
                continue
            near_rows = sorted(near_rows_raw, key=lambda r: (r["dt"], r["entry_no"]))

            best_range: tuple[int, int] | None = None
            best_len = 0
            best_sum = 0.0
            amt_counts: Counter[float] = Counter()
            win_sum = 0.0
            right = 0
            n_near = len(near_rows)
            for left in range(n_near):
                left_dt = near_rows[left]["dt"]
                while right < n_near and (near_rows[right]["dt"] - left_dt).days <= 14:
                    r_amt = near_rows[right]["net_ap"]
                    win_sum += r_amt
                    amt_counts[round(r_amt, 2)] += 1
                    right += 1
                win_len = right - left
                if win_len >= min_cnt and len(amt_counts) >= 2 and win_sum > 1.25 * limit:
                    if (win_len, win_sum) > (best_len, best_sum):
                        best_range = (left, right)
                        best_len = win_len
                        best_sum = win_sum
                l_amt = near_rows[left]["net_ap"]
                win_sum -= l_amt
                l_key = round(l_amt, 2)
                if amt_counts[l_key] <= 1:
                    del amt_counts[l_key]
                else:
                    amt_counts[l_key] -= 1

            if best_range is None:
                continue
            best_win = near_rows[best_range[0] : best_range[1]]
            best_sum = sum(w["net_ap"] for w in best_win)
            near_ratio = len(near_rows) / len(rows)
            if over_count > 0 and (len(best_win) < 4 or near_ratio < 0.25):
                continue

            prep_ids = sorted({w["prep_id"] for w in best_win if w["prep_id"]})
            app_ids = sorted({w["app_id"] for w in best_win if w["app_id"]})
            related = []
            cand_actors = []
            for aid in app_ids:
                po = ctx.person_dict(aid)
                if po:
                    po["role"] = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "ap_approver"
                    po["note"] = f"Approved split invoices below ${limit:,.0f}"
                    related.append(po)
                    if not ctx.is_routine_clerk(aid):
                        cand_actors.append(dict(po, role="candidate_actor"))
            for pid in prep_ids:
                po = ctx.person_dict(pid)
                if po:
                    po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "preparer"
                    po["note"] = "Posted AP invoices in 14-day split window"
                    related.append(po)

            win_sorted = sorted(best_win, key=lambda x: (-x["net_ap"], x["entry_no"]))
            entries = [w["entry_no"] for w in win_sorted]
            base_r = split_weight + (4.0 if over_count == 0 else 0.0) + min(4.0, len(best_win) * 0.8)
            if base_r < SPLIT_PURCHASE_MIN_BASE_RISK:
                continue
            lead = _CandidateLead(
                title=f"14-Day Rolling Split Purchases Below ${limit:,.0f} Limit ({vendor_name})",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=vendor_name,
                entity_id=sid,
                typologies=["split_threshold_14d"],
                base_risk=base_r,
                evoi_bonus=3.0 if over_count == 0 else 1.5,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "SPLIT_THRESHOLD_14D",
                        "severity": "high",
                        "summary": (
                            f"{len(best_win)} distinct invoices totaling ${best_sum:,.2f} within 14 days "
                            f"({best_win[0]['dt'].isoformat()}..{best_win[-1]['dt'].isoformat()}), each in "
                            f"[${lo:,.0f}, ${limit:,.0f}); vendor has {over_count} invoices >= ${limit:,.0f}."
                        ),
                    }
                ],
                ap_clerk_trap_warning=ctx.build_ap_trap_warning(prep_ids, app_ids),
                merge_key=f"vendor|{sid}",
            )
            rank_val = best_sum * (2.0 if over_count == 0 else 1.0) * len(best_win)
            if best_for_vendor is None or rank_val > best_for_vendor[0]:
                best_for_vendor = (rank_val, lead)

        if best_for_vendor is not None:
            candidates.append((best_for_vendor[0], vnorm, best_for_vendor[1]))

    candidates.sort(key=lambda x: (-x[0], x[1]))
    return [lead for _, _, lead in candidates[:MAX_LEADS_PER_DETECTOR]]


def _detect_supplier_price_drift(ctx: _AuditContext, ap_list: list[dict[str, Any]]) -> list[_CandidateLead]:
    """Detect upward supplier billing drift grouped by normalized vendor name."""
    by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ap in ap_list:
        if ap["net_ap"] > 0 and ap["vnorm"] and ap["dt"]:
            by_vendor[ap["vnorm"]].append(ap)

    drift_weight = get_typology_weight("supplier_price_drift")["base_risk"]
    candidates: list[tuple[float, str, _CandidateLead]] = []
    for vnorm, rows in sorted(by_vendor.items()):
        if len(rows) < 8:
            continue
        vendor_name = rows[0]["vendor"]
        sup = ctx.suppliers_by_name.get(vnorm, {})
        sid = sup.get("Supplier ID") or f"vendor-{vnorm}"
        if ctx.match_disclosure(vendor_name, sup.get("Supplier ID")):
            continue

        rows_sorted = sorted(rows, key=lambda r: (r["dt"], r["entry_no"]))
        span_days = (rows_sorted[-1]["dt"] - rows_sorted[0]["dt"]).days
        tot = sum(r["net_ap"] for r in rows_sorted)
        if span_days < 90 or tot < PRICE_DRIFT_MIN_TOTAL:
            continue

        mid = len(rows_sorted) // 2
        first_avg = sum(r["net_ap"] for r in rows_sorted[:mid]) / mid
        second_avg = sum(r["net_ap"] for r in rows_sorted[mid:]) / (len(rows_sorted) - mid)
        if first_avg <= 0:
            continue
        ratio = second_avg / first_avg
        if ratio < PRICE_DRIFT_MIN_RATIO:
            continue

        xs = [(r["dt"] - rows_sorted[0]["dt"]).days for r in rows_sorted]
        ys = [r["net_ap"] for r in rows_sorted]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        den_x = math.sqrt(sum((x - mx) ** 2 for x in xs))
        den_y = math.sqrt(sum((y - my) ** 2 for y in ys))
        pearson_r = num / (den_x * den_y) if (den_x > 0 and den_y > 0) else 0.0
        if pearson_r < PRICE_DRIFT_MIN_PEARSON_R:
            continue

        app_counts = Counter(r["app_id"] for r in rows_sorted[mid:] if r["app_id"])
        prep_ids = sorted({r["prep_id"] for r in rows_sorted if r["prep_id"]})
        related = []
        cand_actors = []
        for aid, cnt in _sorted_counts(app_counts):
            po = ctx.person_dict(aid)
            if po:
                po["role"] = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "ap_approver"
                po["note"] = f"Approved {cnt} later-period invoice(s)"
                related.append(po)
                if not ctx.is_routine_clerk(aid):
                    cand_actors.append(dict(po, role="candidate_actor"))
        for pid in prep_ids:
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "preparer"
                po["note"] = "Posted AP invoices"
                related.append(po)

        baseline = min(rows_sorted[:mid], key=lambda r: (r["net_ap"], r["entry_no"]))
        inflated = max(rows_sorted[mid:], key=lambda r: (r["net_ap"], r["entry_no"]))
        late_entries = [r["entry_no"] for r in sorted(rows_sorted[mid:], key=lambda r: (-r["net_ap"], r["entry_no"]))]
        diag_ids = list(dict.fromkeys([baseline["entry_no"], inflated["entry_no"]]))

        base_r = drift_weight + min(8.0, (ratio - 2.0) * 2.0 + pearson_r * 5.0)
        if base_r < PRICE_DRIFT_MIN_BASE_RISK:
            continue
        lead = _CandidateLead(
            title=f"Upward Supplier Billing Drift ({ratio:.1f}x Increase: {vendor_name})",
            primary_person=None,
            related_people=_dedup_people(related),
            candidate_actors=_dedup_people(cand_actors),
            entity_name=vendor_name,
            entity_id=sid,
            typologies=["supplier_price_drift"],
            base_risk=base_r,
            evoi_bonus=2.0,
            all_transaction_ids=list(dict.fromkeys([baseline["entry_no"]] + late_entries)),
            diagnostic_transaction_ids=diag_ids,
            signals=[
                {
                    "code": "PRICE_DRIFT_UPWARD",
                    "severity": "high" if ratio >= 3.2 else "medium",
                    "summary": (
                        f"Average invoice amount rose {ratio:.2f}x from ${first_avg:,.2f} (first {mid} invoices) to "
                        f"${second_avg:,.2f} (later {len(rows_sorted) - mid} invoices; trend r={pearson_r:.2f}, total ${tot:,.2f})."
                    ),
                }
            ],
            ap_clerk_trap_warning=ctx.build_ap_trap_warning(prep_ids, [a for a, _ in _sorted_counts(app_counts)]),
            merge_key=f"vendor|{sid}",
        )
        candidates.append((ratio * math.log1p(tot), vnorm, lead))

    candidates.sort(key=lambda x: (-x[0], x[1]))
    return [lead for _, _, lead in candidates[:MAX_LEADS_PER_DETECTOR]]


def _detect_inventory_shrinkage(ctx: _AuditContext, cur: Any) -> list[_CandidateLead]:
    """Detect warehouse inventory shrinkage and stock-count variance spikes grouped by site."""
    suspects: list[_CandidateLead] = []
    rows = cur.execute(
        """
        WITH inventory_sides AS (
            SELECT *, account_is(Account, 'inventory_adjustment') AS variance_side
            FROM ledger
            WHERE account_is(Account, 'inventory_adjustment')
               OR (journal_is(Source, 'inventory') AND Preparer != 'SYSTEM'
                   AND account_is(Account, 'inventory'))
            QUALIFY variance_side OR NOT max(variance_side) OVER (PARTITION BY "Entry number")
        )
        SELECT "Entry number", "Posting date", "Document number", Memo, Memo AS site_text,
               ROUND(SUM((COALESCE(Debit, 0) - COALESCE(Credit, 0))
                         * CASE WHEN variance_side THEN 1 ELSE -1 END), 2) AS net_loss,
               Preparer, "Preparer ID", Approver, "Approver ID"
        FROM inventory_sides
        GROUP BY ALL
        ORDER BY "Posting date" ASC, "Entry number" ASC
        """
    ).fetchall()

    by_site: dict[str, list[dict[str, Any]]] = defaultdict(list)
    site_pattern = learn_identifier_pattern(ctx.records["site_ids"])
    for r in rows:
        match = site_pattern.search(str(r[4] or "")) if site_pattern else None
        site = match[0].upper() if match else "UNKNOWN"
        by_site[site].append(
            {
                "entry_no": str(r[0]),
                "dt": _to_date(r[1]),
                "doc_no": str(r[2] or ""),
                "memo": str(r[3] or ""),
                "site": site,
                "net_loss": float(r[5] or 0.0),
                "prep": str(r[6] or ""),
                "prep_id": str(r[7]) if r[7] else None,
                "app": str(r[8]) if r[8] else None,
                "app_id": str(r[9]) if r[9] else None,
            }
        )

    stores_staff = sorted(
        [
            s
            for s in ctx.records["staff"]
            if "stores supervisor" in s.get("Title", "").lower() or "plant stores" in s.get("Department", "").lower()
        ],
        key=lambda s: s.get("Person ID", ""),
    )
    manual = "\n".join(doc["text"] for doc in ctx.records["documents"].values()
                       if doc["kind"] == "organisation_manual")
    site_lines = {m[0].upper(): manual[m.end():].lstrip(" |:\t").split("\n", 1)[0].casefold()
                  for m in site_pattern.finditer(manual)} if site_pattern else {}

    def at_site(row: dict[str, str], site: str) -> bool:
        """Resolve a staff site label against the site's line in the case manual."""
        label = row.get("Site", "").strip().casefold()
        return bool(label and (label == site.casefold()
                               or re.match(re.escape(label) + r"(?:\W|$)", site_lines.get(site, ""))))

    inv_weight = get_typology_weight("inventory_shrinkage_anomaly")["base_risk"]

    for site, items in sorted(by_site.items()):
        headcount = ctx.site_headcounts.get(site)
        total_loss = sum(x["net_loss"] for x in items)
        sorted_items = sorted(items, key=lambda x: (-x["net_loss"], x["entry_no"]))
        max_item = sorted_items[0]
        others = [x["net_loss"] for x in sorted_items[1:]]
        other_avg = sum(others) / len(others) if others else 0.0

        unmanned_anomaly = (headcount == 0) and (total_loss >= 5000.0 or max_item["net_loss"] >= 5000.0)
        spike_anomaly = max_item["net_loss"] >= 7500.0 and (other_avg <= 0 or max_item["net_loss"] >= 2.5 * other_avg)
        if not (unmanned_anomaly or spike_anomaly):
            continue

        entries = [x["entry_no"] for x in sorted_items]
        related: list[dict[str, Any]] = []
        cand_actors: list[dict[str, Any]] = []
        # Diagnostic-entry actors come first, including routine posters as context.
        direct_ids = set()
        for item in sorted_items:
            for field, role in (("app_id", "adjustment_approver"), ("prep_id", "adjustment_preparer")):
                pid = item[field]
                if not pid or pid in direct_ids:
                    continue
                direct_ids.add(pid)
                person = ctx.person_dict(pid)
                if person:
                    person.update(role=role, note=f"Linked to stock adjustment {item['entry_no']}")
                    related.append(person)
                    if not ctx.is_routine_clerk(pid):
                        cand_actors.append(dict(person, role="candidate_actor"))

        for staff in sorted(stores_staff, key=lambda row: not at_site(row, site)):
            if staff.get("Person ID") in direct_ids:
                continue
            person = ctx.person_dict(staff.get("Person ID"))
            if person:
                person.update(role="warehouse_oversight", note="Stores role in staff directory")
                related.append(person)
                cand_actors.append(dict(person, role="candidate_actor"))

        hc_note = f"headcount={headcount} (unmanned expansion site)" if headcount == 0 else f"headcount={headcount}"
        suspects.append(
            _CandidateLead(
                title=f"Inventory Shrinkage & Stock-Count Variance Spike ({site})",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=f"{site} Warehouse Stock",
                entity_id=site,
                typologies=["inventory_shrinkage_anomaly"],
                base_risk=inv_weight + (2.0 if unmanned_anomaly else -6.0),
                evoi_bonus=6.0 if unmanned_anomaly else 2.5,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "INVENTORY_SHRINKAGE_SPIKE",
                        "severity": "critical" if unmanned_anomaly else "high",
                        "summary": (
                            f"{site} ({hc_note}) recorded ${total_loss:,.2f} net stock shrinkage across {len(items)} counts, "
                            f"spiking to ${max_item['net_loss']:,.2f} on {max_item['doc_no']} ({max_item['entry_no']})."
                        ),
                    }
                ],
                exposure_override=round(max(total_loss, max_item["net_loss"]), 2),
                merge_key=f"inv-site|{site}",
            )
        )

    return suspects


def _detect_improper_capitalization(ctx: _AuditContext, cur: Any) -> list[_CandidateLead]:
    """Detect improper or unapproved fixed-asset capitalizations grouped by normalized vendor name."""
    suspects: list[_CandidateLead] = []
    rows = cur.execute(
        """
        SELECT
            "Entry number", "Posting date", Source, "Document number", Memo, Account,
            ROUND(COALESCE(Debit, 0), 2) AS amt,
            Preparer, "Preparer ID", Approver, "Approver ID"
        FROM ledger
        WHERE (account_is(Account, 'fixed_assets') OR account_is(Account, 'buildings') OR account_is(Account, 'land'))
          AND COALESCE(Debit, 0) > 0
          AND lowerUTF8(COALESCE(Memo, '')) NOT LIKE 'opening balance%'
        ORDER BY amt DESC, "Entry number" ASC
        """
    ).fetchall()

    non_equip_by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unapproved_by_vendor: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for r in rows:
        entry_no = str(r[0])
        if entry_no in ctx.documented_entries or entry_no in ctx.opening_entry_numbers:
            continue
        source = str(r[2])
        memo = str(r[4] or "")
        amt = float(r[6] or 0.0)
        m_v = re.match(r"^(.+?)\s+(?:inv|credit note)\s+", memo)
        vendor = m_v.group(1).strip() if m_v else ""
        if not vendor:
            m_w = _WIRE_PAYEE_RE.match(memo)
            if m_w:
                vendor = m_w.group(1).strip()
        legacy_vendor = bool(vendor)
        if not vendor:
            vendor = ctx.memo_suppliers.find(memo)
        vnorm = _norm_name(vendor) if vendor else _norm_name(f"manual-{source}-{r[5]}")
        sup = ctx.suppliers_by_name.get(_norm_name(vendor), {}) if vendor else {}
        cat = sup.get("Category", "")
        item = {
            "entry_no": entry_no,
            "dt": _to_date(r[1]),
            "source": source,
            "memo": memo,
            "acct": str(r[5]),
            "amt": amt,
            "vendor": vendor or f"Manual {source} CapEx",
            "vnorm": vnorm,
            "cat": cat,
            "prep": str(r[7] or ""),
            "prep_id": str(r[8]) if r[8] else None,
            "app": str(r[9]) if r[9] else None,
            "app_id": str(r[10]) if r[10] else None,
        }
        non_equipment = (
            (legacy_vendor and bool(cat) and cat != "equipment")
            or bool(re.search(r"\b(?:routine maintenance|minor repairs?|office supplies|staff travel)\b", memo, re.I))
        )
        if source in ctx.roles["journal"]["general"] or non_equipment or (legacy_vendor and amt < 5000.0):
            non_equip_by_vendor[vnorm].append(item)
        elif source in ctx.roles["journal"]["supplier_invoices"] and not item["app_id"] and amt >= ctx.policies.get("capital_approval_limit", float("inf")):
            unapproved_by_vendor[vnorm].append(item)

    capex_weight = get_typology_weight("improper_capitalization")["base_risk"]

    # 1. Non-equipment / small / manual fixed-asset capitalizations grouped by vendor
    for vnorm, items in sorted(non_equip_by_vendor.items()):
        items_sorted = sorted(items, key=lambda x: (-x["amt"], x["entry_no"]))
        vendor_name = items_sorted[0]["vendor"]
        sup = ctx.suppliers_by_name.get(_norm_name(vendor_name), {})
        sid = sup.get("Supplier ID") or f"capex-{vnorm}"
        entries = [x["entry_no"] for x in items_sorted]
        preps = sorted({x["prep_id"] for x in items_sorted if x["prep_id"]})
        apps = sorted({x["app_id"] for x in items_sorted if x["app_id"]})
        related = []
        cand_actors = []
        for aid in apps:
            po = ctx.person_dict(aid)
            if po:
                po["role"] = "ap_clerk_context" if ctx.is_routine_clerk(aid) else "capex_approver"
                po["note"] = f"Approved fixed-asset capitalization for {vendor_name}"
                related.append(po)
                if not ctx.is_routine_clerk(aid):
                    cand_actors.append(dict(po, role="candidate_actor"))
        for pid in preps:
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "posting_clerk"
                po["note"] = f"Posted fixed-asset entry for {vendor_name}"
                related.append(po)
        suspects.append(
            _CandidateLead(
                title=f"Improper Capitalization of Operating Expenses ({vendor_name})",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=vendor_name,
                entity_id=sid,
                typologies=["improper_capitalization"],
                base_risk=capex_weight + 2.0,
                evoi_bonus=5.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "IMPROPER_CAPITALIZATION",
                        "severity": "high",
                        "summary": f"{len(items_sorted)} non-equipment/small/manual entries for {vendor_name} capitalized into Fixed Assets (${sum(x['amt'] for x in items_sorted):,.2f}).",
                    }
                ],
                ap_clerk_trap_warning=ctx.build_ap_trap_warning(preps, apps),
                merge_key=f"vendor|{sid}" if sup else f"capex|{vnorm}",
            )
        )

    # 2. Unapproved high-value fixed-asset capitalizations grouped by vendor
    for vnorm, items in sorted(unapproved_by_vendor.items()):
        items_sorted = sorted(items, key=lambda x: (-x["amt"], x["entry_no"]))
        vendor_name = items_sorted[0]["vendor"]
        sup = ctx.suppliers_by_name.get(_norm_name(vendor_name), {})
        sid = sup.get("Supplier ID") or f"capex-{vnorm}"
        entries = [x["entry_no"] for x in items_sorted]
        preps = sorted({x["prep_id"] for x in items_sorted if x["prep_id"]})
        related = []
        cand_actors = []
        for pid in preps:
            po = ctx.person_dict(pid)
            if po:
                po["role"] = "ap_clerk_trap_warning" if pid in ctx.ap_clerk_pids else "posting_clerk"
                po["note"] = f"Posted unapproved FIXED ASSET 001 entry for {vendor_name}"
                related.append(po)
                cand_actors.append(
                    dict(
                        po,
                        role="candidate_actor",
                        note=f"Posted unapproved capex entry for {vendor_name}; verify requester and approval bypass",
                    )
                )
        for holder in ctx.holders_of_rights(
            ("maintain supplier master", "set journal approval outside workflow"),
            role="candidate_actor",
            note_prefix="Holds elevated finance/master right(s)",
        ):
            cand_actors.append(holder)
        suspects.append(
            _CandidateLead(
                title=f"Unapproved Fixed Asset Capitalization ({vendor_name})",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name=vendor_name,
                entity_id=sid,
                typologies=["improper_capitalization", "authority_bypass"],
                base_risk=capex_weight - 1.0,
                evoi_bonus=4.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "UNAPPROVED_CAPEX",
                        "severity": "high",
                        "summary": (
                            f"{len(items_sorted)} FIXED ASSET 001 purchase(s) for {vendor_name} totaling "
                            f"${sum(x['amt'] for x in items_sorted):,.2f} posted with NULL Approver, bypassing capex sign-off."
                        ),
                    }
                ],
                ap_clerk_trap_warning=ctx.build_ap_trap_warning(preps, [], direct_bypass_by_preparer=True),
                merge_key=f"vendor|{sid}" if sup else f"capex|{vnorm}",
            )
        )

    return suspects


def _detect_round_tripping_and_covenants(ctx: _AuditContext, cur: Any) -> list[_CandidateLead]:
    """Detect manual covenant-sensitive GL journals, unreversed accruals, and customer-supplier overlaps."""
    suspects: list[_CandidateLead] = []

    # Same-amount sequences are leads to verify with bank and dispatch records.
    sequences = [row for row in find_round_trip_candidates(cur) if row[4] and row[5]]
    leg_counts = Counter(entry for row in sequences for entry in (row[0], row[4], row[5]))
    for out, prep_id, app_id, amount, bill, receipt in sequences:
        if any(leg_counts[entry] > 1 for entry in (out, bill, receipt)):
            continue
        people = _dedup_people([
            dict(person, role=role)
            for person, role in ((ctx.person_dict(prep_id), "gl_preparer"), (ctx.person_dict(app_id), "gl_approver"))
            if person
        ])
        suspects.append(_CandidateLead(
            title="Quarter-End Cash Outflow Matched by Invoice and Receipt",
            status="suspect",
            primary_person=None,
            related_people=people,
            candidate_actors=[person for person in people if not ctx.is_routine_clerk(person.get("person_id"))],
            entity_name="Quarter-End Cash and Revenue",
            entity_id=f"round-trip|{out}",
            typologies=["round_tripping"],
            base_risk=get_typology_weight("round_tripping")["base_risk"],
            evoi_bonus=6.0,
            all_transaction_ids=[out, bill, receipt],
            diagnostic_transaction_ids=[out, bill, receipt],
            exposure_override=float(amount),
            signals=[{
                "code": "ROUND_TRIP_CASH_SEQUENCE",
                "severity": "high",
                "summary": (
                    f"Cash outflow {out} of {amount:,.2f} matches customer invoice {bill} "
                    f"and subsequent cash receipt {receipt} near quarter-end. "
                    "Verify the funding trail and shipment in supporting records."
                ),
            }],
        ))

    manual_gl = cur.execute(
        """
        SELECT "Entry number", "Posting date", Memo, Account, ROUND(COALESCE(Debit, Credit, 0), 2) AS amt,
               Preparer, "Preparer ID", Approver, "Approver ID"
        FROM ledger
        WHERE journal_is(Source, 'general')
          AND Preparer != 'SYSTEM'
          AND (account_is(Account, 'revenue') OR account_is(Account, 'cost_of_sales') OR account_is(Account, 'inventory')
               OR account_is(Account, 'debt') OR account_is(Account, 'equity'))
        ORDER BY amt DESC, "Entry number" ASC
        """
    ).fetchall()
    filtered_gl = [
        r for r in manual_gl if str(r[0]) not in ctx.documented_entries and str(r[0]) not in ctx.opening_entry_numbers
    ]
    if filtered_gl:
        entries = list(dict.fromkeys(str(r[0]) for r in filtered_gl))
        related = []
        cand_actors = []
        for r in filtered_gl:
            for pid, rrole in ((str(r[8]) if r[8] else None, "gl_approver"), (str(r[6]) if r[6] else None, "gl_preparer")):
                if pid:
                    po = ctx.person_dict(pid)
                    if po:
                        po["role"] = "posting_clerk" if ctx.is_routine_clerk(pid) else rrole
                        po["note"] = "Posted/approved manual General journal"
                        related.append(po)
                        if not ctx.is_routine_clerk(pid):
                            cand_actors.append(dict(po, role="candidate_actor"))
        suspects.append(
            _CandidateLead(
                title="Manual General Journals Affecting Revenue / Inventory / Debt / Capital",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name="Manual General Ledger Adjustments",
                entity_id="manual-covenant-journals",
                typologies=["covenant_padding_journal"],
                base_risk=get_typology_weight("covenant_padding_journal")["base_risk"],
                evoi_bonus=6.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "MANUAL_COVENANT_JOURNAL",
                        "severity": "high",
                        "summary": f"{len(entries)} undocumented manual General journal(s) directly adjusting revenue, inventory, debt, or equity.",
                    }
                ],
            )
        )

    # Unreversed accruals from months prior to the final ledger month
    max_ym = f"{ctx.max_date.year:04d}-{ctx.max_date.month:02d}"
    unrev = cur.execute(
        f"""
        WITH acc AS (
            SELECT "Entry number" AS entry_no, "Posting date" AS dt, MIN(Memo) AS memo,
                   ROUND(SUM(COALESCE(Debit, 0)), 2) AS amt,
                   MIN(Preparer) AS prep, MIN("Preparer ID") AS prep_id,
                   MIN(Approver) AS app, MIN("Approver ID") AS app_id
            FROM ledger
            WHERE journal_is(Source, 'general') AND Memo LIKE 'Accrual - %'
            GROUP BY 1, 2
        ),
        rev AS (
            SELECT regexp_extract(Memo, '(?i)Reversal of ([^\\s,;]+)', 1) AS orig_entry
            FROM ledger WHERE journal_is(Source, 'general') AND Memo ILIKE 'Reversal of %' GROUP BY 1
        )
        SELECT a.entry_no, a.dt, a.memo, a.amt, a.prep, a.prep_id, a.app, a.app_id
        FROM acc a LEFT JOIN rev r ON a.entry_no = r.orig_entry
        WHERE r.orig_entry IS NULL AND formatDateTime(a.dt, '%Y-%m') < '{max_ym}'
        ORDER BY a.amt DESC, a.entry_no ASC
        """
    ).fetchall()
    if unrev:
        entries = [str(r[0]) for r in unrev]
        related = []
        cand_actors = []
        for r in unrev:
            for pid, rrole in ((str(r[7]) if r[7] else None, "gl_approver"), (str(r[5]) if r[5] else None, "gl_preparer")):
                if pid:
                    po = ctx.person_dict(pid)
                    if po:
                        po["role"] = "posting_clerk" if ctx.is_routine_clerk(pid) else rrole
                        po["note"] = "Posted/approved unreversed accrual journal"
                        related.append(po)
                        if not ctx.is_routine_clerk(pid):
                            cand_actors.append(dict(po, role="candidate_actor"))
        suspects.append(
            _CandidateLead(
                title="Unreversed Prior-Period Manual Accrual Journals",
                primary_person=None,
                related_people=_dedup_people(related),
                candidate_actors=_dedup_people(cand_actors),
                entity_name="Accrued Expenses",
                entity_id="unreversed-accruals",
                typologies=["covenant_padding_journal"],
                base_risk=get_typology_weight("covenant_padding_journal")["base_risk"] - 4.0,
                evoi_bonus=4.0,
                all_transaction_ids=entries,
                diagnostic_transaction_ids=entries[:2],
                signals=[
                    {
                        "code": "UNREVERSED_ACCRUAL",
                        "severity": "high",
                        "summary": f"{len(unrev)} prior-period accrual journal(s) (${sum(float(r[3]) for r in unrev):,.2f}) lack subsequent reversal entries.",
                    }
                ],
            )
        )

    # Customer-Supplier name overlap
    overlaps = set(ctx.suppliers_by_name.keys()) & set(ctx.customers_by_name.keys())
    if overlaps:
        for nm in sorted(overlaps):
            sup = ctx.suppliers_by_name[nm]
            rows = cur.execute(
                """
                SELECT DISTINCT "Entry number" FROM ledger WHERE Memo LIKE ? ORDER BY 1 LIMIT 50
                """,
                [f"%{sup['Name']}%"],
            ).fetchall()
            entries = [str(r[0]) for r in rows]
            if entries:
                suspects.append(
                    _CandidateLead(
                        title=f"Customer-Supplier Counterparty Overlap ({sup['Name']})",
                        primary_person=None,
                        entity_name=sup["Name"],
                        entity_id=sup.get("Supplier ID", nm),
                        typologies=["round_tripping"],
                        base_risk=get_typology_weight("round_tripping")["base_risk"],
                        evoi_bonus=5.0,
                        all_transaction_ids=entries,
                        diagnostic_transaction_ids=entries[:2],
                        signals=[
                            {
                                "code": "COUNTERPARTY_OVERLAP",
                                "severity": "high",
                                "summary": f"Entity '{sup['Name']}' appears in both supplier-list.csv and customer-list.csv.",
                            }
                        ],
                    )
                )

    return suspects


def _merge_and_score_leads(ctx: _AuditContext, raw_leads: list[_CandidateLead], is_cleared: bool = False) -> list[dict[str, Any]]:
    """Merge leads sharing a merge_key, apply centralized typology ranking weights, and sort deterministically."""
    grouped: dict[str, _CandidateLead] = {}
    passthrough: list[_CandidateLead] = []

    for lead in raw_leads:
        if not lead.all_transaction_ids:
            continue
        if not is_cleared:
            target = evidence_target(lead.typologies, ctx.policies)
            lead.evidence_by_entry = dict.fromkeys(lead.diagnostic_transaction_ids, target)
        if not lead.merge_key:
            passthrough.append(lead)
            continue
        existing = grouped.get(lead.merge_key)
        if existing is None:
            grouped[lead.merge_key] = lead
            continue

        for entry, target in lead.evidence_by_entry.items():
            if entry not in existing.evidence_by_entry or target.get("policy"):
                existing.evidence_by_entry[entry] = target
        existing.typologies = list(dict.fromkeys(existing.typologies + lead.typologies))
        existing.signals.extend(lead.signals)
        existing.all_transaction_ids = list(dict.fromkeys(existing.all_transaction_ids + lead.all_transaction_ids))
        existing.related_people = _dedup_people(existing.related_people + lead.related_people)
        existing.candidate_actors = _dedup_people(existing.candidate_actors + lead.candidate_actors)
        if existing.primary_person is None and lead.primary_person is not None:
            existing.primary_person = lead.primary_person
        if lead.base_risk > existing.base_risk:
            existing.base_risk = lead.base_risk
            existing.title = f"{lead.title} + {existing.typologies[0].replace('_', ' ').title()}"
            combined_diag = list(dict.fromkeys(lead.diagnostic_transaction_ids + existing.diagnostic_transaction_ids))
        else:
            combined_diag = list(dict.fromkeys(existing.diagnostic_transaction_ids + lead.diagnostic_transaction_ids))
        existing.evoi_bonus = min(14.0, existing.evoi_bonus + lead.evoi_bonus + 1.5)
        existing.diagnostic_transaction_ids = combined_diag[:2]
        if existing.ap_clerk_trap_warning is None:
            existing.ap_clerk_trap_warning = lead.ap_clerk_trap_warning
        if existing.exposure_override is not None or lead.exposure_override is not None:
            existing.exposure_override = None

    merged_list = list(grouped.values()) + passthrough

    q4_cov = [c for c in ctx.covenants if "Q4" in c.get("quarter", "")]
    cov_hint = ""
    if q4_cov:
        lev = q4_cov[0].get("leverage_reported")
        ic = q4_cov[0].get("interest_cover_reported")
        q_label = q4_cov[0].get("quarter") or f"{ctx.fiscal_year}-Q4"
        if lev is not None and ic is not None:
            cov_hint = f" ({q_label} covenant cert reported Leverage={lev:.2f}<=3.50, Interest Cover={ic:.2f}>=4.00)"

    finalized: list[dict[str, Any]] = []
    for lead in merged_list:
        unique_entries = list(dict.fromkeys(e for e in lead.all_transaction_ids if e in ctx.entry_amounts))
        if not unique_entries:
            continue
        diag = list(dict.fromkeys(e for e in lead.diagnostic_transaction_ids if e in ctx.entry_amounts))[:2]
        if not diag:
            diag = sorted(unique_entries, key=lambda e: (-ctx.entry_amounts.get(e, 0.0), e))[:2]

        if lead.exposure_override is not None:
            exposure = round(float(lead.exposure_override), 2)
        else:
            exposure = round(sum(ctx.entry_amounts.get(e, 0.0) for e in unique_entries), 2)

        # Safeguard: never name a routine posting clerk as primary_person on suspect leads
        primary_person = lead.primary_person
        related_people = _dedup_people(lead.related_people)
        candidate_actors = _dedup_people(lead.candidate_actors)
        if not is_cleared and not lead.allow_clerk_primary and primary_person is not None:
            pp_pid = primary_person.get("person_id")
            if ctx.is_routine_clerk(pp_pid):
                clerk_ctx = dict(primary_person)
                clerk_ctx["role"] = "ap_clerk_trap_warning" if pp_pid in ctx.ap_clerk_pids else "posting_clerk"
                clerk_ctx["note"] = "Routine posting clerk (context only, not primary suspect)"
                related_people = _dedup_people([clerk_ctx] + related_people)
                primary_person = None

        if not is_cleared and cov_hint and any(
            t in ("revenue_cutoff_manipulation", "revenue_cutoff_reversal", "inventory_shrinkage_anomaly", "covenant_padding_journal")
            for t in lead.typologies
        ):
            lead.signals.append(
                {
                    "code": "COVENANT_CONTEXT",
                    "severity": "info",
                    "summary": f"Year-end financial statement manipulation risk coincides with bank covenant reporting{cov_hint}.",
                }
            )

        dedup_typos = list(dict.fromkeys(lead.typologies))
        if is_cleared:
            risk_score = round(min(25.0, lead.base_risk), 1)
            evoi_score = 0.0
        else:
            best_priority = max(
                (get_typology_weight(t)["priority_weight"] for t in dedup_typos),
                default=0.0,
            )
            multi_typo_boost = min(5.0, max(0, len(dedup_typos) - 1) * 1.5)
            exposure_boost = min(4.0, math.log1p(max(exposure, 0.0) / 10000.0) * 0.85)
            risk_score = round(min(99.5, lead.base_risk + multi_typo_boost + exposure_boost * 0.5), 1)
            diag_efficiency = 2.0 if len(unique_entries) >= 2 else 0.5
            evoi_score = round(
                max(1.0, min(99.5, risk_score * 0.78 + best_priority + lead.evoi_bonus * 0.4 + diag_efficiency)),
                1,
            )

        finalized.append(
            {
                "lead_id": "",
                "status": lead.status,
                "title": lead.title,
                "primary_person": primary_person,
                "suspect_status": "identified" if primary_person is not None else "unknown",
                "candidate_actors": candidate_actors,
                "related_people": related_people,
                "entity_name": lead.entity_name,
                "entity_id": lead.entity_id,
                "typologies": dedup_typos,
                "risk_score": risk_score,
                "evoi_score": evoi_score,
                "exposure_amount": exposure,
                "distinct_entry_count": len(unique_entries),
                "evidence_by_entry": lead.evidence_by_entry,
                "diagnostic_transaction_ids": diag,
                "all_transaction_ids": unique_entries,
                "signals": lead.signals,
                "ap_clerk_trap_warning": lead.ap_clerk_trap_warning,
                "cleared_reason": lead.cleared_reason,
                "documents": [],
                "verdict": None,
                "_entity_type": lead.entity_type,
            }
        )

    if is_cleared:
        finalized.sort(key=lambda x: (-x["exposure_amount"], -x["distinct_entry_count"], x["entity_id"] or "", x["title"]))
        for idx, item in enumerate(finalized, start=1):
            item["lead_id"] = f"cleared-{idx:03d}"
    else:
        finalized.sort(key=lambda x: (-x["evoi_score"], -x["risk_score"], -x["exposure_amount"], x["entity_id"] or "", x["title"]))
        for idx, item in enumerate(finalized, start=1):
            item["lead_id"] = f"lead-{idx:03d}"

    return finalized


def _build_graph(leads: list[dict[str, Any]], cleared: list[dict[str, Any]]) -> dict[str, Any]:
    """Construct an entity-person-entry relationship graph from ranked leads and cleared look-alikes."""
    nodes_by_id: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str]] = set()

    def upsert_node(node_id: str, node_type: str, label: str, risk: float, meta: dict[str, Any] | None = None) -> None:
        existing = nodes_by_id.get(node_id)
        if existing is None:
            nodes_by_id[node_id] = {
                "id": node_id,
                "type": node_type,
                "label": label,
                "risk": round(risk, 1),
                "meta": meta or {},
            }
        else:
            if risk > existing["risk"]:
                existing["risk"] = round(risk, 1)
            if meta:
                existing["meta"].update(meta)

    def add_edge(src: str, dst: str, label: str, weight: float, lead_id: str) -> None:
        key = (src, dst, label, lead_id)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edges.append(
            {
                "source": src,
                "target": dst,
                "label": label,
                "weight": round(weight, 2),
                "lead_id": lead_id,
            }
        )

    for cluster in leads + cleared[:MAX_CLEARED_IN_GRAPH]:
        lid = cluster["lead_id"]
        risk = cluster["risk_score"]
        weight = cluster["exposure_amount"]
        ent_type = cluster.pop("_entity_type", "supplier")
        p_node_id = None

        pp = cluster.get("primary_person")
        if pp and pp.get("person_id"):
            p_node_id = pp["person_id"]
            upsert_node(
                p_node_id,
                "employee",
                pp.get("name", p_node_id),
                risk,
                {"title": pp.get("title", ""), "department": pp.get("department", ""), "status": cluster["status"]},
            )

        e_node_id = None
        if cluster.get("entity_id") and cluster.get("entity_name"):
            e_node_id = cluster["entity_id"]
            if e_node_id != p_node_id:
                upsert_node(
                    e_node_id,
                    ent_type,
                    cluster["entity_name"],
                    risk,
                    {"status": cluster["status"], "typologies": cluster["typologies"]},
                )
            else:
                e_node_id = None

        edge_label = cluster["typologies"][0] if cluster["typologies"] else "flagged"
        if p_node_id and e_node_id:
            add_edge(p_node_id, e_node_id, edge_label, weight, lid)

        for rp in cluster.get("related_people", [])[:MAX_CANDIDATE_ACTORS_IN_GRAPH]:
            r_id = rp.get("person_id")
            if not r_id or r_id == p_node_id:
                continue
            upsert_node(
                r_id,
                "employee",
                rp.get("name", r_id),
                risk * 0.6,
                {"title": rp.get("title", ""), "role": rp.get("role", "")},
            )
            target = e_node_id or p_node_id
            if target:
                add_edge(r_id, target, rp.get("role", "related_actor"), weight * 0.5, lid)

        for tx_id in cluster.get("diagnostic_transaction_ids", []):
            upsert_node(
                tx_id,
                "entry",
                tx_id,
                risk,
                {"lead_id": lid, "status": cluster["status"]},
            )
            src = p_node_id or e_node_id
            if src:
                add_edge(src, tx_id, "diagnostic_entry", weight, lid)

    # Pop _entity_type from any cleared clusters not added to the graph so output schema is clean
    for cluster in cleared[MAX_CLEARED_IN_GRAPH:]:
        cluster.pop("_entity_type", None)

    return {"nodes": list(nodes_by_id.values()), "edges": edges}


def run_all_detectors(dataset: str = "practice") -> dict[str, Any]:
    """Execute all zero-PBC detectors on ledger + records and return leads, cleared items, and graph."""
    ctx, cur = _build_context(dataset)
    input_profile = read_ledger_profile(cur)
    input_profile["role_conflicts"] = read_ledger_role_conflicts(cur)
    zero_input_reasons = {
        "revenue_cutoff_and_billing_holds": "Sales roles resolved, but no recognized invoice-to-dispatch or subsequent reversal pattern was found.",
    }
    zero_lead_reasons = {
        "fast_pay_and_disclosures": "No payment timing cluster met the anomaly rules.",
        "ghost_and_suspicious_suppliers": "No matched invoice group met the unregistered or newly active supplier rules.",
        "expense_claim_anomalies": "No expense group met the second-approval or peer outlier rules.",
        "split_purchases_14d": "No vendor purchases met the count, amount and timing rules near the case's authority limits.",
        "supplier_price_drift": "No supplier price series met the minimum amount, increase and trend rules.",
    }
    runs: dict[str, dict[str, Any]] = {}
    suspects: list[_CandidateLead] = []
    cleared: list[_CandidateLead] = []
    try:
        ap_list, cd_list = _fetch_ap_cd_rows(cur, ctx)
        ap_matched, cd_matched = ap_input_rows(ap_list), ap_input_rows(cd_list)
        payables = ("account:payables", "journal:supplier_invoices")
        payments = (*payables, "journal:supplier_payments")
        for detector, args, requirements in (
            (_detect_duplicate_invoices, (ap_list, cd_list), payments),
            (_detect_fast_pay_and_disclosures, (ap_list, cd_list), payments),
            (_detect_ghost_and_suspicious_suppliers, (ap_list, cd_list), (*payables, "record:suppliers")),
            (_detect_wires_delegations_and_sod, (cur,), ("account:cash",)),
            (_detect_expense_claim_anomalies, (cur,), ("journal:expense_claims",)),
            (_detect_revenue_cutoff_and_billing_holds, (cur,), ("journal:sales", "account:revenue")),
            (_detect_payroll_anomalies, (cur,), ("journal:payroll", "account:payroll_expense")),
            (_detect_split_purchases_14d, (ap_list, cur), payables),
            (_detect_supplier_price_drift, (ap_list,), payables),
            (_detect_inventory_shrinkage, (cur,), ("account:inventory_adjustment|journal:inventory",)),
            (_detect_improper_capitalization, (cur,), ("account:fixed_assets|account:buildings|account:land",)),
            (_detect_round_tripping_and_covenants, (cur,), ("journal:general|journal:bank|journal:treasury",)),
        ):
            name = detector.__name__.removeprefix("_detect_")
            missing = []
            for alternatives in requirements:
                options = [option.split(":", 1) for option in alternatives.split("|")]
                if not any(
                    ctx.records[role] if dimension == "record" else ctx.roles[dimension][role]
                    for dimension, role in options
                ):
                    missing.append(alternatives)
            if missing:
                reason = "Required case inputs unavailable: " + ", ".join(missing)
                logging.getLogger(__name__).warning("Skipping %s. %s", name, reason)
                runs[name] = {"status": "skipped", "reason": reason, "rows_matched": 0, "leads_produced": 0}
                continue
            measured = DetectorRows(cur)
            input_groups = sum(ap_matched if arg is ap_list else cd_matched if arg is cd_list else 0 for arg in args)
            result = detector(ctx, *(measured if arg is cur else arg for arg in args))
            if isinstance(result, tuple):
                found, ruled_out = result
                suspects.extend(found)
                cleared.extend(ruled_out)
            else:
                suspects.extend(result)
            lead_count = len(result[0]) if isinstance(result, tuple) else len(result)
            rows_matched = measured.matched + input_groups
            runs[name] = {"status": "ran", "rows_matched": rows_matched, "leads_produced": lead_count}
            if not lead_count:
                reasons = zero_lead_reasons if rows_matched else zero_input_reasons
                default_reason = (
                    "Matching inputs did not meet this detector's anomaly rules." if rows_matched
                    else "No inputs matched the available journal, account and reference patterns."
                )
                runs[name]["reason"] = reasons.get(name, default_reason)
            if name == "fast_pay_and_disclosures" and not ctx.policies.get("payment_run_days"):
                runs[name]["limited"] = "Off-cycle payment check skipped because no written or concentrated ledger schedule was available."
            if name == "payroll_anomalies" and not ctx.staff_by_empno:
                runs[name]["limited"] = "Ghost payroll check skipped because the staff directory is missing."
            if name == "wires_delegations_and_sod" and not ctx.suppliers_by_name:
                runs[name]["limited"] = "Unlisted payee check skipped because the supplier list is missing."
    finally:
        cur.close()

    final_leads = _merge_and_score_leads(ctx, suspects, is_cleared=False)
    final_cleared = _merge_and_score_leads(ctx, cleared, is_cleared=True)

    all_suspect_entries: set[str] = set()
    for lead in final_leads:
        all_suspect_entries.update(lead["all_transaction_ids"])
    dedup_exposure = round(sum(ctx.entry_amounts.get(e, 0.0) for e in all_suspect_entries), 2)

    graph = _build_graph(final_leads, final_cleared)
    return {
        "dataset": dataset,
        "ledger_rows": ctx.ledger_rows,
        "unique_entries": ctx.unique_entries,
        "suspects_count": len(final_leads),
        "cleared_count": len(final_cleared),
        "total_exposure": dedup_exposure,
        "leads": final_leads,
        "cleared": final_cleared,
        "proven": [],
        "data_profile": {
            **input_profile, "rows_matched_definition": "Filtered SQL rows or grouped postings consumed by the detector, including usable invoice and payment groups.",
            "roles": ctx.roles, "files": ctx.records["record_profile"],
            "fiscal_year": ctx.fiscal_year, "detectors": runs, "identifier_shapes": ctx.identifier_shapes,
            "policies": {key: value for key, value in ctx.policies.items() if key != "policy_texts"},
        },
        "graph": graph,
    }
