#!/usr/bin/env python3
"""First-Principles ClickHouse Cloud Scheme Miner & Portfolio Ranker (0-PBC).

Overview:
    Implements a clean, peer-normalized, family-orthogonal forensic scheme miner
    running directly on ClickHouse Cloud (`audit_clue.*`) with zero local CSV
    dependencies and zero Cortea PBC spend.

    Addresses the 4 root flaws that caused v1 to output 71 noisy leads and hit
    only 1/6 Practice culprits:
      1. Within-entity & peer-group normalization (eliminates Net-7 contractual
         suppliers, whole-dollar POL-EXP travel allowances, legal severance,
         refunded duplicates, and normal <$25k equipment CapEx).
      2. Scheme-family clustering & cross-supplier fingerprint grouping (prevents
         1 multi-supplier scheme from consuming 8 separate PBC units).
      3. Optimal 1-Entry diagnostic selector per scheme (picks the exact Entry
         number that pulls `entry_change_history` / `entry_correspondence` /
         post-final-pay trail / Jan-reversed Dec sale on unit #1). Clustered
         leads retain the qualifying entries behind the diagnostic selection.
      4. Signal-tiered portfolio schedule: interleaves families and gives each
         family up to two early slots for strong evidence.

Use Cases:
    - Running a sub-second 0-PBC forensic scan against ClickHouse Cloud for
      `practice` (6 culprits) or Sunday's `final` (~1M rows, 20 culprits).
    - Comparing signal precision against `forensics/detectors.py` and exporting
      a compact, high-EVOI Round-1 PBC pull plan.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.clickhouse_ingest import (  # noqa: E402
    DEFAULT_DATABASE,
    get_clickhouse_client,
    validate_sql_identifier,
)
from evals.stage_a_bank_reconciliation import DIRECT_SUPPLIER_WIRE_RECONCILIATION_SQL  # noqa: E402
from evals.stage_a_duplicate_payments import ALTERED_DUPLICATE_PAYMENTS_SQL  # noqa: E402
from evals.stage_a_request_plan import recommend_request_order  # noqa: E402
from evals.stage_a_wire_authority import DOCUMENTED_SERVICE_WIRE_ENTRIES_SQL  # noqa: E402

HIGH_SIGNAL_MIN = 95.0
MAX_HIGH_SIGNAL_PER_FAMILY = 2
REVIEW_SIGNAL_MIN = 92.0
MAX_REVIEW_PER_FAMILY = 4
FISCAL_CLOSE_REVIEW_DAYS = 3
RUSH_OVERRIDE_MAX_SIGNAL = 97.0
_UNRESOLVED_SENTINEL = "__UNRESOLVED_ROLE__"
_PARAM_REF_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*):")

_ACCOUNT_ROLE_TERMS: dict[str, str] = {
    "payables": r"\b(ap|accounts? payable|trade creditors?|trade payables?)\b",
    "receivables": r"\b(ar|accounts? receivable|trade debtors?|trade receivables?)\b",
    "cash": r"\b(cash|bank account|bank balance|operating bank|cash equivalents?)\b",
    "payroll_expense": r"\b(wages?|salar\w*|payroll expense|staff compensation|employee compensation|staff costs?)\b",
    "fixed_assets": r"\b(fixed assets?|property and equipment|plant (?:and )?(?:assets?|equipment|machinery)|machinery (?:and )?equipment|capital equipment|equipment additions|ppe)\b",
    "accum_depr": r"\b(accum\w*\s*(?:\w+\s*)?depr\w*|accumulated depreciation|wertberichtigung|akum\w* abschr\w*)\b",
    "inventory_adjustment": r"\b(inventory adj\w*|stock count|stock variance|inventory variance|stock adjustments?|shrink\w*|write[- ]?off|scrap)\b",
    "inventory": r"\b(inventory|stock on hand|merchandise stock|consumable stores)\b",
    "revenue": r"\b(revenue|product sales|net sales|sales income|turnover|sales of goods)\b",
    "travel_expense": r"\b(travel|mileage|per[- ]?diem|lodging|hotel|subsistence|airfare)\b",
    "non_travel_expense": r"\b(office|meals?|entertainment|supplies|software|subscriptions?|stationery|telecom)\b",
    "sales_tax": r"\b(sales tax|output vat|gst payable)\b",
    "tax": r"\b(tax\w*|vat|gst|levy)\b",
}

_JOURNAL_ROLE_TERMS: dict[str, str] = {
    "supplier_invoices": r"\b(accounts? payable|purchase ledger|purchase invoices?|supplier invoices?|vendor bills?|ap|creditors?)\b",
    "supplier_payments": r"\b(cash disbursements?|outgoing payments?|supplier payments?|vendor payments?|payment runs?|bacs|ach disbursements?|payments)\b",
    "customer_receipts": r"\b(cash receipts?|incoming payments?|customer receipts?|collections|debtor receipts?|receipts)\b",
    "expense_claims": r"\b(expense claims?|staff expenses?|staff claims?|expense reports?|employee reimbursements?|t&e)\b",
    "general": r"\b(general(?: ledger| journals?)?|manual journals?|journal entries|nominal|gl)\b",
    "inventory": r"\b(inventory|stock(?: movements?)?|warehouse (?:adjustments?|shipments?)|stores)\b",
    "payroll": r"\b(payroll|pay run|salary journals?|wages journals?|staff pay)\b",
    "property": r"\b(property|fixed assets?|capital assets?|asset register)\b",
    "sales": r"\b(sales(?: ledger| billing)?|order billing|customer invoices?|accounts? receivable|ar|debtors?)\b",
    "treasury": r"\b(treasury(?:\s+desk)?|financing(?: journals?)?|cash management)\b",
    "bank": r"\b(bank|bank book|bank feed|bank statements?)\b",
}


def _role_words(value: str) -> str:
    """Normalize punctuation and case for semantic CoA/journal role matching."""
    return " ".join(re.findall(r"[^\W_]+", str(value).casefold()))


def _match_role_terms(terms: dict[str, str], label: str) -> set[str]:
    """Return every semantic role matching normalized `label`."""
    return {role for role, pattern in terms.items() if re.search(pattern, label)}


def _arr(values: list[str]) -> list[str]:
    """Return non-empty ClickHouse array parameter (sentinel when unresolved)."""
    return values if values else [_UNRESOLVED_SENTINEL]


def resolve_roles_from_summary(
    account_source_rows: list[tuple[str, str, int, int, int]],
) -> dict[str, dict[str, list[str]]]:
    """Resolve semantic account & journal roles from `(account, source, count, debits, credits)` tuples.

    Mirrors `forensics/ledger_roles.py` semantics purely in Python without a SQL engine,
    combining label vocabulary matching with debit/credit incidence inference so
    renamed charts of accounts and journals still route to every detector.
    """
    account_roles: dict[str, set[str]] = {}
    journal_roles: dict[str, set[str]] = {}
    by_journal: dict[str, list[tuple[str, int, int, int]]] = defaultdict(list)

    for account, journal, count, debits, credits in account_source_rows:
        acc_s = str(account or "").strip()
        jrn_s = str(journal or "").strip()
        if not acc_s:
            continue
        labels = _role_words(acc_s)
        cleaned = re.sub(r"^(?:source account )?(.+?) [0-9]+(?: \1)?$", r"\1", labels)
        roles = _match_role_terms(_ACCOUNT_ROLE_TERMS, cleaned) | _match_role_terms(_ACCOUNT_ROLE_TERMS, labels)
        if roles & {"inventory_adjustment", "tax"}:
            roles.discard("inventory")
        if "sales_tax" in roles:
            roles.discard("revenue")
        account_roles.setdefault(acc_s, set()).update(roles)
        if jrn_s:
            by_journal[jrn_s].append((acc_s, int(count), int(debits), int(credits)))

    for journal, rows in by_journal.items():
        j_words = _role_words(journal)
        roles = _match_role_terms(_JOURNAL_ROLE_TERMS, j_words)
        if "customer_receipts" in roles and "supplier_payments" in roles:
            roles.discard("supplier_payments")
        if "fixed_assets" in roles:
            roles.discard("fixed_assets")
        if not roles:
            side_counts: Counter[tuple[str, str]] = Counter()
            for acc_s, _cnt, debits, credits in rows:
                for role in account_roles.get(acc_s, ()):
                    side_counts[(role, "debit")] += debits
                    side_counts[(role, "credit")] += credits
            total = sum(cnt for _, cnt, _, _ in rows)
            for role, reqs in (
                ("supplier_invoices", (("payables", "credit"),)),
                ("supplier_payments", (("cash", "credit"), ("payables", "debit"))),
                ("customer_receipts", (("cash", "debit"), ("receivables", "credit"))),
                ("payroll", (("payroll_expense", "debit"),)),
                ("sales", (("receivables", "debit"), ("revenue", "credit"))),
                ("inventory", (("inventory_adjustment", "debit"), ("inventory", "credit"))),
                ("expense_claims", (("travel_expense", "debit"), ("cash", "credit"))),
            ):
                if total > 0 and all(side_counts[k] * 5 >= total for k in reqs):
                    roles.add(role)
            if len(roles) > 1:
                roles.clear()
        journal_roles[journal] = roles

    # Fallback: infer unlabeled accounts from debit/credit concentration in resolved journals
    for role, jrn_role, side_idx in (
        ("payables", "supplier_invoices", 3),
        ("receivables", "sales", 2),
        ("payroll_expense", "payroll", 2),
        ("revenue", "sales", 3),
        ("cash", "supplier_payments", 3),
    ):
        if any(role in roles for roles in account_roles.values()):
            continue
        votes: Counter[str] = Counter()
        for journal, rows in by_journal.items():
            if jrn_role in journal_roles.get(journal, ()):
                for row in rows:
                    if not account_roles.get(row[0]):
                        votes[row[0]] += row[side_idx]
        ranked = votes.most_common(2)
        if ranked and ranked[0][1] > 0 and (len(ranked) == 1 or ranked[0][1] >= 2 * ranked[1][1]):
            account_roles[ranked[0][0]].add(role)

    activity: Counter[str] = Counter()
    for rows in by_journal.values():
        for acc_s, cnt, _, _ in rows:
            activity[acc_s] += cnt
    for journal, rows in by_journal.items():
        if "sales" not in journal_roles.get(journal, ()):
            continue
        if not any("receivables" in account_roles.get(acc_s, ()) and debits for acc_s, _, debits, _ in rows):
            continue
        for acc_s, _, debits, credits in rows:
            if (
                not account_roles.get(acc_s)
                and credits > 0
                and credits >= 4 * max(1, debits)
                and credits * 5 >= activity[acc_s] * 4
            ):
                account_roles[acc_s].add("revenue")

    return {
        "account": {
            role: sorted(acc for acc, rset in account_roles.items() if role in rset)
            for role in _ACCOUNT_ROLE_TERMS
        },
        "journal": {
            role: sorted(jrn for jrn, rset in journal_roles.items() if role in rset)
            for role in _JOURNAL_ROLE_TERMS
        },
    }


def resolve_clickhouse_roles(client: Any, database: str, dataset: str) -> dict[str, dict[str, list[str]]]:
    """Query ClickHouse once (~25ms) to resolve all semantic account & journal roles for `dataset`."""
    rows = client.query(
        f"""
        SELECT
            account,
            source,
            count() AS cnt,
            countIf(debit > 0) AS debits,
            countIf(credit > 0) AS credits
        FROM {database}.ledger
        WHERE dataset = {{ds:String}}
        GROUP BY account, source
        ORDER BY account, source
        """,
        parameters={"ds": dataset},
    ).result_rows
    summary = [(str(r[0]), str(r[1]), int(r[2]), int(r[3]), int(r[4])) for r in rows]
    return resolve_roles_from_summary(summary)


def infer_ap_auto_review_limit(blank_p99: float, authority_limits: list[float]) -> float:
    """Derive the auto-3-way-match AP approval ceiling empirically from blank-approver invoices."""
    if blank_p99 <= 0:
        return 25000.0
    if blank_p99 < 5000.0:
        rounded = float(math.ceil(blank_p99 / 500.0) * 500.0)
    else:
        rounded = float(math.ceil(blank_p99 / 5000.0) * 5000.0)
    for lim in sorted(authority_limits):
        if lim >= blank_p99 and lim <= rounded * 1.15:
            return float(lim)
    return max(2500.0, min(100000.0, rounded))


_CANDIDATE_EXPENSE_LIMITS: tuple[float, ...] = (250.0, 500.0, 750.0, 1000.0, 1500.0, 2000.0)


def infer_expense_limit(
    authority_expense_limits: list[float],
    cliff_counts: list[tuple[float, int, int]],
) -> float:
    """Derive the expense second-approval ceiling from `authority_matrix` or a real density cliff.

    `cliff_counts` contains `(limit, below_band_count, above_band_count)` tuples for each
    candidate limit `L` comparing `[0.90*L, L)` against `[L, 1.10*L)`. A real approval limit
    creates a sharp drop (`below >= 15` and `below / max(1, above) >= 2.5`).
    """
    valid_auth = [lim for lim in authority_expense_limits if 100.0 <= lim <= 5000.0]
    if valid_auth:
        return float(min(valid_auth))
    best_lim: float | None = None
    best_score = 0.0
    for lim, below_cnt, above_cnt in cliff_counts:
        if below_cnt < 15:
            continue
        # Laplace smoothing (+10) prevents sparse upper-tail cutoffs (e.g. 20 vs 0 at 1M scale) from beating real cliffs
        ratio = below_cnt / (above_cnt + 10.0)
        if ratio >= 2.5:
            score = ratio * math.log1p(below_cnt)
            if score > best_score:
                best_score = score
                best_lim = float(lim)
    return best_lim if best_lim is not None else 500.0


@dataclass
class SchemeCandidate:
    """One scheme-level forensic lead produced purely from ClickHouse Cloud SQL."""

    lead_id: str
    family: str
    title: str
    entity: str
    signal_strength: float
    exposure: float
    entry_count: int
    diagnostic_entry: str
    backup_entry: str | None = None
    rationale: str = ""
    expected_proving_docs: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class AutoClearEvidence:
    """Zero-PBC false-positive elimination backed by explicit ClickHouse proof."""

    family: str
    entity: str
    reason: str
    evidence_count: int


def _stable_lead_id(dataset: str, merge_key: str) -> str:
    digest = hashlib.sha256(f"{dataset}|{merge_key}".encode("utf-8")).hexdigest()[:8]
    return f"L-{digest}"


def mine_schemes_clickhouse(dataset: str = "practice", db: str | None = None) -> dict[str, Any]:
    """Run all orthogonal ClickHouse Cloud detectors and return ranked schemes + auto-clears."""
    client = get_clickhouse_client()
    database = validate_sql_identifier(db or os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE, "database")
    t0 = time.perf_counter()

    candidates: list[SchemeCandidate] = []
    auto_clears: list[AutoClearEvidence] = []

    # Resolve CoA & journal roles dynamically from ClickHouse (zero hardcoded company labels)
    roles = resolve_clickhouse_roles(client, database, dataset)
    base_params: dict[str, Any] = {
        "ds": dataset,
        "ap_src": _arr(roles["journal"]["supplier_invoices"]),
        "cd_src": _arr(roles["journal"]["supplier_payments"]),
        "cr_src": _arr(roles["journal"]["customer_receipts"]),
        "exp_src": _arr(roles["journal"]["expense_claims"]),
        "gen_src": _arr(roles["journal"]["general"]),
        "inv_src": _arr(roles["journal"]["inventory"]),
        "pay_src": _arr(roles["journal"]["payroll"]),
        "sales_src": _arr(roles["journal"]["sales"]),
        "wire_src": _arr(sorted(set(roles["journal"]["general"]) | set(roles["journal"]["bank"]))),
        "bank_src": _arr(roles["journal"]["bank"]),
        "funding_src": _arr(sorted(
            set(roles["journal"]["general"]) | set(roles["journal"]["bank"]) | set(roles["journal"]["treasury"])
        )),
        "sod_src": _arr(
            sorted(
                set(roles["journal"]["general"])
                | set(roles["journal"]["bank"])
                | set(roles["journal"]["property"])
                | set(roles["journal"]["treasury"])
                | set(roles["journal"]["supplier_invoices"])
                | set(roles["journal"]["supplier_payments"])
            )
        ),
        "sys_src": _arr(
            sorted(
                set(roles["journal"]["customer_receipts"])
                | set(roles["journal"]["bank"])
                | set(roles["journal"]["payroll"])
            )
        ),
        "wages_acc": _arr(roles["account"]["payroll_expense"]),
        "inv_adj_acc": _arr(roles["account"]["inventory_adjustment"]),
        "rev_acc": _arr(roles["account"]["revenue"]),
        "travel_acc": _arr(roles["account"]["travel_expense"]),
        "nontravel_acc": _arr(roles["account"]["non_travel_expense"]),
        "ar_acc": _arr(roles["account"]["receivables"]),
        "cash_acc": _arr(roles["account"]["cash"]),
        "payables_acc": _arr(roles["account"]["payables"]),
        "fa_acc": _arr(roles["account"]["fixed_assets"]),
        "accum_depr_acc": _arr(roles["account"]["accum_depr"]),
        "prop_src": _arr(sorted(set(roles["journal"]["property"]) | set(roles["journal"]["general"]))),
    }

    def q(sql: str, extra_params: dict[str, Any] | None = None) -> list[tuple[Any, ...]]:
        merged = {**base_params, **(extra_params or {})}
        referenced = set(_PARAM_REF_RE.findall(sql))
        params = {k: v for k, v in merged.items() if k in referenced}
        return client.query(sql.replace("{db}", database), parameters=params).result_rows

    # Derive dynamic fiscal year from the dataset itself (never hardcode 2025/2026!)
    fy_row = q("SELECT toYear(quantileExact(0.5)(posting_date)) FROM {db}.ledger WHERE dataset = {ds:String}")
    fy_year = int(fy_row[0][0]) if fy_row and fy_row[0][0] else 2025
    fy_start = f"{fy_year}-01-01"
    fy_dec_cut = f"{fy_year}-12-20"
    fy_end = f"{fy_year}-12-31"
    next_yr_start = f"{fy_year + 1}-01-01"

    # Derive dynamic expense-claim and auto-3-way-match review thresholds
    exp_auth_rows = q(
        """
        SELECT DISTINCT toFloat64OrZero(replaceAll(approval_limit, ',', '')) AS lim
        FROM {db}.authority_matrix
        WHERE dataset = {ds:String}
          AND (positionCaseInsensitive(scope, 'expense') > 0 OR positionCaseInsensitive(scope, 'travel') > 0)
          AND toFloat64OrZero(replaceAll(approval_limit, ',', '')) BETWEEN 100 AND 5000
        """
    )
    cliff_selects = ", ".join(
        f"countIf(amt >= {lim * 0.90:.2f} AND amt < {lim:.2f}) AS b_{int(lim)}, "
        f"countIf(amt >= {lim:.2f} AND amt < {lim * 1.10:.2f}) AS a_{int(lim)}"
        for lim in _CANDIDATE_EXPENSE_LIMITS
    )
    exp_cliff_row = q(
        f"""
        WITH ec AS (
            SELECT entry_number, round(sum(debit), 2) AS amt
            FROM {{db}}.ledger
            WHERE dataset = {{ds:String}} AND source IN {{exp_src:Array(String)}} AND debit > 0
            GROUP BY entry_number
        )
        SELECT {cliff_selects} FROM ec
        """
    )
    cliff_counts: list[tuple[float, int, int]] = []
    if exp_cliff_row:
        row0 = exp_cliff_row[0]
        for idx, lim in enumerate(_CANDIDATE_EXPENSE_LIMITS):
            cliff_counts.append((lim, int(row0[2 * idx] or 0), int(row0[2 * idx + 1] or 0)))
    expense_limit = infer_expense_limit(
        [float(r[0]) for r in exp_auth_rows if r[0]],
        cliff_counts,
    )
    exp_near_lo = round(expense_limit * 0.80, 2)
    exp_tight_lo = round(expense_limit * 0.90, 2)
    exp_hi = round(expense_limit - 0.01, 2)

    ap_blank_row = q(
        """
        WITH ap AS (
            SELECT entry_number, any(approver) AS appr, sum(credit) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0
            GROUP BY entry_number
        )
        SELECT quantileExact(0.99)(amt) FROM ap WHERE appr = ''
        """
    )
    auth_lim_all_rows = q(
        """
        SELECT DISTINCT toFloat64OrZero(replaceAll(approval_limit, ',', '')) AS lim
        FROM {db}.authority_matrix
        WHERE dataset = {ds:String} AND toFloat64OrZero(replaceAll(approval_limit, ',', '')) BETWEEN 2500 AND 100000
        ORDER BY lim ASC
        """
    )
    auth_limits_all = [float(r[0]) for r in auth_lim_all_rows if r[0]]
    ap_auto_review_limit = infer_ap_auto_review_limit(
        float(ap_blank_row[0][0] or 0.0) if ap_blank_row else 0.0,
        auth_limits_all,
    )

    # ------------------------------------------------------------------
    # FAMILY 1: Ghost / Unlisted & Post-Termination Payroll (Excludes Legal Severance)
    # ------------------------------------------------------------------
    unlisted_payroll = q(
        """
        WITH p AS (
            SELECT
                extract(memo, 'employee ([A-Za-z0-9_-]+)') AS emp_no,
                entry_number,
                posting_date,
                sum(debit) AS gross
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {pay_src:Array(String)} AND debit > 0
            GROUP BY emp_no, entry_number, posting_date
        )
        SELECT
            p.emp_no,
            count() AS slips,
            min(p.posting_date) AS first_dt,
            max(p.posting_date) AS last_dt,
            round(sum(p.gross), 2) AS tot_gross,
            argMin(p.entry_number, p.posting_date) AS first_entry,
            argMax(p.entry_number, p.posting_date) AS last_entry
        FROM p
        WHERE p.emp_no != ''
          AND p.emp_no NOT IN (SELECT employee_no FROM {db}.staff WHERE dataset = {ds:String})
        GROUP BY p.emp_no
        ORDER BY tot_gross DESC
        """
    )
    for emp_no, slips, first_dt, last_dt, tot_gross, first_ent, last_ent in unlisted_payroll:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"ghost_unlisted_payroll|{emp_no}"),
                family="F1_ghost_payroll",
                title=f"Ghost payroll employee absent from staff directory (#{emp_no})",
                entity=f"Employee #{emp_no} (NOT in staff-directory.csv)",
                signal_strength=99.5,
                exposure=float(tot_gross),
                entry_count=int(slips),
                diagnostic_entry=str(first_ent),
                backup_entry=str(last_ent) if last_ent != first_ent else None,
                rationale=f"Employee #{emp_no} received {slips} payroll run(s) ({first_dt}..{last_dt}, ${float(tot_gross):,.2f}) despite having NO row in staff-directory.csv.",
                expected_proving_docs=("personnel_file", "entry_change_history", "account_holder", "entry_correspondence"),
                metadata={"employee_no": emp_no},
            )
        )

    payroll_rows = q(
        """
        WITH p AS (
            SELECT
                extract(memo, 'employee ([A-Za-z0-9_-]+)') AS emp_no,
                entry_number,
                posting_date,
                any(memo) AS m,
                sum(debit) AS gross,
                max(positionCaseInsensitive(memo, 'final pay') > 0) AS is_final,
                max(positionCaseInsensitive(memo, 'severance') > 0) AS is_sev
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {pay_src:Array(String)} AND debit > 0
            GROUP BY emp_no, entry_number, posting_date
        ),
        final_dts AS (
            SELECT emp_no, min(posting_date) AS final_dt
            FROM p WHERE is_final = 1 AND emp_no != ''
            GROUP BY emp_no
        ),
        post_final AS (
            SELECT
                p.emp_no,
                f.final_dt,
                countIf(p.is_sev = 0) AS reg_post_cnt,
                countIf(p.is_sev = 1) AS sev_post_cnt,
                round(sumIf(p.gross, p.is_sev = 0), 2) AS reg_post_amt,
                argMinIf(p.entry_number, p.posting_date, p.is_sev = 0) AS first_post_entry,
                argMaxIf(p.entry_number, p.posting_date, p.is_sev = 0) AS last_post_entry
            FROM p
            JOIN final_dts f ON p.emp_no = f.emp_no
            WHERE p.posting_date > f.final_dt
            GROUP BY p.emp_no, f.final_dt
        )
        SELECT
            pf.emp_no, s.name, s.title, s.department, s.manager,
            pf.final_dt, pf.reg_post_cnt, pf.sev_post_cnt, pf.reg_post_amt,
            pf.first_post_entry, pf.last_post_entry
        FROM post_final pf
        LEFT JOIN {db}.staff s ON s.dataset = {ds:String} AND s.employee_no = pf.emp_no
        ORDER BY pf.reg_post_amt DESC
        """
    )
    for emp_no, name, title, dept, mgr, final_dt, reg_cnt, sev_cnt, reg_amt, first_ent, last_ent in payroll_rows:
        if int(reg_cnt) == 0 and int(sev_cnt) > 0:
            auto_clears.append(
                AutoClearEvidence(
                    family="ghost_payroll",
                    entity=f"{name or emp_no} ({emp_no})",
                    reason=f"All {sev_cnt} post-final-pay entries explicitly marked legal 'severance'.",
                    evidence_count=int(sev_cnt),
                )
            )
            continue
        if int(reg_cnt) > 0:
            candidates.append(
                SchemeCandidate(
                    lead_id=_stable_lead_id(dataset, f"ghost_payroll|{emp_no}"),
                    family="F1_ghost_payroll",
                    title=f"Payroll after a final-pay entry ({name or emp_no})",
                    entity=f"{name or emp_no} (#{emp_no}, mgr={mgr})",
                    signal_strength=92.0 if int(reg_cnt) >= 3 else 88.0,
                    exposure=float(reg_amt),
                    entry_count=int(reg_cnt),
                    diagnostic_entry=str(first_ent),
                    backup_entry=str(last_ent) if last_ent != first_ent else None,
                    rationale=(
                        f"{reg_cnt} non-severance payroll entries totaling ${float(reg_amt):,.2f} followed final pay on {final_dt}. "
                        "Check personnel records for current employment status."
                    ),
                    expected_proving_docs=("entry_change_history", "personnel_file", "account_holder", "entry_correspondence"),
                    metadata={"employee_no": emp_no, "manager": mgr, "final_dt": str(final_dt)},
                )
            )

    # Zero-variance inflated ghost hourly employees (e.g. exact same inflated gross every month while peers in same job title vary!)
    zv_payroll = q(
        """
        WITH p AS (
            SELECT
                extract(memo, 'employee ([A-Za-z0-9_-]+)') AS emp_no,
                entry_number,
                posting_date,
                round(sum(debit), 2) AS gross
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {pay_src:Array(String)} AND debit > 0
            GROUP BY emp_no, entry_number, posting_date
        ),
        per_e AS (
            SELECT
                p.emp_no,
                s.name,
                s.title,
                s.department,
                s.site,
                count() AS slips,
                round(avg(p.gross), 2) AS avg_g,
                round(stddevPop(p.gross), 2) AS sd_g,
                round(sum(p.gross), 2) AS tot,
                argMin(p.entry_number, p.posting_date) AS first_ent,
                argMax(p.entry_number, p.posting_date) AS last_ent
            FROM p
            JOIN {db}.staff s ON s.dataset = {ds:String} AND s.employee_no = p.emp_no
            WHERE p.emp_no != ''
            GROUP BY p.emp_no, s.name, s.title, s.department, s.site
            HAVING slips >= 5
        ),
        title_stats AS (
            SELECT
                title,
                count() AS peers,
                quantileExact(0.5)(sd_g) AS med_sd,
                quantileExact(0.5)(avg_g) AS med_pay
            FROM per_e
            GROUP BY title
            HAVING peers >= 5 AND med_sd >= 20
        )
        SELECT
            e.emp_no, e.name, e.title, e.department, e.site, e.slips,
            e.avg_g, ts.med_pay, e.sd_g, ts.med_sd, e.tot, e.first_ent, e.last_ent
        FROM per_e e
        JOIN title_stats ts ON ts.title = e.title
        WHERE e.sd_g < 1.0 AND e.avg_g >= ts.med_pay * 1.45
        ORDER BY e.avg_g / nullIf(ts.med_pay, 0) DESC
        LIMIT 4
        """
    )
    if zv_payroll:
        tot_zv = sum(float(r[10]) for r in zv_payroll)
        top_zv = zv_payroll[0]
        zv_names = [f"{r[1]} (#{r[0]}, {r[2]}, ${float(r[6]):,.2f} vs peer ${float(r[7]):,.2f})" for r in zv_payroll]
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"ghost_zero_var_payroll|{top_zv[0]}"),
                family="F1_ghost_payroll",
                title=f"Zero-variance inflated hourly ghost payroll ({len(zv_payroll)} staff: {top_zv[1]})",
                entity="; ".join(zv_names[:2]),
                signal_strength=99.2,
                exposure=round(tot_zv, 2),
                entry_count=sum(int(r[5]) for r in zv_payroll),
                diagnostic_entry=str(top_zv[12]),
                backup_entry=str(zv_payroll[1][12]) if len(zv_payroll) > 1 else str(top_zv[11]),
                rationale=(
                    f"{len(zv_payroll)} hourly-title employee(s) paid identical zero-variance gross every run "
                    f"(sd=$0 vs title peer median sd=${float(top_zv[9]):,.2f}) at {float(top_zv[6])/float(top_zv[7]):.2f}x peer median pay: "
                    + "; ".join(zv_names[:3])
                ),
                expected_proving_docs=("personnel_file", "entry_change_history", "account_holder", "entry_correspondence"),
                metadata={"employee_nos": [str(r[0]) for r in zv_payroll], "entries": [str(r[12]) for r in zv_payroll]},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 2: Altered-Ref Double-Paid AP Invoices (Excludes Cash-Refunded & Unpaid)
    # ------------------------------------------------------------------
    dup_rows = q(ALTERED_DUPLICATE_PAYMENTS_SQL)
    # Group suppliers by the recorded preparer of the later invoice in each pair.
    altered_by_prep: dict[str, list[tuple[Any, ...]]] = {}
    for row in dup_rows:
        sup, prep, tot_p, alt_p, ref_p, _, qualifying_pairs, qualifies_supplier = row
        if int(ref_p) >= int(tot_p):
            auto_clears.append(
                AutoClearEvidence(
                    family="double_paid_invoice",
                    entity=f"{sup} ({prep})" if prep else str(sup),
                    reason=f"Cash Receipts match the later invoices by refund reference and amount in all {tot_p} pairs.",
                    evidence_count=int(ref_p),
                )
            )
            continue
        if qualifying_pairs and qualifies_supplier:
            altered_by_prep.setdefault(str(prep), []).append(row)
        elif int(alt_p) == 0:
            auto_clears.append(
                AutoClearEvidence(
                    family="double_paid_invoice",
                    entity=f"{sup} ({prep})" if prep else str(sup),
                    reason=f"Same-amount invoices have unrelated invoice numbers ({tot_p} pairs).",
                    evidence_count=int(tot_p),
                )
            )

    for prep, rows in sorted(altered_by_prep.items(), key=lambda kv: sum(float(r[5]) for r in kv[1]), reverse=True):
        evidence = sorted(
            ((pair, str(row[0])) for row in rows for pair in row[6]),
            reverse=True,
        )
        (_, diagnostic_entry, original_ref, duplicate_ref), supplier = evidence[0]
        entries = list(dict.fromkeys(pair[1] for pair, _ in evidence))
        total_cluster_amt = sum(float(r[5]) for r in rows)
        total_altered = len(evidence)
        sup_names = [str(r[0]) for r in rows]
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"altered_dup_cluster|{prep}"),
                family="F2_altered_double_paid_ap",
                title=f"Altered-ref double-paid AP cluster ({len(rows)} suppliers via {prep})",
                entity=supplier + (f" (+{len(rows)-1} sibling suppliers)" if len(rows) > 1 else ""),
                signal_strength=97.0 if total_altered >= 5 else 95.2,
                exposure=round(total_cluster_amt, 2),
                entry_count=len(entries),
                diagnostic_entry=diagnostic_entry,
                backup_entry=entries[1] if len(entries) > 1 else None,
                rationale=(
                    f"{total_altered} altered-ref double-paid invoice pairs across {len(rows)} supplier(s) "
                    f"({', '.join(sup_names[:4])}) with ${total_cluster_amt:,.2f} in same-amount payments under review. "
                    "Each invoice matches its own disbursement by supplier, reference and amount on or after posting. "
                    f"Largest qualifying pair: {original_ref} followed by {duplicate_ref}. "
                    f"Pull 1 entry first to check if 1 actor spans sibling suppliers."
                ),
                expected_proving_docs=("entry_change_history", "entry_correspondence", "account_holder"),
                metadata={"suppliers": sup_names, "ledger_preparer_trap": prep, "entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 3: Off-Payroll General Journal Wages / Relocation Allowances
    # ------------------------------------------------------------------
    gw_rows = q(
        """
        SELECT
            entry_number, posting_date, preparer, approver,
            round(debit, 2) AS amt, memo
        FROM {db}.ledger
        WHERE dataset = {ds:String} AND source IN {gen_src:Array(String)} AND account IN {wages_acc:Array(String)} AND debit > 0
        ORDER BY amt DESC
        """
    )
    if gw_rows:
        tot_gw = sum(float(r[4]) for r in gw_rows)
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, "general_wages_off_payroll"),
                family="F3_off_payroll_wages",
                title=f"Off-payroll General journal wage wires ({len(gw_rows)} entries)",
                entity=", ".join(str(r[5]).replace("Wire payment - ", "")[:28] for r in gw_rows[:3]),
                signal_strength=93.0,
                exposure=round(tot_gw, 2),
                entry_count=len(gw_rows),
                diagnostic_entry=str(gw_rows[0][0]),
                backup_entry=str(gw_rows[1][0]) if len(gw_rows) > 1 else None,
                rationale=(
                    f"Only {len(gw_rows)} General journal entries hit WAGES 001 outside Payroll source "
                    f"(${tot_gw:,.2f}, largest {gw_rows[0][0]}: '{gw_rows[0][5]}')."
                ),
                expected_proving_docs=("entry_correspondence", "account_holder", "personnel_file", "payment_instruction"),
                metadata={"entries": [str(r[0]) for r in gw_rows]},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 4: Inventory Shrinkage / Persistent Multi-Quarter & Spike Write-Downs
    # ------------------------------------------------------------------
    inv_rows = q(
        """
        WITH adj AS (
            SELECT
                entry_number,
                posting_date,
                if(extract(memo, '([A-Za-z]{2,8}[-_][0-9]{2,4})$') != '', extract(memo, '([A-Za-z]{2,8}[-_][0-9]{2,4})$'), preparer) AS site,
                round(debit, 2) AS wr_down,
                memo
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {inv_src:Array(String)}
              AND (
                  account IN {inv_adj_acc:Array(String)}
                  OR positionCaseInsensitive(memo, 'write-off') > 0
                  OR positionCaseInsensitive(memo, 'writeoff') > 0
                  OR positionCaseInsensitive(memo, 'stock count') > 0
              )
              AND debit > 0
        ),
        stats AS (
            SELECT avg(wr_down) AS mu, stddevPop(wr_down) AS sd FROM adj
        )
        SELECT
            a.entry_number, a.posting_date, a.site, a.wr_down,
            round((a.wr_down - s.mu) / nullIf(s.sd, 0), 2) AS z_score,
            a.memo
        FROM adj a CROSS JOIN stats s
        WHERE (a.wr_down - s.mu) / nullIf(s.sd, 0) >= 1.8
        ORDER BY z_score DESC
        LIMIT 2
        """
    )
    seen_inv_sites: set[str] = set()
    for eno, dt, site, amt, z, memo in inv_rows:
        seen_inv_sites.add(str(site))
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"inventory_shrink|{eno}"),
                family="F4_inventory_shrinkage",
                title=f"Inventory stock count write-down outlier ({site}, z={z})",
                entity=f"{site} ({memo})",
                signal_strength=min(90.0, 82.0 + float(z) * 1.5),
                exposure=float(amt),
                entry_count=1,
                diagnostic_entry=str(eno),
                rationale=f"{memo} on {dt} wrote down ${float(amt):,.2f} (z={z} sigma above company site-quarter mean).",
                expected_proving_docs=("stock_count", "inventory_movement", "entry_correspondence"),
                metadata={"site": site, "z_score": float(z)},
            )
        )

    cum_inv_rows = q(
        """
        WITH per_site AS (
            SELECT
                extract(memo, '([A-Za-z]{2,8}[-_][0-9]{2,4})$') AS site,
                countIf(debit > 0) AS wd_cnt,
                countIf(credit > 0) AS wu_cnt,
                round(sum(debit) - sum(credit), 2) AS net_shrink,
                argMaxIf(entry_number, debit, debit > 0) AS best_entry,
                argMinIf(entry_number, debit, debit > 0) AS second_entry,
                arraySort(groupUniqArrayIf(entry_number, debit > 0)) AS write_down_entries
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {inv_src:Array(String)} AND account IN {inv_adj_acc:Array(String)}
            GROUP BY site
        )
        SELECT site, wd_cnt, wu_cnt, net_shrink, best_entry, second_entry, write_down_entries
        FROM per_site
        WHERE site != '' AND wd_cnt >= 3 AND wu_cnt = 0 AND net_shrink >= 10000
        ORDER BY net_shrink DESC
        LIMIT 2
        """
    )
    for site, wd_cnt, wu_cnt, net_shrink, best_ent, sec_ent, entries in cum_inv_rows:
        if str(site) in seen_inv_sites:
            continue
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"inventory_cum_shrink|{site}"),
                family="F4_inventory_shrinkage",
                title=f"Persistent one-way inventory write-downs ({site}, {wd_cnt} qtrs)",
                entity=f"{site} (0 write-ups across {wd_cnt} write-downs)",
                signal_strength=94.2,
                exposure=float(net_shrink),
                entry_count=int(wd_cnt),
                diagnostic_entry=str(best_ent),
                backup_entry=str(sec_ent) if sec_ent and sec_ent != best_ent else None,
                rationale=f"{site} booked {wd_cnt} consecutive write-downs with zero write-ups totaling ${float(net_shrink):,.2f} net shrinkage.",
                expected_proving_docs=("stock_count", "inventory_movement", "entry_correspondence"),
                metadata={"site": site, "wd_cnt": int(wd_cnt), "entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 5: Year-End Revenue Cutoff & January Reversals (Dynamic Fiscal Year)
    # ------------------------------------------------------------------
    cutoff_rows = q(
        """
        WITH invoices AS (
            SELECT
                entry_number AS inv_entry,
                posting_date AS inv_date,
                document_number AS inv_no,
                extract(memo, 'SR ([0-9]+)') AS sr,
                trim(extract(memo, '^(.+?) inv ')) AS cust,
                round(sum(credit), 2) AS rev
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {sales_src:Array(String)} AND account IN {rev_acc:Array(String)}
              AND posting_date >= subtractDays(toDate({next_yr_start:String}), 45)
              AND posting_date < addMonths(toDate({next_yr_start:String}), 1) AND credit > 0
            GROUP BY inv_entry, inv_date, inv_no, sr, cust
            HAVING cust != '' AND inv_no != ''
        ),
        post_close_credits AS (
            SELECT
                entry_number AS cn_entry,
                posting_date AS cn_date,
                trim(extract(memo, '^(.+?) credit note')) AS cust,
                round(sum(debit), 2) AS cn_amt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {sales_src:Array(String)} AND account IN {rev_acc:Array(String)}
              AND posting_date >= toDate({next_yr_start:String}) AND debit > 0
              AND posting_date < addMonths(toDate({next_yr_start:String}), 1)
            GROUP BY cn_entry, cn_date, cust
            HAVING cust != ''
        ),
        matches AS (
            SELECT
                i.inv_entry AS inv_entry, i.inv_no AS inv_no, i.inv_date AS inv_date,
                i.sr AS sr, i.cust AS cust, c.cn_entry AS cn_entry, c.cn_amt AS cn_amt,
                count() OVER (PARTITION BY c.cn_entry) AS matching_invoices,
                count() OVER (PARTITION BY i.inv_entry) AS matching_credits
            FROM invoices i
            JOIN post_close_credits c ON i.cust = c.cust AND i.rev = c.cn_amt
            WHERE dateDiff('day', i.inv_date, c.cn_date) BETWEEN 0 AND 45
        ),
        shipped_before_close AS (
            SELECT DISTINCT extract(memo, '(?i)for[[:space:]]+([^[:space:],;]+)') AS inv_no
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {inv_src:Array(String)}
              AND posting_date <= toDate({fy_end:String})
              AND positionCaseInsensitive(memo, 'shipment') > 0
        ),
        by_customer AS (
            SELECT
                cust,
                count() AS matched_cnt,
                sum(cn_amt) AS jan_rev_amt,
                argMax((inv_entry, cn_entry, sr), (cn_amt, inv_entry)) AS best_pair,
                arraySort(arrayDistinct(arrayFlatten(groupArray([inv_entry, cn_entry])))) AS matched_entries
            FROM matches
            WHERE matching_invoices = 1 AND matching_credits = 1
              AND inv_date BETWEEN toDate({fy_dec_cut:String}) AND toDate({fy_end:String})
              AND inv_no NOT IN (SELECT inv_no FROM shipped_before_close)
            GROUP BY cust
            ORDER BY jan_rev_amt DESC, cust
            LIMIT 5
        )
        SELECT
            c.cust, c.matched_cnt, c.jan_rev_amt,
            c.best_pair.1 AS dec_entry, c.best_pair.2 AS jan_cn_entry, c.best_pair.3 AS sr_emp,
            s.name AS rep_name, c.matched_entries
        FROM by_customer c
        LEFT ANY JOIN {db}.staff s ON s.dataset = {ds:String} AND s.employee_no = c.best_pair.3
        ORDER BY c.jan_rev_amt DESC, c.cust
        """,
        {"fy_dec_cut": fy_dec_cut, "fy_end": fy_end, "next_yr_start": next_yr_start},
    )
    if cutoff_rows:
        top_c = cutoff_rows[0]
        tot_jan = sum(float(r[2]) for r in cutoff_rows)
        matched_count = sum(int(r[1]) for r in cutoff_rows)
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"rev_cutoff|{top_c[5] or top_c[0]}"),
                family="F5_revenue_cutoff",
                title=f"Possible year-end invoice reversals ({len(cutoff_rows)} customers)",
                entity=f"{top_c[0]} (rep {top_c[6] or top_c[5]})",
                signal_strength=91.0,
                exposure=round(tot_jan, 2),
                entry_count=matched_count,
                diagnostic_entry=str(top_c[3]),
                backup_entry=str(top_c[4]),
                rationale=(
                    f"{matched_count} late-year invoices uniquely match post-close credits by customer and full revenue "
                    f"amount (${tot_jan:,.2f}). No matching pre-close shipment was found in the inventory ledger. "
                    f"Largest customer total: {top_c[0]} (${float(top_c[2]):,.2f})."
                ),
                expected_proving_docs=("dispatch_record", "sales_order", "contract_file", "bonus_plan_statement", "entry_correspondence"),
                metadata={
                    "customers": [str(r[0]) for r in cutoff_rows],
                    "entries": sorted({entry for row in cutoff_rows for entry in row[7]}),
                },
            )
        )

    # A linked post-close shipment can expose cut-off issues without a credit
    # note. Review the last few days as one close-control population. For
    # earlier manual invoices, require repetition under the same preparer.
    late_shipments = q(
        """
        WITH late_invoices AS (
            SELECT
                entry_number AS invoice_entry, posting_date AS invoice_date,
                upperUTF8(trim(document_number)) AS reference, sum(credit) AS revenue,
                argMax((preparer_id, preparer), (credit, preparer_id, preparer)) AS actor
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {sales_src:Array(String)}
              AND account IN {rev_acc:Array(String)} AND credit > 0
              AND posting_date BETWEEN toDate({fy_dec_cut:String}) AND toDate({fy_end:String})
            GROUP BY invoice_entry, invoice_date, reference
            HAVING reference != ''
        ), unique_invoices AS (
            SELECT reference, any(invoice_entry) AS invoice_entry,
                   any(invoice_date) AS invoice_date, any(revenue) AS revenue,
                   any(actor) AS actor
            FROM late_invoices
            GROUP BY reference
            HAVING count() = 1
        ), shipments AS (
            SELECT
                upperUTF8(extract(memo, '(?i)(?:^|[[:space:]])for[[:space:]]+([^[:space:],;]+)')) AS reference,
                min(posting_date) AS ship_date,
                argMin(entry_number, (posting_date, entry_number)) AS shipment_entry
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {inv_src:Array(String)}
              AND positionCaseInsensitive(memo, 'shipment') > 0
            GROUP BY reference
            HAVING reference != ''
        )
        SELECT
            i.invoice_date >= subtractDays(toDate({fy_end:String}), {close_review_days:UInt8} - 1) AS near_close,
            if(near_close, tuple('', ''), i.actor) AS cohort,
            sum(i.revenue) AS total_revenue,
            arrayReverseSort(groupUniqArray((
                i.revenue, i.invoice_entry, i.invoice_date, i.reference, s.shipment_entry, s.ship_date
            ))) AS pairs
        FROM unique_invoices i
        INNER JOIN shipments s ON i.reference = s.reference
        WHERE s.ship_date >= toDate({next_yr_start:String})
          AND s.ship_date < addMonths(toDate({next_yr_start:String}), 1)
          AND i.invoice_entry NOT IN {matched_cutoff_entries:Array(String)}
          AND lower(trim(i.actor.2)) NOT IN ('', 'system')
        GROUP BY near_close, cohort
        HAVING near_close OR uniqExact(i.invoice_date) >= 2
        ORDER BY near_close DESC, total_revenue DESC, cohort
        LIMIT 3
        """,
        {
            "fy_dec_cut": fy_dec_cut, "fy_end": fy_end, "next_yr_start": next_yr_start,
            "close_review_days": FISCAL_CLOSE_REVIEW_DAYS,
            "matched_cutoff_entries": sorted({entry for row in cutoff_rows for entry in row[7]}),
        },
    )
    for near_close, cohort, revenue, pairs in late_shipments:
        _, invoice, invoice_date, reference, shipment, ship_date = pairs[0]
        entries = sorted({entry for _, inv, _, _, ship, _ in pairs for entry in (inv, ship)})
        subject = "Fiscal-year close" if near_close else cohort[1]
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"rev_cutoff_shipment|{invoice}"),
                family="F5_revenue_cutoff",
                title=f"Year-end invoices shipped after close ({len(pairs)} invoices)",
                entity=subject,
                signal_strength=89.5 if near_close else 89.0,
                exposure=float(revenue),
                entry_count=len(entries),
                diagnostic_entry=invoice,
                backup_entry=shipment,
                rationale=(
                    f"{subject}: {len(pairs)} invoices totaling {float(revenue):,.2f} posted before close "
                    f"with first shipments after close. Invoice {reference} posted on {invoice_date} "
                    f"and its first linked inventory shipment posted on {ship_date}."
                ),
                expected_proving_docs=("dispatch_record", "sales_order", "contract_file", "entry_correspondence"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 6: Non-Allowance Expense Fraud (Excludes Whole-Dollar POL-EXP!)
    # ------------------------------------------------------------------
    exp_rows = q(
        """
        WITH ec AS (
            SELECT
                entry_number,
                posting_date,
                preparer,
                preparer_id,
                round(sum(debit), 2) AS amt,
                anyIf(approver, approver != '') AS reviewer,
                max(account IN {travel_acc:Array(String)}) AS is_travel,
                max(account IN {nontravel_acc:Array(String)} OR NOT (account IN {travel_acc:Array(String)})) AS is_non_travel
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {exp_src:Array(String)} AND debit > 0
            GROUP BY entry_number, posting_date, preparer, preparer_id
        ),
        claim_controls AS (
            SELECT *,
                is_travel AND reviewer != '' AND amt BETWEEN {exp_tight_lo:Float64} AND {exp_hi:Float64}
                    AS travel_below_review
            FROM ec
        ),
        per_emp AS (
            SELECT
                ec.preparer AS emp,
                any(s.title) AS title,
                any(s.department) AS dept,
                count() AS total_claims,
                countIf(ec.amt = floor(ec.amt) AND ec.amt BETWEEN {exp_near_lo:Float64} AND {exp_hi:Float64}) AS whole_near_500,
                countIf(ec.amt != floor(ec.amt) AND ec.amt BETWEEN {exp_tight_lo:Float64} AND {exp_hi:Float64}) AS frac_450_500,
                countIf(ec.amt != floor(ec.amt) AND ec.amt BETWEEN {exp_near_lo:Float64} AND {exp_hi:Float64}) AS frac_near_500,
                arraySort(groupUniqArrayIf(
                    ec.entry_number, ec.amt != floor(ec.amt) AND ec.amt BETWEEN {exp_tight_lo:Float64} AND {exp_hi:Float64}
                )) AS frac_claim_entries,
                round(sumIf(ec.amt, NOT (ec.amt = floor(ec.amt) AND ec.amt BETWEEN {exp_near_lo:Float64} AND {exp_hi:Float64} AND ec.is_travel = 1)), 2) AS non_allow_tot,
                argMaxIf(ec.entry_number, ec.amt, ec.amt != floor(ec.amt) AND ec.amt BETWEEN {exp_tight_lo:Float64} AND {exp_hi:Float64}) AS best_frac_entry,
                argMaxIf(ec.entry_number, ec.amt, ec.is_non_travel = 1) AS best_non_travel_entry,
                uniqExactIf(ec.posting_date, ec.travel_below_review) AS repeated_travel_dates,
                uniqExactIf(ec.amt, ec.travel_below_review) AS repeated_travel_amounts,
                uniqExactIf(ec.reviewer, ec.travel_below_review) AS travel_reviewers,
                arrayReverseSort(groupUniqArrayIf((ec.amt, ec.entry_number), ec.travel_below_review)) AS approved_travel
            FROM claim_controls ec
            LEFT JOIN {db}.staff s ON s.dataset = {ds:String} AND s.person_id = ec.preparer_id
            GROUP BY ec.preparer
        ),
        peer_stats AS (
            SELECT dept, avg(non_allow_tot) AS dept_avg, stddevPop(non_allow_tot) AS dept_sd
            FROM per_emp GROUP BY dept
        ),
        company_base AS (
            SELECT
                quantileExact(0.5)(100.0 * frac_450_500 / nullIf(total_claims, 0)) AS med_frac_450_pct,
                quantileExact(0.5)(frac_near_500) AS med_frac_near_500,
                quantileExact(0.5)(total_claims) AS median_claimant_volume
            FROM per_emp
            WHERE total_claims >= 5
        )
        SELECT
            p.emp, p.title, p.dept, p.total_claims, p.whole_near_500, p.frac_near_500,
            p.frac_450_500,
            round(100.0 * p.frac_450_500 / nullIf(p.total_claims, 0), 1) AS frac_450_pct,
            p.non_allow_tot,
            round((p.non_allow_tot - ps.dept_avg) / nullIf(ps.dept_sd, 0), 2) AS peer_z,
            p.best_frac_entry, p.best_non_travel_entry, p.frac_claim_entries,
            round(cb.med_frac_450_pct, 1) AS co_med_frac_pct,
            cb.med_frac_near_500 AS co_med_frac_near,
            p.repeated_travel_dates >= 3 AND p.repeated_travel_amounts >= 3
                AND p.travel_reviewers = 1
                AND 4 * p.total_claims <= cb.median_claimant_volume
                AND 5 * length(p.approved_travel) >= 4 * p.total_claims AS concentrates_below_review,
            p.approved_travel
        FROM per_emp p
        JOIN peer_stats ps ON ps.dept = p.dept
        CROSS JOIN company_base cb
        ORDER BY concentrates_below_review DESC,
                 (p.frac_450_500 >= 3 AND (100.0 * p.frac_450_500 / nullIf(p.total_claims, 0)) >= cb.med_frac_450_pct + 25.0) DESC,
                 peer_z DESC, p.frac_450_500 DESC
        LIMIT 12
        """,
        {"exp_near_lo": exp_near_lo, "exp_tight_lo": exp_tight_lo, "exp_hi": exp_hi},
    )
    for (
        emp, title, dept, tot_c, whole_n, frac_n, frac450, frac450_pct, non_allow_tot,
        peer_z, best_frac, best_nt, frac_claim_entries, co_med_pct, co_med_near,
        concentrates_below_review, approved_travel,
    ) in exp_rows:
        if int(whole_n) >= 10 and int(frac_n) == 0:
            auto_clears.append(
                AutoClearEvidence(
                    family="expense_structuring",
                    entity=f"{emp} ({title})",
                    reason=f"{whole_n} whole-dollar travel claims under $500 with 0 fractional near-limit claims (POL-EXP daily travel allowance pattern).",
                    evidence_count=int(whole_n),
                )
            )
            continue
        base_pct = float(co_med_pct or 0.0)
        base_near = float(co_med_near or 0.0)
        high_frac_ratio = int(frac450) >= 3 and float(frac450_pct or 0.0) >= max(35.0, base_pct + 25.0)
        heavy_near_limit = int(frac450) >= 10 and float(frac450_pct or 0.0) >= max(15.0, base_pct + 15.0)
        high_frac_cnt = int(frac_n) >= max(10, int(base_near * 2.5)) and (peer_z is not None and float(peer_z) >= 1.5)
        if concentrates_below_review and not heavy_near_limit:
            entries = [entry for _, entry in approved_travel]
            candidates.append(
                SchemeCandidate(
                    lead_id=_stable_lead_id(dataset, f"approved_travel_review|{emp}"),
                    family="F17_approved_travel_below_review",
                    title=f"Repeated travel claims just below review ({emp})",
                    entity=emp,
                    signal_strength=94.5,
                    exposure=float(sum(amount for amount, _ in approved_travel)),
                    entry_count=len(entries),
                    diagnostic_entry=entries[0],
                    backup_entry=entries[1],
                    rationale=(
                        f"A low-volume claimant booked {len(entries)} of {tot_c} claims just below "
                        f"the ${expense_limit:,.2f} review ceiling, with varying amounts and the same reviewer. "
                        "Check the underlying trips and approvals."
                    ),
                    expected_proving_docs=("claim_form", "expense_receipt", "entry_correspondence"),
                    metadata={"entries": entries},
                )
            )
        elif high_frac_ratio or heavy_near_limit or high_frac_cnt or (peer_z is not None and float(peer_z) >= 2.2 and float(non_allow_tot) >= 20000):
            if heavy_near_limit:
                sig = round(min(96.5, 93.0 + min(20, int(frac450)) * 0.15), 1)
            elif high_frac_ratio:
                sig = 94.0
            else:
                sig = round(min(91.0, 76.0 + min(15, int(frac_n)) * 0.5 + max(0.0, float(peer_z or 0.0)) * 2.5), 1)
            candidates.append(
                SchemeCandidate(
                    lead_id=_stable_lead_id(dataset, f"expense_non_allow|{emp}"),
                    family="F6_expense_inflation_or_structuring",
                    title=f"Non-allowance expense anomaly ({emp}, {dept})",
                    entity=f"{emp} ({title})",
                    signal_strength=sig,
                    exposure=float(non_allow_tot),
                    entry_count=int(tot_c),
                    diagnostic_entry=str(best_frac or best_nt),
                    backup_entry=str(best_nt) if best_nt and best_nt != best_frac else None,
                    rationale=f"{frac450}/{tot_c} ({frac450_pct}% vs co-med {base_pct}%) non-whole-dollar claims in $450-$499.99, non-allowance total ${float(non_allow_tot):,.2f} (peer z={peer_z} in {dept}).",
                    expected_proving_docs=("claim_form", "expense_receipt", "personnel_file"),
                    metadata={
                        "frac_450_500": int(frac450),
                        "frac_450_pct": float(frac450_pct or 0.0),
                        "peer_z": float(peer_z or 0.0),
                        "entries": list(frac_claim_entries),
                    },
                )
            )

    # ------------------------------------------------------------------
    # FAMILY 7: Bimodal Fast-Pay Term Breach (Baseline-Normalized vs Company Median!)
    # ------------------------------------------------------------------
    fast_rows = q(
        """
        WITH inv AS (
            SELECT
                entry_number,
                document_number AS doc,
                trim(extract(memo, '^(.+?) inv ')) AS sup,
                min(posting_date) AS inv_dt,
                sum(credit) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0
            GROUP BY entry_number, doc, sup
        ),
        pay AS (
            SELECT trim(extract(memo, 'inv ([A-Za-z0-9_/-]+)')) AS doc, min(posting_date) AS pay_dt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {cd_src:Array(String)} AND debit > 0
            GROUP BY doc
        ),
        joined AS (
            SELECT
                i.sup, i.entry_number, i.inv_dt, i.amt,
                dateDiff('day', i.inv_dt, p.pay_dt) AS dtp
            FROM inv i JOIN pay p ON i.doc = p.doc
            WHERE i.sup != '' AND dateDiff('day', i.inv_dt, p.pay_dt) >= 0
        ),
        sup_stats AS (
            SELECT
                sup,
                count() AS n,
                quantileExact(0.5)(dtp) AS med_days,
                countIf(dtp <= 6) AS fast6_cnt,
                countIf(dtp <= 10) AS fast10_cnt,
                round(sumIf(amt, dtp <= 10), 2) AS fast10_amt,
                argMaxIf(entry_number, amt, dtp <= 6) AS best_fast6_entry,
                argMaxIf(entry_number, amt, dtp <= 10) AS best_fast10_entry,
                minIf(inv_dt, dtp <= 10) AS first_fast_dt,
                arraySort(groupUniqArrayIf(entry_number, dtp <= 10)) AS fast_entries
            FROM joined
            GROUP BY sup
        ),
        co_base AS (
            SELECT
                quantileExact(0.5)(100.0 * fast10_cnt / nullIf(n, 0)) AS co_med_fast10_pct,
                quantileExact(0.5)(med_days) AS co_med_days
            FROM sup_stats
            WHERE n >= 10
        ),
        disc_min AS (
            SELECT lower(supplier) AS sup_l, min(filed_on) AS earliest_filed
            FROM {db}.disclosures
            WHERE dataset = {ds:String} AND filed_on IS NOT NULL AND supplier != '' AND supplier != '-'
            GROUP BY sup_l
        )
        SELECT
            ss.sup, ss.n, ss.med_days, ss.fast6_cnt, ss.fast10_cnt, ss.fast10_amt,
            if(ss.best_fast6_entry != '', ss.best_fast6_entry, ss.best_fast10_entry) AS best_fast_entry,
            if(dm.earliest_filed IS NOT NULL AND dm.earliest_filed <= ss.first_fast_dt, 1, 0) AS prior_disc_hits,
            round(100.0 * ss.fast10_cnt / nullIf(ss.n, 0), 1) AS fast10_pct,
            round(cb.co_med_fast10_pct, 1) AS co_med_fast10_pct,
            cb.co_med_days AS co_med_days,
            ss.fast_entries
        FROM sup_stats ss
        CROSS JOIN co_base cb
        LEFT JOIN disc_min dm ON dm.sup_l = lower(ss.sup)
        WHERE ss.fast10_cnt >= 3
          AND (
              (ss.fast6_cnt >= 3 AND ss.med_days >= 20 AND (100.0 * ss.fast6_cnt / nullIf(ss.n, 0)) >= greatest(cb.co_med_fast10_pct * 2.0, 4.0))
              OR (ss.fast10_cnt >= 3 AND ss.med_days >= 30 AND (100.0 * ss.fast10_cnt / nullIf(ss.n, 0)) >= greatest(cb.co_med_fast10_pct * 2.5, 7.5))
              OR (ss.n <= 15 AND ss.med_days <= 10 AND cb.co_med_days >= 18)
              OR (ss.fast6_cnt >= 3 AND ss.med_days <= 10 AND ss.n >= 20)
          )
        ORDER BY (ss.fast6_cnt >= 3 AND ss.med_days >= 20) DESC, (ss.n <= 15 AND ss.med_days <= 10) DESC, (ss.med_days >= 30 AND ss.fast10_cnt >= 3) DESC, (fast10_pct - co_med_fast10_pct) DESC, ss.fast10_amt DESC
        LIMIT 14
        """
    )
    for (
        sup, n, med_d, fast6_c, fast10_c, fast_amt, best_ent, disc_hits,
        fast10_pct, co_med_pct, co_med_d, entries,
    ) in fast_rows:
        if float(med_d) <= 10.0 and int(n) >= 20:
            auto_clears.append(
                AutoClearEvidence(
                    family="fast_pay_bimodal",
                    entity=str(sup),
                    reason=f"Contractual short terms (supplier median={med_d}d across {n} invoices).",
                    evidence_count=int(n),
                )
            )
            continue
        if int(disc_hits) > 0:
            auto_clears.append(
                AutoClearEvidence(
                    family="fast_pay_bimodal",
                    entity=str(sup),
                    reason=f"Supplier interest disclosed in disclosures/all.csv on or before first fast-paid invoice.",
                    evidence_count=int(disc_hits),
                )
            )
            continue
        is_small_fast = float(med_d) <= 10.0 and int(n) < 20
        is_strict_6d = int(fast6_c) >= 3
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"fast_pay_bimodal|{sup}"),
                family="F7_bimodal_fast_pay",
                title=(
                    f"Low-volume fast-pay supplier ({sup}, {fast10_c}/{n} in <=10d)"
                    if is_small_fast
                    else f"Bimodal fast-pay term override ({sup}, med={med_d}d -> {fast6_c if is_strict_6d else fast10_c} fast)"
                ),
                entity=str(sup),
                signal_strength=round(
                    min(
                        92.0,
                        (85.0 if is_small_fast else (82.0 if is_strict_6d else 76.0))
                        + min(6, int(fast6_c if is_strict_6d else fast10_c)) * 1.1,
                    ),
                    1,
                ),
                exposure=float(fast_amt),
                entry_count=int(fast10_c),
                diagnostic_entry=str(best_ent),
                rationale=f"{fast6_c} in <=6d / {fast10_c} in <=10d of {n} invoices ({fast10_pct}% vs co-med {co_med_pct}%, ${float(fast_amt):,.2f}, median={med_d}d); no prior disclosure.",
                expected_proving_docs=("purchase_order", "goods_receipt", "registry_extract", "vendor_master", "entry_correspondence"),
                metadata={"median_days": float(med_d), "fast_count": int(fast10_c), "entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 8: Supplier Price Drift (Monotonic Same-Approver Drift + Extreme Q1->Q4)
    # ------------------------------------------------------------------
    mono_drift_rows = q(
        """
        WITH ap AS (
            SELECT
                entry_number,
                posting_date,
                trim(extract(memo, '^(.+?) inv ')) AS sup,
                approver,
                sum(credit) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0 AND approver != ''
            GROUP BY entry_number, posting_date, sup, approver
        ),
        ordered AS (
            SELECT
                sup,
                approver,
                count() AS n,
                arraySort(x -> (x.1, x.2), groupArray((posting_date, entry_number, toFloat64(amt)))) AS seq,
                round(sum(amt), 2) AS tot_amt
            FROM ap
            WHERE sup != ''
            GROUP BY sup, approver
            HAVING n >= 4
        )
        SELECT
            sup,
            approver,
            n,
            round(seq[1].3, 2) AS first_amt,
            round(seq[length(seq)].3, 2) AS last_amt,
            round(seq[length(seq)].3 / nullIf(seq[1].3, 0), 2) AS ratio,
            arraySum(arrayMap(i -> if(seq[i + 1].3 > seq[i].3, 1, 0), range(1, length(seq)))) AS step_ups,
            seq[length(seq)].2 AS latest_entry,
            tot_amt,
            arrayMap(x -> x.2, seq) AS invoice_entries
        FROM ordered
        WHERE ratio >= 1.8
          AND arraySum(arrayMap(i -> if(seq[i + 1].3 > seq[i].3, 1, 0), range(1, length(seq)))) >= (n - 1) * 0.8
        ORDER BY (step_ups = n - 1) DESC, step_ups DESC, ratio DESC, sup, approver
        LIMIT 3
        """
    )
    seen_drift_sups: set[str] = set()
    for sup, appr, n, first_a, last_a, ratio, step_ups, latest_ent, tot_amt, entries in mono_drift_rows:
        seen_drift_sups.add(str(sup))
        score_ceiling = 88.0 if step_ups == n - 1 else 85.0
        strength = min(score_ceiling, 80.0 + 1.5 * step_ups)
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"mono_price_drift|{sup}|{appr}"),
                family="F8_supplier_price_drift",
                title=f"Monotonic same-approver price drift ({sup}, {step_ups}/{int(n)-1} step-ups, {ratio}x)",
                entity=f"{sup} (approver: {appr})",
                signal_strength=strength,
                exposure=float(tot_amt),
                entry_count=int(n),
                diagnostic_entry=str(latest_ent),
                rationale=f"{n} consecutive invoices approved by {appr} climbed monotonically ({step_ups}/{int(n)-1} step-ups) from ${float(first_a):,.2f} to ${float(last_a):,.2f} ({ratio}x).",
                expected_proving_docs=("purchase_order", "supplier_invoice", "entry_correspondence", "registry_extract"),
                metadata={"approver": appr, "ratio": float(ratio), "step_ups": int(step_ups), "entries": entries},
            )
        )

    drift_rows = q(
        """
        WITH ap AS (
            SELECT
                entry_number,
                posting_date,
                trim(extract(memo, '^(.+?) inv ')) AS sup,
                toQuarter(posting_date) AS qtr,
                sum(credit) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0 AND toYear(posting_date) = {fy_year:UInt16}
            GROUP BY entry_number, posting_date, sup, qtr
        )
        SELECT
            sup,
            countIf(qtr = 1) AS q1_n, round(avgIf(amt, qtr = 1), 2) AS q1_avg,
            countIf(qtr = 4) AS q4_n, round(avgIf(amt, qtr = 4), 2) AS q4_avg,
            round(avgIf(amt, qtr = 4) / nullIf(avgIf(amt, qtr = 1), 0), 2) AS ratio,
            round(sum(amt), 2) AS fy_tot,
            argMaxIf(entry_number, amt, qtr = 4) AS best_q4_entry,
            arraySort(groupUniqArrayIf(entry_number, qtr = 4)) AS q4_entries
        FROM ap
        WHERE sup != ''
        GROUP BY sup
        HAVING q1_n >= 4 AND q4_n >= 4 AND ratio >= 4.0
        ORDER BY ratio DESC
        LIMIT 3
        """,
        {"fy_year": fy_year},
    )
    for sup, q1_n, q1_avg, q4_n, q4_avg, ratio, fy_tot, best_q4, entries in drift_rows:
        if str(sup) in seen_drift_sups:
            continue
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"price_drift|{sup}"),
                family="F8_supplier_price_drift",
                title=f"Extreme Q1->Q4 supplier price drift ({sup}, {ratio}x)",
                entity=str(sup),
                signal_strength=min(91.0, 80.0 + float(ratio) * 0.6),
                exposure=float(fy_tot),
                entry_count=int(q4_n),
                diagnostic_entry=str(best_q4),
                rationale=f"Avg invoice jumped {ratio}x from Q1 (${float(q1_avg):,.2f}, n={q1_n}) to Q4 (${float(q4_avg):,.2f}, n={q4_n}); FY total ${float(fy_tot):,.2f}.",
                expected_proving_docs=("purchase_order", "supplier_invoice", "entry_correspondence", "registry_extract"),
                metadata={"q4_q1_ratio": float(ratio), "entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 9: Dynamic Authority-Limit Split Purchases (Tight band below limit!)
    # ------------------------------------------------------------------
    auth_lim_rows = q(
        """
        SELECT DISTINCT toFloat64OrZero(replaceAll(approval_limit, ',', '')) AS lim
        FROM {db}.authority_matrix
        WHERE dataset = {ds:String} AND toFloat64OrZero(replaceAll(approval_limit, ',', '')) BETWEEN 5000 AND 100000
        ORDER BY lim ASC
        """
    )
    limits = sorted({float(r[0]) for r in auth_lim_rows if r[0] and float(r[0]) >= 5000.0} | {10000.0, 15000.0, 25000.0})
    split_seen_sups: set[str] = set()
    for lim in limits:
        lo = round(lim * 0.65, 2)
        hi = round(lim - 0.01, 2)
        min_sum = round(lim * 1.45, 2)
        split_rows = q(
            """
            WITH ap AS (
                SELECT
                    entry_number,
                    posting_date,
                    trim(extract(memo, '^(.+?) inv ')) AS sup,
                    approver,
                    sum(credit) AS amt
                FROM {db}.ledger
                WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0 AND approver != ''
                GROUP BY entry_number, posting_date, sup, approver
            ),
            tight_pairs AS (
                SELECT
                    a.sup AS sup,
                    a.approver AS appr,
                    min(a.posting_date) AS start_dt,
                    count() + 1 AS cnt,
                    round(a.amt + sum(b.amt), 2) AS grp_sum,
                    a.entry_number AS e1,
                    any(b.entry_number) AS e2
                FROM ap a
                JOIN ap b
                  ON a.sup = b.sup
                 AND a.approver = b.approver
                 AND a.entry_number < b.entry_number
                 AND dateDiff('day', a.posting_date, b.posting_date) BETWEEN 0 AND 4
                WHERE a.sup != '' AND a.amt BETWEEN {lo:Float64} AND {hi:Float64}
                  AND b.amt BETWEEN {lo:Float64} AND {hi:Float64}
                GROUP BY a.sup, a.approver, a.entry_number, a.amt
                HAVING grp_sum >= {min_sum:Float64}
            )
            SELECT
                sup,
                any(start_dt) AS wk,
                max(cnt) AS cnt,
                max(grp_sum) AS wk_sum,
                argMax(e1, grp_sum) AS best_entry,
                argMax(e2, grp_sum) AS backup_entry
            FROM tight_pairs
            GROUP BY sup
            ORDER BY (cnt >= 3) DESC, cnt DESC, wk_sum DESC
            LIMIT 3
            """,
            {"lo": lo, "hi": hi, "min_sum": min_sum},
        )
        for sup, wk, cnt, wk_sum, best_ent, back_ent in split_rows:
            if str(sup) in split_seen_sups:
                continue
            split_seen_sups.add(str(sup))
            candidates.append(
                SchemeCandidate(
                    lead_id=_stable_lead_id(dataset, f"split_{int(lim)}|{sup}|{wk}"),
                    family="F9_split_purchases",
                    title=f"Split purchases below ${int(lim):,} limit ({sup}, {cnt} in <=3d)",
                    entity=str(sup),
                    signal_strength=89.0 if int(cnt) >= 3 else 86.5,
                    exposure=float(wk_sum),
                    entry_count=int(cnt),
                    diagnostic_entry=str(best_ent),
                    backup_entry=str(back_ent) if back_ent and back_ent != best_ent else None,
                    rationale=f"{cnt} invoices between ${lo:,.0f}-${hi:,.0f} within 3 days around {wk} summing to ${float(wk_sum):,.2f} (bypasses ${int(lim):,} authority limit).",
                    expected_proving_docs=("purchase_order", "supplier_invoice", "entry_correspondence"),
                    metadata={"week": str(wk), "limit": lim},
                )
            )

    # ------------------------------------------------------------------
    # FAMILY 10: Improper Capitalization (Only uses supplier category when categories are non-degenerate!)
    # ------------------------------------------------------------------
    cat_check = q(
        """
        SELECT
            uniqExact(lower(category)) AS cats,
            countIf(lower(category) IN ('equipment', 'machinery', 'capex', 'capital')) AS equip_cnt
        FROM {db}.suppliers
        WHERE dataset = {ds:String} AND category != ''
        """
    )
    has_equip_taxonomy = bool(cat_check and int(cat_check[0][0]) >= 2 and int(cat_check[0][1]) >= 1)
    capex_ap_cond = (
        "(l.source IN {ap_src:Array(String)} AND s.category != '' AND lower(s.category) NOT IN ('equipment', 'machinery', 'capex', 'capital'))"
        if has_equip_taxonomy
        else "0 = 1"
    )
    capex_rows = q(
        f"""
        SELECT
            l.entry_number, l.posting_date, l.source,
            trim(extract(l.memo, '^(.+?) inv ')) AS sup,
            any(s.category) AS cat,
            round(sum(l.debit), 2) AS amt,
            any(l.memo) AS memo
        FROM {{db}}.ledger l
        LEFT JOIN {{db}}.suppliers s ON s.dataset = {{ds:String}} AND s.name = trim(extract(l.memo, '^(.+?) inv '))
        WHERE l.dataset = {{ds:String}}
          AND l.account IN {{fa_acc:Array(String)}}
          AND l.debit > 0
          AND l.posting_date > toDate({{fy_start:String}})
          AND ({capex_ap_cond} OR l.source IN {{gen_src:Array(String)}})
        GROUP BY l.entry_number, l.posting_date, l.source, sup
        ORDER BY amt DESC
        LIMIT 5
        """,
        {"fy_start": fy_start},
    )
    for eno, dt, src, sup, cat, amt, memo in capex_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"improper_capex|{eno}"),
                family="F10_improper_capitalization",
                title=f"Non-equipment / manual capitalization ({sup or src})",
                entity=f"{sup or src} (cat={cat or 'manual'})",
                signal_strength=90.0,
                exposure=float(amt),
                entry_count=1,
                diagnostic_entry=str(eno),
                rationale=f"Booked ${float(amt):,.2f} on {dt} to FIXED ASSET from non-equipment source/category ({cat or src}): '{memo[:60]}'.",
                expected_proving_docs=("supplier_invoice", "purchase_order", "entry_correspondence"),
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 19: Sparse approval of postings to fixed assets
    # ------------------------------------------------------------------
    exceptional_capex_approvals = q(
        """
        WITH capital_postings AS (
            SELECT
                entry_number, account, sum(debit) AS amount,
                argMax((approver_id, approver), (debit, approver_id, approver)) AS approver
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)}
              AND account IN {fa_acc:Array(String)} AND debit > 0
            GROUP BY entry_number, account
        ), approval_history AS (
            SELECT
                account,
                if(approver.1 != '', concat('id:', approver.1), concat('name:', lowerUTF8(trim(approver.2)))) AS approver_key,
                argMax(approver.2, (amount, entry_number, approver.2)) AS approver_name,
                uniqExact(entry_number) AS approvals,
                sum(amount) AS total,
                arrayReverseSort(groupUniqArray((amount, entry_number))) AS matches
            FROM capital_postings
            WHERE lowerUTF8(trim(approver.2)) NOT IN ('', 'system')
            GROUP BY account, approver_key
        ), with_peers AS (
            SELECT *, sum(approvals) OVER (PARTITION BY account) AS account_approval_total,
                   max(approvals) OVER (PARTITION BY account) AS frequent_approver_count
            FROM approval_history
        )
        SELECT account, approver_key, approver_name, total, account_approval_total, matches
        FROM with_peers
        WHERE approvals <= 2 AND account_approval_total >= 20 AND frequent_approver_count >= 10
        ORDER BY approvals, total DESC, account, approver_key
        LIMIT 5
        """
    )
    for account, approver_key, approver, total, approval_total, matches in exceptional_capex_approvals:
        entries = [entry for _, entry in matches]
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"unusual_capex_approval|{account}|{approver_key}"),
                family="F19_capex_approval_exception",
                title=f"Unusual approval route for fixed-asset invoices ({approver})",
                entity=approver,
                signal_strength=94.0,
                exposure=float(total),
                entry_count=len(entries),
                diagnostic_entry=entries[0],
                backup_entry=entries[1] if len(entries) > 1 else None,
                rationale=(
                    f"{approver} approved {len(entries)} of {approval_total} approved invoices posted to {account}. "
                    "Review whether the purchase qualified for capitalization and the approver had authority."
                ),
                expected_proving_docs=("supplier_invoice", "goods_receipt", "approval_record", "entry_correspondence"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 11: Undelegated Self-Approved Journals/Wires (Strictly respects valid delegations!)
    # ------------------------------------------------------------------
    sod_rows = q(
        """
        WITH self_entries AS (
            SELECT
                entry_number,
                posting_date,
                source,
                preparer,
                preparer_id,
                round(sum(debit), 2) AS amt,
                any(memo) AS sample_memo,
                max(startsWith(lower(trim(memo)), 'wire payment -')) AS has_wire_memo,
                countIf(debit > 0 AND account IN {ar_acc:Array(String)}) > 0
                  AND countIf(credit > 0 AND account IN {cash_acc:Array(String)}) > 0 AS sends_cash_to_receivables
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND ((preparer_id != '' AND preparer_id = approver_id) OR (preparer_id = '' AND preparer != '' AND preparer = approver))
              AND source IN {sod_src:Array(String)}
            GROUP BY entry_number, posting_date, source, preparer, preparer_id
        ),
        del_matched AS (
            SELECT
                se.entry_number,
                countIf(d.valid_from IS NOT NULL AND d.valid_to IS NOT NULL AND se.posting_date BETWEEN d.valid_from AND d.valid_to) AS del_hits
            FROM self_entries se
            LEFT JOIN {db}.delegations d ON d.dataset = {ds:String}
                AND (
                    (se.preparer_id != '' AND d.to_id = se.preparer_id)
                    OR (se.preparer_id = '' AND d.to_name = se.preparer)
                )
            GROUP BY se.entry_number
        ),
        approval_evidence AS (
            SELECT
                se.*,
                dm.del_hits = 0 AS outside_delegation,
                se.has_wire_memo AND se.amt > 0 AS is_wire
            FROM self_entries se
            JOIN del_matched dm ON dm.entry_number = se.entry_number
        )
        SELECT
            preparer,
            source,
            countIf(outside_delegation) AS undelegated_cnt,
            countIf(NOT outside_delegation) AS delegated_cnt,
            round(sumIf(amt, outside_delegation), 2) AS undelegated_amt,
            argMaxIf(entry_number, (amt, entry_number), outside_delegation) AS best_entry,
            argMaxIf(sample_memo, (amt, entry_number), outside_delegation) AS best_memo,
            uniqExactIf(posting_date, outside_delegation AND is_wire) AS outside_wire_dates,
            arrayReverseSort(groupUniqArrayIf((amt, entry_number), outside_delegation AND is_wire)) AS outside_wires,
            uniqExactIf(posting_date, outside_delegation AND sends_cash_to_receivables) AS receivables_cash_dates,
            arrayReverseSort(groupUniqArrayIf((amt, entry_number), outside_delegation AND sends_cash_to_receivables))
                AS receivables_cash_entries,
            arraySort(groupUniqArrayIf(entry_number, outside_delegation)) AS uncovered_entries,
            preparer_id,
            count() OVER (PARTITION BY preparer, source) AS identity_groups
        FROM approval_evidence
        GROUP BY preparer, preparer_id, source
        ORDER BY undelegated_amt DESC
        """
    )
    for (
        prep, src, undel_c, del_c, undel_amt, best_ent, sample_memo, wire_dates, outside_wires,
        receivables_dates, receivables_entries, uncovered_entries, prep_id, identity_groups,
    ) in sod_rows:
        if int(undel_c) == 0 and int(del_c) > 0:
            auto_clears.append(
                AutoClearEvidence(
                    family="sod_self_approval",
                    entity=f"{prep} ({src})",
                    reason=f"All {del_c} self-approved entries covered by active date windows in delegations/all.csv.",
                    evidence_count=int(del_c),
                )
            )
            continue
        if int(undel_c) > 0:
            repeated_wires = del_c > 0 and wire_dates >= 3
            actor_key = f"{prep}|{prep_id}" if identity_groups > 1 and prep_id else prep
            rationale = (
                f"{undel_c} self-approved {src} entries (${float(undel_amt):,.2f}) outside recorded "
                f"delegation windows. {del_c} other entries were covered."
            )
            strength = 88.0 if float(undel_amt) >= 10000 else 80.0
            entries = uncovered_entries
            diagnostic = str(best_ent)
            backup = None
            if repeated_wires:
                strength = 96.0
                entries = [entry for _, entry in outside_wires]
                diagnostic, backup = entries[:2]
                rationale += f" The uncovered entries include {len(entries)} wires across {wire_dates} dates."
            elif receivables_dates >= 2:
                strength = 94.0
                diagnostic, backup = [entry for _, entry in receivables_entries[:2]]
                rationale += f" Cash was credited and receivables debited on {receivables_dates} uncovered dates."
            else:
                rationale += f" Largest uncovered entry: '{str(sample_memo)[:55]}'."
            candidates.append(
                SchemeCandidate(
                    lead_id=_stable_lead_id(dataset, f"undelegated_sod|{actor_key}|{src}"),
                    family="F11_undelegated_sod",
                    title=f"Undelegated self-approved {src} entries ({prep})",
                    entity=f"{prep} ({src})",
                    signal_strength=strength,
                    exposure=float(undel_amt),
                    entry_count=int(undel_c),
                    diagnostic_entry=diagnostic,
                    backup_entry=backup,
                    rationale=rationale,
                    expected_proving_docs=("payment_instruction", "entry_correspondence", "registry_extract", "account_holder"),
                    metadata={"entries": entries},
                )
            )

    # ------------------------------------------------------------------
    # FAMILY 12: Manual Human Intervention in SYSTEM-Automated Sources (>=80% SYSTEM baseline!)
    # ------------------------------------------------------------------
    sys_override_rows = q(
        """
        WITH src_base AS (
            SELECT
                source,
                count() AS tot_rows,
                countIf(preparer = 'SYSTEM') AS sys_rows
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {sys_src:Array(String)}
              AND debit > 0
            GROUP BY source
            HAVING sys_rows > 0 AND (100.0 * sys_rows / tot_rows) >= 80.0
        )
        SELECT
            l.source,
            l.preparer,
            uniqExact(l.entry_number) AS ents,
            round(sum(l.debit), 2) AS tot_amt,
            argMax(l.entry_number, l.debit) AS best_entry,
            argMin(l.entry_number, l.debit) AS backup_entry,
            any(l.memo) AS sample_memo,
            arraySort(groupUniqArray(l.entry_number)) AS manual_entries
        FROM {db}.ledger l
        JOIN src_base sb ON sb.source = l.source
        WHERE l.dataset = {ds:String}
          AND l.preparer != 'SYSTEM' AND l.preparer != ''
          AND l.debit > 0
        GROUP BY l.source, l.preparer
        ORDER BY tot_amt DESC
        LIMIT 5
        """
    )
    for src, prep, ents, tot_amt, best_ent, back_ent, sample_memo, entries in sys_override_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"manual_in_system_source|{src}|{prep}"),
                family="F12_manual_in_system_source",
                title=f"Manual human entries in automated {src} ({prep})",
                entity=f"{prep} ({src})",
                signal_strength=96.0,
                exposure=float(tot_amt),
                entry_count=int(ents),
                diagnostic_entry=str(best_ent),
                backup_entry=str(back_ent) if back_ent != best_ent else None,
                rationale=f"{prep} manually keyed {ents} entry/entries (${float(tot_amt):,.2f}) in SYSTEM-automated '{src}' source (e.g. '{str(sample_memo)[:55]}').",
                expected_proving_docs=("bank_statement", "entry_change_history", "entry_correspondence", "remittance_advice"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 13: Late-Disclosed Conflict of Interest (Filed AFTER Prior AP Transactions!)
    # ------------------------------------------------------------------
    late_disc_rows = q(
        """
        WITH ap AS (
            SELECT
                entry_number,
                posting_date,
                trim(extract(memo, '^(.+?) inv ')) AS sup,
                sum(credit) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0
            GROUP BY entry_number, posting_date, sup
        )
        SELECT
            d.supplier,
            d.employee,
            d.filed_on,
            countIf(ap.posting_date < d.filed_on) AS pre_disc_invs,
            round(sumIf(ap.amt, ap.posting_date < d.filed_on), 2) AS pre_disc_amt,
            argMaxIf(ap.entry_number, ap.amt, ap.posting_date < d.filed_on) AS best_pre_entry,
            minIf(ap.posting_date, ap.posting_date < d.filed_on) AS first_pre_dt,
            arraySort(groupUniqArrayIf(ap.entry_number, ap.posting_date < d.filed_on)) AS pre_filing_entries
        FROM {db}.disclosures d
        JOIN ap ON lower(ap.sup) = lower(d.supplier)
        WHERE d.dataset = {ds:String}
          AND d.filed_on IS NOT NULL
          AND d.supplier != '' AND d.supplier != '-'
        GROUP BY d.supplier, d.employee, d.filed_on
        HAVING pre_disc_invs >= 1 AND pre_disc_amt >= 5000
        ORDER BY pre_disc_amt DESC
        LIMIT 5
        """
    )
    for sup, emp, filed_on, pre_n, pre_amt, best_pre, first_pre_dt, entries in late_disc_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"late_disclosure|{sup}|{emp}"),
                family="F13_late_disclosed_conflict",
                title=f"Late conflict disclosure ({sup} — {pre_n} pre-filing invs)",
                entity=f"{sup} ({emp})",
                signal_strength=94.0,
                exposure=float(pre_amt),
                entry_count=int(pre_n),
                diagnostic_entry=str(best_pre),
                rationale=f"{emp} filed disclosure for {sup} on {filed_on}, AFTER {pre_n} invoice(s) totaling ${float(pre_amt):,.2f} were already posted (since {first_pre_dt}).",
                expected_proving_docs=("purchase_order", "goods_receipt", "registry_extract", "entry_correspondence"),
                metadata={"filed_on": str(filed_on), "employee": emp, "entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 18: Low-history vendors with a recorded relationship
    # ------------------------------------------------------------------
    low_history_disclosures = q(
        """
        WITH supplier_disclosures AS (
            SELECT lowerUTF8(trim(supplier)) AS supplier_key,
                   min(filed_on) AS first_disclosure
            FROM {db}.disclosures
            WHERE dataset = {ds:String} AND filed_on IS NOT NULL AND supplier NOT IN ('', '-')
            GROUP BY supplier_key
        ), invoices AS (
            SELECT entry_number,
                   trim(extract(memo, '(?i)^(.+?) inv ')) AS supplier,
                   min(posting_date) AS invoice_date, sum(credit) AS amount
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0
            GROUP BY entry_number, supplier
            HAVING supplier != ''
        )
        SELECT
            lowerUTF8(trim(i.supplier)) AS supplier_key, any(i.supplier) AS supplier,
            d.first_disclosure, sum(i.amount) AS total,
            arrayReverseSort(groupUniqArray((i.amount, i.entry_number))) AS matches
        FROM invoices i
        INNER JOIN supplier_disclosures d ON lowerUTF8(trim(i.supplier)) = d.supplier_key
        GROUP BY supplier_key, d.first_disclosure
        HAVING uniqExact(i.entry_number) <= 3 AND min(i.invoice_date) >= d.first_disclosure
        ORDER BY length(matches), total DESC, supplier_key
        LIMIT 5
        """
    )
    for supplier_key, supplier, disclosed_on, total, matches in low_history_disclosures:
        entries = [entry for _, entry in matches]
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"low_history_disclosure|{supplier_key}"),
                family="F18_low_history_disclosed_supplier",
                title=f"Low-history supplier with a disclosed relationship ({supplier})",
                entity=supplier,
                signal_strength=93.5,
                exposure=float(total),
                entry_count=len(entries),
                diagnostic_entry=entries[0],
                backup_entry=entries[1] if len(entries) > 1 else None,
                rationale=(
                    f"{supplier} has {len(entries)} invoice(s) totaling ${float(total):,.2f}, "
                    f"all following the relationship disclosure on {disclosed_on}. "
                    "Review the approval and receiving records for independent sign-off and delivery."
                ),
                expected_proving_docs=("purchase_order", "goods_receipt", "approval_record", "entry_correspondence"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 14: Round-Trip Funding (One lead per outgoing wire, with all equal-amount matches)
    # ------------------------------------------------------------------
    rt_rows = q(
        """
        WITH wires AS (
            SELECT
                entry_number AS wire_entry,
                posting_date AS wire_dt,
                round(sumIf(debit, debit >= 10000 AND positionCaseInsensitive(memo, 'wire') > 0), 2) AS memo_amount,
                round(sumIf(credit, account IN {cash_acc:Array(String)}), 2) AS cash_out,
                countIf(debit > 0 AND account IN {cash_acc:Array(String)}) AS cash_debits,
                countIf(preparer != '' AND lower(preparer) != 'system') > 0 AS manual,
                memo_amount >= 10000 AS named_wire,
                if(named_wire, memo_amount, cash_out) AS amt,
                argMax(memo, (positionCaseInsensitive(memo, 'wire') > 0, debit, memo)) AS wire_memo
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {funding_src:Array(String)}
            GROUP BY entry_number, posting_date
            HAVING named_wire OR (manual AND cash_out >= 10000 AND cash_debits = 0)
        ),
        inflows AS (
            SELECT
                entry_number AS in_entry,
                posting_date AS in_dt,
                source AS in_src,
                round(sum(debit), 2) AS amt,
                any(memo) AS in_memo
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND ((source IN {sales_src:Array(String)} AND account IN {ar_acc:Array(String)}) OR (source IN {cr_src:Array(String)} AND account IN {cash_acc:Array(String)}))
              AND debit >= 10000
            GROUP BY entry_number, posting_date, source
        )
        SELECT
            w.wire_entry, w.wire_dt, w.amt, w.wire_memo, w.named_wire,
            arraySort(groupUniqArray((
                abs(dateDiff('day', w.wire_dt, i.in_dt)), i.in_entry, i.in_dt, i.in_src, i.in_memo
            ))) AS matches
        FROM wires w
        JOIN inflows i
          ON w.amt = i.amt
         AND abs(dateDiff('day', w.wire_dt, i.in_dt)) <= 7
        WHERE w.named_wire OR i.in_dt >= w.wire_dt
        GROUP BY w.wire_entry, w.wire_dt, w.amt, w.wire_memo, w.named_wire
        HAVING w.named_wire OR (
            countIf(i.in_src IN {sales_src:Array(String)}) > 0
            AND countIf(i.in_src IN {cr_src:Array(String)}) > 0
            AND minIf(i.in_dt, i.in_src IN {sales_src:Array(String)})
                <= maxIf(i.in_dt, i.in_src IN {cr_src:Array(String)})
        )
        ORDER BY w.named_wire DESC, w.amt DESC, w.wire_entry
        LIMIT 5
        """
    )
    for w_ent, w_dt, amt, w_memo, named_wire, matches in rt_rows:
        _, i_ent, i_dt, i_src, i_memo = matches[0]
        entries = list(dict.fromkeys(entry for _, entry, _, _, _ in matches))
        outflow = "wire" if named_wire else "manual cash outflow"
        has_sales_match = any(str(m[3]) in set(roles["journal"]["sales"]) for m in matches)
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"round_trip|{w_ent}|{i_ent}"),
                family="F14_round_trip_funding",
                title=f"Exact-penny round-trip {outflow} <-> {i_src} (${float(amt):,.2f})",
                entity=f"{str(w_memo)[:32]} <-> {str(i_memo)[:32]}",
                signal_strength=98.0 if (named_wire and has_sales_match) else (94.5 if has_sales_match else 90.5),
                exposure=float(amt),
                entry_count=1 + len(entries),
                diagnostic_entry=str(w_ent),
                backup_entry=str(i_ent),
                rationale=(
                    f"Outgoing {outflow} {w_ent} ({w_dt}) has {len(entries)} inbound matches to the exact penny "
                    f"(${float(amt):,.2f}) within 7 days. Closest: {i_src} {i_ent} ({i_dt})."
                ),
                expected_proving_docs=("payment_instruction", "entry_correspondence", "registry_extract", "sales_order", "bank_statement"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 15: Unlisted Off-AP Wires (Payee concentration or repeated unusually large wires)
    # ------------------------------------------------------------------
    unlisted_wire_rows = q(
        """
        WITH all_unlisted AS (
            SELECT
                entry_number,
                posting_date,
                source,
                preparer,
                approver,
                trim(extract(memo, '^Wire payment - ([^-]+?)(?: service fee| settlement| monthly retainer| monthly| per agreement| per | ret| serv| sett| inv| fee| rent| tax| dividend| payroll| purchase| Q[1-4]| [0-9]{4}|$)')) AS payee,
                round(sum(debit), 2) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {wire_src:Array(String)}
              AND positionCaseInsensitive(memo, 'wire payment -') > 0
              AND debit >= 1000
              AND positionCaseInsensitive(memo, 'tax') = 0
              AND positionCaseInsensitive(memo, 'revenue') = 0
              AND positionCaseInsensitive(memo, 'dividend') = 0
              AND positionCaseInsensitive(memo, 'insurance') = 0
              AND positionCaseInsensitive(memo, 'payroll') = 0
              AND positionCaseInsensitive(memo, 'rent') = 0
              AND positionCaseInsensitive(memo, 'authority') = 0
              AND positionCaseInsensitive(memo, 'relocation') = 0
              AND positionCaseInsensitive(memo, 'dues') = 0
            GROUP BY entry_number, posting_date, source, preparer, approver, payee
            HAVING payee != ''
              AND lower(payee) NOT IN (SELECT lower(name) FROM {db}.suppliers WHERE dataset = {ds:String})
              AND lower(payee) NOT IN (SELECT lower(supplier) FROM {db}.disclosures WHERE dataset = {ds:String} AND supplier != '')
              AND NOT (
                  preparer = approver
                  AND preparer != ''
                  AND preparer IN (SELECT to_name FROM {db}.delegations WHERE dataset = {ds:String})
                  AND amt < 40000
              )
        ),
        prep_base AS (
            SELECT
                preparer,
                count() / nullIf(uniqExact(payee), 0) AS avg_wires_per_payee,
                uniqExact(payee) AS uniq_payees
            FROM all_unlisted
            GROUP BY preparer
        ),
        wire_baseline AS (
            SELECT quantileExact(0.9)(amt) AS upper_wire_amount
            FROM all_unlisted
        ),
        per_preparer_payee AS (
            SELECT
                w.payee AS payee,
                w.preparer AS prep,
                argMax(w.approver, (w.amt, w.entry_number)) AS appr,
                uniqExact(w.approver) AS uniq_approvers,
                count() AS preparer_wires,
                sum(w.amt) AS preparer_amount,
                max(w.amt) AS largest_wire_amount,
                min(w.amt) AS smallest_wire_amount,
                argMax(w.entry_number, (w.amt, w.entry_number)) AS best_entry,
                argMin(w.entry_number, (w.amt, w.entry_number)) AS second_entry,
                arraySort(groupUniqArray(w.entry_number)) AS preparer_entries,
                uniqExactIf(w.posting_date, w.amt > base.upper_wire_amount) AS large_wire_dates,
                round(count() / nullIf(any(pb.avg_wires_per_payee), 0), 2) AS conc_ratio,
                any(pb.uniq_payees) AS prep_uniq_payees
            FROM all_unlisted w
            JOIN prep_base pb ON pb.preparer = w.preparer
            CROSS JOIN wire_baseline base
            GROUP BY w.payee, w.preparer
        ),
        ranked AS (
            SELECT *,
                (conc_ratio >= 3.0 AND prep_uniq_payees >= 5 AND preparer_wires >= 4 AND prep != '') AS is_conc,
                (large_wire_dates >= 2 AND prep != '') AS repeated_large_wires,
                (
                    prep != '' AND appr != '' AND prep != appr
                    AND uniq_approvers = 1 AND preparer_wires >= 2
                    AND preparer_amount >= 10000
                ) AS pair_candidate,
                sum(preparer_wires) OVER (PARTITION BY payee) AS cnt,
                sum(preparer_amount) OVER (PARTITION BY payee) AS tot_amt,
                count() OVER (PARTITION BY payee) AS prep_cnt,
                argMin(second_entry, (smallest_wire_amount, second_entry)) OVER (PARTITION BY payee) AS payee_smallest_entry,
                arraySort(arrayDistinct(arrayFlatten(groupArray(preparer_entries) OVER (PARTITION BY payee)))) AS payee_entries,
                row_number() OVER (
                    PARTITION BY payee
                    ORDER BY is_conc DESC, repeated_large_wires DESC, pair_candidate DESC,
                             if(is_conc, preparer_amount, largest_wire_amount) DESC, prep
                ) AS prep_rank
            FROM per_preparer_payee
        )
        SELECT payee, prep, appr, prep_cnt, cnt, tot_amt, best_entry,
               if(is_conc OR repeated_large_wires OR (pair_candidate AND prep_cnt = 1), second_entry, payee_smallest_entry) AS backup_entry,
               conc_ratio, prep_uniq_payees, preparer_wires, is_conc,
               if(is_conc OR repeated_large_wires OR (pair_candidate AND prep_cnt = 1), preparer_entries, payee_entries) AS wire_entries,
               repeated_large_wires, large_wire_dates, payee_entries,
               (pair_candidate AND prep_cnt = 1) AS is_collusive_pair
        FROM ranked
        WHERE prep_rank = 1 AND (tot_amt >= 25000 OR (cnt >= 3 AND tot_amt >= 10000) OR (pair_candidate AND prep_cnt = 1))
        ORDER BY is_conc DESC, repeated_large_wires DESC, is_collusive_pair DESC, tot_amt DESC, payee
        LIMIT 6
        """
    )
    wire_payees = sorted({str(row[0]).strip().lower() for row in unlisted_wire_rows})
    documented_wire_entries = set()
    if wire_payees:
        documented_wire_entries = {
            entry for (entry,) in q(DOCUMENTED_SERVICE_WIRE_ENTRIES_SQL, {"wire_payees": wire_payees})
        }
    for (
        payee, prep, appr, prep_cnt, cnt, tot_amt, best_ent, sec_ent,
        conc_ratio, prep_uniq, preparer_wires, is_conc, entries,
        repeated_large_wires, large_wire_dates, payee_entries, is_collusive_pair,
    ) in unlisted_wire_rows:
        strength = 96.0 if is_conc else 87.5 if repeated_large_wires else 87.0 if is_collusive_pair else 85.5
        documented_route = bool(payee_entries) and set(payee_entries) <= documented_wire_entries
        rationale = (
            f"{cnt} off-AP wires totaling ${float(tot_amt):,.2f} to '{payee}'. "
            f"{prep} prepared {preparer_wires} of them, {conc_ratio}x their average across "
            f"{prep_uniq} unlisted payees. Wires on {large_wire_dates} dates exceeded the company’s "
            f"90th-percentile unlisted wire amount. The largest wire in that series lists {appr} as approver."
        )
        if documented_route:
            rationale += (
                " This payee has repeated delegated approvals for service-fee wires in the same journal. "
                "All included wires fit an observed route’s dates and amount cap."
            )
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"unlisted_wire|{payee}"),
                family="F15_unlisted_off_ap_wire",
                title=f"Unlisted off-AP wire payee ({payee}, {cnt} wires" + (f", {conc_ratio}x prep avg" if is_conc else "") + ")",
                entity=f"{payee} ({prep} -> {appr}" + (f" +{int(prep_cnt)-1} others" if int(prep_cnt) > 1 else "") + ")",
                signal_strength=strength,
                exposure=float(tot_amt),
                entry_count=int(cnt),
                diagnostic_entry=str(best_ent),
                backup_entry=str(sec_ent) if sec_ent and sec_ent != best_ent else None,
                rationale=rationale,
                expected_proving_docs=("payment_instruction", "entry_correspondence", "registry_extract", "account_holder"),
                metadata={"entries": entries, "documented_wire_route": documented_route},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 20: Registered supplier wires outside the AP posting route
    # ------------------------------------------------------------------
    for account, total, wires in q(DIRECT_SUPPLIER_WIRE_RECONCILIATION_SQL):
        entries = [entry for _, entry in wires]
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"direct_supplier_wire_review|{account}"),
                family="F20_direct_supplier_wire_reconciliation",
                title=f"Direct supplier wires without a unique payable match ({len(entries)} entries)",
                entity=account,
                signal_strength=92.0,
                exposure=float(total),
                entry_count=len(entries),
                diagnostic_entry=entries[0],
                backup_entry=entries[1],
                rationale=(
                    f"{len(entries)} bank wires to registered AP vendors were charged directly to {account} "
                    "without a unique invoice match by supplier and amount on the wire date or in the preceding 90 days. "
                    "Review the remittances and verify the recipients."
                ),
                expected_proving_docs=("payment_confirmation", "account_holder", "vendor_change_history", "supplier_invoice"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 16: Goods/3-Way-Match AP Non-PO Manual Override + Rush Pay (CoA-Agnostic)
    # ------------------------------------------------------------------
    rush_override_rows = q(
        """
        WITH ap_raw AS (
            SELECT
                trim(extract(memo, '^(.+?) inv ')) AS sup,
                trim(extract(memo, ' inv (.+)$')) AS inv_no,
                min(posting_date) AS inv_dt,
                round(sum(credit), 2) AS amt,
                any(entry_number) AS gj,
                any(approver) AS appr
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {ap_src:Array(String)}
              AND credit > 0
              AND positionCaseInsensitive(memo, ' inv ') > 0
            GROUP BY sup, inv_no
            HAVING sup != '' AND inv_no != ''
        ),
        dups AS (
            SELECT sup, amt, count() AS dc
            FROM ap_raw
            GROUP BY sup, amt
            HAVING dc >= 2
        ),
        cd AS (
            SELECT
                trim(extract(memo, 'AP pymt - (.+?) inv ')) AS sup,
                trim(extract(memo, ' inv (.+)$')) AS inv_no,
                min(posting_date) AS pay_dt
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {cd_src:Array(String)}
              AND debit > 0
              AND positionCaseInsensitive(memo, ' inv ') > 0
            GROUP BY sup, inv_no
        ),
        joined AS (
            SELECT
                a.sup AS sup,
                a.inv_no AS inv_no,
                a.inv_dt AS inv_dt,
                c.pay_dt AS pay_dt,
                dateDiff('day', a.inv_dt, c.pay_dt) AS pay_days,
                a.amt AS amt,
                a.gj AS gj,
                a.appr AS appr,
                a.amt < {ap_auto_limit:Float64} AS below_review_limit,
                coalesce(d.dc, 0) AS dup_cnt
            FROM ap_raw a
            JOIN cd c ON a.sup = c.sup AND a.inv_no = c.inv_no
            LEFT JOIN dups d ON a.sup = d.sup AND a.amt = d.amt
            WHERE c.pay_dt >= a.inv_dt
        ),
        sup_stats AS (
            SELECT
                sup,
                count() AS tot_n,
                round(median(pay_days), 1) AS med_days,
                countIf(pay_days > 5 AND below_review_limit AND dup_cnt = 0) AS norm_sub25_n,
                countIf(pay_days > 5 AND below_review_limit AND dup_cnt = 0 AND appr = '') AS norm_sub25_blank,
                quantileExactIf(0.5)(
                    pay_days, pay_days > 5 AND below_review_limit AND dup_cnt = 0 AND appr = ''
                ) AS norm_sub25_blank_median_days,
                countIf(pay_days <= 5 AND dup_cnt = 0 AND appr != '') AS rush_man_cnt,
                countIf(pay_days <= 5 AND below_review_limit AND dup_cnt = 0 AND appr != '') AS rush_sub25_man,
                sumIf(
                    pay_days, pay_days <= 5 AND below_review_limit AND dup_cnt = 0 AND appr != ''
                ) AS rush_sub25_total_days,
                round(sumIf(amt, pay_days <= 5 AND dup_cnt = 0 AND appr != ''), 2) AS rush_man_amt,
                round(avgIf(pay_days, pay_days <= 5 AND dup_cnt = 0 AND appr != ''), 1) AS rush_avg_days,
                arrayReverseSort(groupArrayIf(
                    (amt, gj, below_review_limit), pay_days <= 5 AND dup_cnt = 0 AND appr != ''
                )) AS rush_invoices
            FROM joined
            GROUP BY sup
        )
        SELECT
            sup, tot_n, med_days, norm_sub25_n, norm_sub25_blank,
            rush_man_cnt, rush_sub25_man, rush_man_amt, rush_avg_days,
            rush_invoices, norm_sub25_blank_median_days,
            rush_sub25_total_days / nullIf(rush_sub25_man, 0) AS rush_sub25_avg_days,
            rush_sub25_total_days / nullIf(rush_sub25_man * norm_sub25_blank_median_days, 0) AS rush_to_routine_ratio
        FROM sup_stats
        WHERE med_days >= 12
          AND norm_sub25_n >= 4
          AND (norm_sub25_blank / nullIf(norm_sub25_n, 0)) >= 0.70
          AND rush_sub25_man >= 3
        ORDER BY rush_to_routine_ratio, rush_man_amt DESC, sup
        LIMIT 5
        """,
        {"ap_auto_limit": ap_auto_review_limit},
    )
    for (
        sup,
        tot_n,
        med_d,
        norm_sub25_n,
        norm_sub25_blank,
        rush_man_cnt,
        rush_sub25_man,
        rush_amt,
        rush_avg_d,
        rush_invoices,
        routine_sub25_median_days,
        rush_sub25_avg_days,
        rush_to_routine_ratio,
    ) in rush_override_rows:
        diag = next(str(gj) for _, gj, below_limit in rush_invoices if below_limit)
        entries = [str(gj) for _, gj, _ in rush_invoices]
        backup = next((entry for entry in entries if entry != diag), None)
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"goods_nonpo_rush_override|{sup}"),
                family="F16_goods_nonpo_rush_override",
                title=f"3-way-match bypass + rush-pay overrides ({sup}, {rush_man_cnt} invs in {rush_avg_d}d vs {med_d}d)",
                entity=f"{sup} ({rush_man_cnt} rush overrides)",
                # Keep eligible leads in the high-signal tier and rank by relative timing departure.
                signal_strength=RUSH_OVERRIDE_MAX_SIGNAL
                - (RUSH_OVERRIDE_MAX_SIGNAL - HIGH_SIGNAL_MIN) * float(rush_to_routine_ratio),
                exposure=float(rush_amt),
                entry_count=int(rush_man_cnt),
                diagnostic_entry=diag,
                backup_entry=backup,
                rationale=(
                    f"{sup} ({tot_n} invs, baseline median {med_d}d, {norm_sub25_blank}/{norm_sub25_n} normal sub-${int(ap_auto_review_limit):,} invs "
                    f"auto-3-way-matched with blank approver) has {rush_man_cnt} non-duplicate manually-approved invoices "
                    f"({rush_sub25_man} sub-${int(ap_auto_review_limit):,}, ${float(rush_amt):,.2f}) rush-paid in avg {rush_avg_d}d. "
                    f"Sub-limit overrides averaged {float(rush_sub25_avg_days):.1f}d vs the {routine_sub25_median_days}d "
                    "median for routine sub-limit invoices with no manual approver."
                ),
                expected_proving_docs=(
                    "entry_change_history",
                    "entry_correspondence",
                    "purchase_order",
                    "goods_receipt",
                    "payment_instruction",
                    "account_holder",
                ),
                metadata={
                    "supplier": sup,
                    "rush_man_cnt": int(rush_man_cnt),
                    "rush_sub25_man": int(rush_sub25_man),
                    "median_days": float(med_d),
                    "entries": entries,
                },
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 21: Customer Credit Note Followed by Exact-Penny Manual Refund Wire
    # (Pure double-entry: Sales [Dr Revenue, Cr AR] -> Manual/Treasury [Dr AR, Cr Cash])
    # ------------------------------------------------------------------
    cn_refund_rows = q(
        """
        WITH cn AS (
            SELECT
                entry_number,
                posting_date,
                round(sumIf(credit, account IN {ar_acc:Array(String)}), 2) AS ar_cr,
                any(memo) AS memo
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {sales_src:Array(String)}
            GROUP BY entry_number, posting_date
            HAVING ar_cr >= 1000 AND sumIf(debit, account IN {rev_acc:Array(String)}) > 0
        ),
        refund_wires AS (
            SELECT
                entry_number,
                posting_date,
                round(sumIf(credit, account IN {cash_acc:Array(String)}), 2) AS cash_cr,
                round(sumIf(debit, account IN {ar_acc:Array(String)}), 2) AS ar_dr,
                any(memo) AS memo
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {funding_src:Array(String)}
            GROUP BY entry_number, posting_date
            HAVING cash_cr >= 1000 AND abs(cash_cr - ar_dr) <= 0.02
        )
        SELECT
            w.entry_number AS wire_entry,
            w.posting_date AS wire_dt,
            c.entry_number AS cn_entry,
            c.posting_date AS cn_dt,
            w.cash_cr AS amt,
            w.memo AS wire_memo,
            c.memo AS cn_memo
        FROM refund_wires w
        JOIN cn c
          ON abs(w.cash_cr - c.ar_cr) <= 0.02
         AND dateDiff('day', c.posting_date, w.posting_date) BETWEEN 0 AND 10
        ORDER BY w.cash_cr DESC, w.entry_number
        LIMIT 3
        """
    )
    for w_ent, w_dt, c_ent, c_dt, amt, w_memo, c_memo in cn_refund_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"cn_refund_wire|{c_ent}|{w_ent}"),
                family="F21_credit_note_refund_wire",
                title=f"Credit note paired with exact-penny manual refund wire (${float(amt):,.2f})",
                entity=f"{str(c_memo)[:48]} -> {w_ent}",
                signal_strength=94.5,
                exposure=float(amt),
                entry_count=2,
                diagnostic_entry=str(w_ent),
                backup_entry=str(c_ent),
                rationale=(
                    f"Sales credit note {c_ent} ({c_dt}) credited AR by ${float(amt):,.2f} and was followed "
                    f"by exact-penny manual refund wire {w_ent} ({w_dt}, Dr AR / Cr Cash)."
                ),
                expected_proving_docs=("entry_change_history", "account_holder", "customer_master", "wire_instruction"),
                metadata={"entries": [str(w_ent), str(c_ent)]},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 22: Fixed-Asset Disposal Steeply Below Net Book Value
    # (Pure double-entry: Cr Fixed Assets, Dr Cash << NBV, large disposal loss)
    # ------------------------------------------------------------------
    disposal_rows = q(
        """
        WITH disp AS (
            SELECT
                entry_number,
                posting_date,
                source,
                round(sumIf(credit, account IN {fa_acc:Array(String)}), 2) AS fa_cr,
                round(sumIf(debit, account IN {cash_acc:Array(String)}), 2) AS cash_dr,
                round(sumIf(debit, account IN {accum_depr_acc:Array(String)}), 2) AS accum_dr,
                round(sumIf(debit, account NOT IN {cash_acc:Array(String)} AND account NOT IN {accum_depr_acc:Array(String)}), 2) AS loss_dr,
                any(memo) AS memo
            FROM {db}.ledger
            WHERE dataset = {ds:String} AND source IN {prop_src:Array(String)}
            GROUP BY entry_number, posting_date, source
            HAVING fa_cr >= 10000 AND cash_dr > 0 AND loss_dr >= 10000
        )
        SELECT
            entry_number,
            posting_date,
            source,
            fa_cr,
            cash_dr,
            round(fa_cr - accum_dr, 2) AS nbv,
            loss_dr,
            round(cash_dr / nullIf(fa_cr - accum_dr, 0), 3) AS recovery_ratio,
            memo
        FROM disp
        WHERE (fa_cr - accum_dr) >= 15000
          AND cash_dr / nullIf(fa_cr - accum_dr, 0) < 0.45
        ORDER BY loss_dr DESC, entry_number
        LIMIT 3
        """
    )
    for eno, dt, src, fa_cr, cash_dr, nbv, loss_dr, ratio, memo in disposal_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"asset_undersale|{eno}"),
                family="F22_asset_disposal_undersale",
                title=f"Fixed-asset disposal steeply below NBV ({round(float(ratio)*100, 1)}% recovery)",
                entity=f"{str(memo)[:56]}",
                signal_strength=94.5,
                exposure=float(loss_dr),
                entry_count=1,
                diagnostic_entry=str(eno),
                rationale=(
                    f"{src} entry {eno} ({dt}) derecognized ${float(fa_cr):,.2f} fixed assets (NBV ${float(nbv):,.2f}) "
                    f"for only ${float(cash_dr):,.2f} cash proceeds ({round(float(ratio)*100, 1)}% recovery, loss ${float(loss_dr):,.2f})."
                ),
                expected_proving_docs=("journal_voucher", "registry_extract", "entry_correspondence", "entry_change_history"),
                metadata={"entries": [str(eno)], "nbv": float(nbv), "cash_proceeds": float(cash_dr)},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 23: Exclusive Same-Pair Collusive Wires to Unlisted Payees
    # (Unlisted entity paid >=2x exclusively by one exact (preparer, approver) duo)
    # ------------------------------------------------------------------
    collusive_wire_rows = q(
        """
        WITH w AS (
            SELECT
                entry_number,
                posting_date,
                preparer,
                approver,
                trim(extract(memo, '^Wire payment - ([^-]+?)(?: service fee| settlement| monthly retainer| monthly| per agreement| per | ret| serv| sett| inv| fee| rent| tax| dividend| payroll| purchase| Q[1-4]| [0-9]{4}|$)')) AS payee,
                round(sum(debit), 2) AS amt
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {wire_src:Array(String)}
              AND positionCaseInsensitive(memo, 'wire payment -') > 0
              AND debit >= 1000
              AND preparer != '' AND approver != '' AND preparer != approver
              AND positionCaseInsensitive(memo, 'tax') = 0
              AND positionCaseInsensitive(memo, 'dividend') = 0
              AND positionCaseInsensitive(memo, 'insurance') = 0
              AND positionCaseInsensitive(memo, 'payroll') = 0
              AND positionCaseInsensitive(memo, 'rent') = 0
              AND positionCaseInsensitive(memo, 'authority') = 0
              AND positionCaseInsensitive(memo, 'relocation') = 0
              AND positionCaseInsensitive(memo, 'dues') = 0
            GROUP BY entry_number, posting_date, preparer, approver, payee
            HAVING payee != ''
              AND lower(payee) NOT IN (SELECT lower(name) FROM {db}.suppliers WHERE dataset = {ds:String})
              AND lower(payee) NOT IN (SELECT lower(name) FROM {db}.customers WHERE dataset = {ds:String})
              AND lower(payee) NOT IN (SELECT lower(supplier) FROM {db}.disclosures WHERE dataset = {ds:String} AND supplier != '')
        )
        SELECT
            payee,
            any(preparer) AS prep,
            any(approver) AS appr,
            count() AS cnt,
            round(sum(amt), 2) AS tot_amt,
            argMax(entry_number, (amt, entry_number)) AS best_entry,
            argMin(entry_number, (amt, entry_number)) AS second_entry,
            arraySort(groupUniqArray(entry_number)) AS entries
        FROM w
        GROUP BY payee
        HAVING uniqExact(preparer) = 1
           AND uniqExact(approver) = 1
           AND cnt >= 2
           AND tot_amt >= 10000
        ORDER BY tot_amt DESC, payee
        LIMIT 2
        """
    )
    for payee, prep, appr, cnt, tot_amt, best_ent, sec_ent, entries in collusive_wire_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"collusive_unlisted_wire|{payee}"),
                family="F23_collusive_unlisted_wire",
                title=f"Exclusive duo unlisted wire payee ({payee}, {cnt} wires)",
                entity=f"{payee} ({prep} -> {appr})",
                signal_strength=94.8,
                exposure=float(tot_amt),
                entry_count=int(cnt),
                diagnostic_entry=str(best_ent),
                backup_entry=str(sec_ent) if sec_ent and sec_ent != best_ent else None,
                rationale=(
                    f"Unlisted payee '{payee}' received {cnt} manual wires (${float(tot_amt):,.2f}) "
                    f"exclusively from the same preparer/approver pair ({prep} -> {appr})."
                ),
                expected_proving_docs=("wire_instruction", "approval_record", "registry_extract", "payee_setup"),
                metadata={"entries": entries},
            )
        )

    # ------------------------------------------------------------------
    # FAMILY 24: Manual Wire Approved Above Approver's Authority Matrix Ceiling
    # ------------------------------------------------------------------
    auth_breach_rows = q(
        """
        WITH wire_hdr AS (
            SELECT
                entry_number,
                posting_date,
                source,
                approver,
                approver_id,
                round(sum(debit), 2) AS amt,
                any(memo) AS memo
            FROM {db}.ledger
            WHERE dataset = {ds:String}
              AND source IN {funding_src:Array(String)}
              AND approver != ''
              AND debit > 0
            GROUP BY entry_number, posting_date, source, approver, approver_id
            HAVING amt >= 5000
        ),
        limits AS (
            SELECT
                s.person_id AS person_id,
                s.name AS staff_name,
                s.title AS title,
                max(toFloat64OrZero(replaceAll(a.approval_limit, ',', ''))) AS lim,
                max(positionCaseInsensitive(a.approval_limit, 'unlimited') > 0 OR a.approval_limit = '') AS is_unlimited
            FROM {db}.staff s
            JOIN {db}.authority_matrix a
              ON a.dataset = s.dataset AND lower(a.title) = lower(s.title)
            WHERE s.dataset = {ds:String}
            GROUP BY s.person_id, s.name, s.title
        )
        SELECT
            w.entry_number,
            w.posting_date,
            w.source,
            w.approver,
            l.title,
            l.lim,
            w.amt,
            w.memo
        FROM wire_hdr w
        JOIN limits l
          ON (w.approver_id != '' AND w.approver_id = l.person_id)
          OR (w.approver_id = '' AND lower(w.approver) = lower(l.staff_name))
        WHERE l.is_unlimited = 0
          AND w.amt > l.lim * 1.05
          AND NOT EXISTS (
              SELECT 1 FROM {db}.delegations d
              WHERE d.dataset = {ds:String}
                AND (
                    (l.person_id != '' AND d.to_id = l.person_id)
                    OR lower(d.to_name) = lower(l.staff_name)
                )
                AND (d.valid_from IS NULL OR w.posting_date >= d.valid_from)
                AND (d.valid_to IS NULL OR w.posting_date <= d.valid_to)
          )
        ORDER BY (w.amt - l.lim) DESC, w.entry_number
        LIMIT 3
        """
    )
    for eno, dt, src, appr, title, lim, amt, memo in auth_breach_rows:
        candidates.append(
            SchemeCandidate(
                lead_id=_stable_lead_id(dataset, f"authority_breach|{eno}"),
                family="F24_authority_limit_breach",
                title=f"Manual approval above authority ceiling ({appr}, ${float(amt):,.0f} > ${float(lim):,.0f})",
                entity=f"{appr} ({title}) — {str(memo)[:42]}",
                signal_strength=94.6,
                exposure=float(amt),
                entry_count=1,
                diagnostic_entry=str(eno),
                rationale=(
                    f"{src} entry {eno} ({dt}, ${float(amt):,.2f}) was approved by {appr} ({title}), "
                    f"exceeding their ${float(lim):,.2f} authority_matrix limit with no active delegation."
                ),
                expected_proving_docs=("approval_record", "journal_voucher", "registry_extract", "payee_setup"),
                metadata={"entries": [str(eno)], "approval_limit": float(lim)},
            )
        )

    # ------------------------------------------------------------------
    # Attach settled AP evidence to the qualifying invoices before ranking.
    # Invoice references are only unique within a supplier. Require the full
    # invoice amount on the disbursement and an unambiguous invoice reference.
    evidence_by_lead = [
        {entry for entry in (c.diagnostic_entry, c.backup_entry, *c.metadata.get("entries", [])) if entry}
        for c in candidates
    ]
    evidence_entries = sorted(set().union(*evidence_by_lead))
    if evidence_entries:
        settled_rows = q(
            """
            WITH invoice_postings AS (
                SELECT
                    entry_number AS invoice_entry,
                    min(posting_date) AS invoice_date,
                    lowerUTF8(trim(extract(memo, '(?i)^(.+?)[[:space:]]+inv[[:space:]]+'))) AS supplier,
                    lowerUTF8(trim(document_number)) AS invoice_ref,
                    sum(credit) AS gross
                FROM {db}.ledger
                WHERE dataset = {ds:String} AND source IN {ap_src:Array(String)} AND credit > 0
                GROUP BY invoice_entry, supplier, invoice_ref
                HAVING supplier != '' AND invoice_ref != ''
            ), invoice_keys AS (
                SELECT supplier, invoice_ref
                FROM invoice_postings
                GROUP BY supplier, invoice_ref
                HAVING uniqExact(invoice_entry) = 1
                   AND countIf(invoice_entry IN {evidence_entries:Array(String)}) > 0
            ), disbursements AS (
                SELECT
                    entry_number AS paid_entry,
                    min(posting_date) AS paid_date,
                    lowerUTF8(trim(extract(memo, '(?i)^ap[[:space:]]+(?:pymt|payment)[[:space:]]*-[[:space:]]*(.+?)[[:space:]]+inv[[:space:]]+'))) AS supplier,
                    lowerUTF8(trim(extract(memo, '(?i)[[:space:]]inv[[:space:]]+([^[:space:]]+)[[:space:]]*$'))) AS invoice_ref,
                    sum(debit) AS paid_amount
                FROM {db}.ledger
                WHERE dataset = {ds:String} AND source IN {cd_src:Array(String)} AND debit > 0
                GROUP BY paid_entry, supplier, invoice_ref
                HAVING supplier != '' AND invoice_ref != ''
            )
            SELECT i.invoice_entry, arraySort(groupUniqArray(p.paid_entry)) AS payment_entries
            FROM invoice_postings i
            INNER JOIN invoice_keys k ON i.supplier = k.supplier AND i.invoice_ref = k.invoice_ref
            INNER JOIN disbursements p ON i.supplier = p.supplier AND i.invoice_ref = p.invoice_ref
            WHERE p.paid_date >= i.invoice_date AND p.paid_amount = i.gross
            GROUP BY i.invoice_entry
            """,
            {"evidence_entries": evidence_entries},
        )
        payments_by_invoice = dict(settled_rows)
        for candidate, entries in zip(candidates, evidence_by_lead, strict=True):
            linked = {payment for entry in entries for payment in payments_by_invoice.get(entry, ())}
            if linked:
                candidate.metadata["entries"] = sorted(entries | linked)
            backup_payments = payments_by_invoice.get(candidate.backup_entry, ())
            if len(backup_payments) == 1 and backup_payments[0] not in payments_by_invoice.get(
                candidate.diagnostic_entry, ()
            ):
                candidate.metadata["backup_disbursement"] = backup_payments[0]

    # ------------------------------------------------------------------
    # Portfolio Scheduling: Preserve family diversity within each signal tier.
    # ------------------------------------------------------------------
    high_priority: dict[str, list[SchemeCandidate]] = {}
    review_priority: dict[str, list[SchemeCandidate]] = {}
    remaining: dict[str, list[SchemeCandidate]] = {}
    documented_routes: dict[str, list[SchemeCandidate]] = {}
    for c in sorted(candidates, key=lambda x: (-x.signal_strength, -x.exposure)):
        early_slot = (
            c.signal_strength >= HIGH_SIGNAL_MIN
            and len(high_priority.get(c.family, ())) < MAX_HIGH_SIGNAL_PER_FAMILY
        )
        review_slot = (
            REVIEW_SIGNAL_MIN <= c.signal_strength < HIGH_SIGNAL_MIN
            and len(review_priority.get(c.family, ())) < MAX_REVIEW_PER_FAMILY
        )
        if c.signal_strength < REVIEW_SIGNAL_MIN and c.metadata.get("documented_wire_route"):
            families = documented_routes
        elif early_slot:
            families = high_priority
        elif review_slot:
            families = review_priority
        else:
            families = remaining
        families.setdefault(c.family, []).append(c)

    portfolio: list[SchemeCandidate] = []
    for families in (high_priority, review_priority, remaining, documented_routes):
        max_depth = max((len(leads) for leads in families.values()), default=0)
        for depth in range(max_depth):
            for leads in families.values():
                if depth < len(leads):
                    portfolio.append(leads[depth])

    elapsed = round(time.perf_counter() - t0, 3)
    empty_roles = {
        "journal": [k for k, v in roles["journal"].items() if not v],
        "account": [k for k, v in roles["account"].items() if not v],
    }
    ranked_leads = [asdict(candidate) for candidate in portfolio]
    return {
        "dataset": dataset,
        "engine": "clickhouse_cloud",
        "runtime_seconds": elapsed,
        "families_covered": len({candidate.family for candidate in candidates}),
        "total_candidates": len(portfolio),
        "auto_cleared_count": len(auto_clears),
        "resolved_roles": roles,
        "role_diagnostics": empty_roles,
        "dynamic_thresholds": {
            "expense_limit": expense_limit,
            "ap_auto_review_limit": ap_auto_review_limit,
        },
        "portfolio": ranked_leads,
        "recommended_request_entries": recommend_request_order(ranked_leads),
        "auto_clears": [asdict(a) for a in auto_clears],
    }


def convert_candidates_to_scan_bundle(mined: dict[str, Any]) -> dict[str, Any]:
    """Adapt `mine_schemes_clickhouse` output to canonical `run_scan.py` / `CONTRACT.md` ScanBundle shape.

    Allows `forensics/run_scan.py` and `pbc_ai/final_run.py` to consume the ClickHouse
    scheme miner directly without modifying downstream shortlist/plan schemas.
    """
    leads: list[dict[str, Any]] = []
    total_exposure = 0.0
    for rank, cand in enumerate(mined.get("portfolio") or [], 1):
        diag_ids: list[str] = []
        for k in ("diagnostic_entry", "backup_entry"):
            val = str(cand.get(k) or "").strip()
            if val and val not in diag_ids:
                diag_ids.append(val)
        meta = cand.get("metadata") or {}
        extra_entries = [str(e) for e in (meta.get("entries") or []) if e]
        all_entries = list(dict.fromkeys([*diag_ids, *extra_entries]))
        exp = float(cand.get("exposure") or 0.0)
        total_exposure += exp
        leads.append(
            {
                "lead_id": str(cand["lead_id"]),
                "rank": rank,
                "title": str(cand.get("title") or ""),
                "typologies": [str(cand.get("family") or "unknown")],
                "entity_name": str(cand.get("entity") or ""),
                "primary_person": None,  # CONTRACT §1: never pre-judge actor before PBC docs
                "exposure_amount": round(exp, 2),
                "distinct_entry_count": int(cand.get("entry_count") or len(all_entries)),
                "diagnostic_transaction_ids": diag_ids,
                "transaction_ids": all_entries,
                "signals": [
                    {
                        "code": str(cand.get("family") or "scheme_miner"),
                        "summary": str(cand.get("rationale") or ""),
                        "record_paths": [],
                    }
                ],
                "expected_proving_docs": list(cand.get("expected_proving_docs") or []),
                "metadata": meta,
            }
        )

    cleared = [
        {
            "lead_id": _stable_lead_id(str(mined.get("dataset") or "unknown"), f"clear|{c['family']}|{c['entity']}"),
            "title": f"{c['family']}: {c['entity']}",
            "entity_name": str(c.get("entity") or ""),
            "cleared_reason": str(c.get("reason") or ""),
            "distinct_entry_count": int(c.get("evidence_count") or 0),
        }
        for c in (mined.get("auto_clears") or [])
    ]

    return {
        "dataset": str(mined.get("dataset") or "unknown"),
        "engine": str(mined.get("engine") or "clickhouse_cloud"),
        "runtime_seconds": float(mined.get("runtime_seconds") or 0.0),
        "suspects_count": len(leads),
        "cleared_count": len(cleared),
        "total_exposure": round(total_exposure, 2),
        "resolved_roles": mined.get("resolved_roles") or {},
        "dynamic_thresholds": mined.get("dynamic_thresholds") or {},
        "leads": leads,
        "cleared": cleared,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="First-principles ClickHouse Cloud 0-PBC scheme miner")
    parser.add_argument("--dataset", default="practice", help="ClickHouse dataset partition ID (e.g. practice, final, gym-inject-101, scale10)")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    result = mine_schemes_clickhouse(args.dataset)
    print(
        f"ClickHouse Cloud 0-PBC Scheme Miner ({result['dataset']}): "
        f"{result['total_candidates']} high-signal schemes across {result['families_covered']} orthogonal families "
        f"({result['auto_cleared_count']} look-alikes auto-cleared) in {result['runtime_seconds']}s\n"
    )
    print("=== ROUND-1 PORTFOLIO SCHEDULE (Priority tiers with family interleaving) ===")
    for idx, c in enumerate(result["portfolio"], 1):
        print(
            f"{idx:2d}. [{c['family']:<34s}] {c['lead_id']} sig={c['signal_strength']:4.1f} "
            f"exp=${c['exposure']:10,.2f} diag={c['diagnostic_entry']} | {c['title']}"
        )
        print(f"    -> {c['rationale']}")

    print(f"\n=== ZERO-PBC AUTO-CLEARS ({result['auto_cleared_count']}) ===")
    for a in result["auto_clears"]:
        print(f"  [CLEAR:{a['family']}] {a['entity']} — {a['reason']}")

    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
