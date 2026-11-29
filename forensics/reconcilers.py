"""Zero-PBC corporate records reconcilers for Audit Clue.

Overview:
    Reconciles the general ledger against all free company records in ``records/`` before
    spending any metered Cortea PBC document requests. Runs six modular reconcilers in
    priority order:
      1. Schedule reconciliation (rent schedules & leases, loan statements & agreements,
         tax filings reading the real ``Tax authority`` header, and insurance policies).
      2. Opening items reconciliation (party/amount mismatches, double settlements, and
         receivables lapping).
      3. Headcount and payroll reconciliation (organisation manual headcounts & staff
         directory vs monthly paid employees).
      4. Item master and inventory reconciliation (count gains / phantom stock, unstocked
         site movements, and adjustments large relative to standard cost * typical quantity).
      5. Authority, delegations, and disclosures reconciliation (approval limits, delegation
         date windows and scope, out-of-scope approvals, and late conflict disclosures).
      6. Share register and property titles reconciliation (staff/counterparty owner or
         director overlap, and land/building postings vs property title & purchase files).

Use cases:
    - ``run_reconcilers(dataset_dir)`` returns suspect leads in the exact dict shape
      produced by ``forensics/detectors.py``, enriched with ``reconciler`` and
      ``recommended_pbc`` (cheapest decisive document to prove or clear each lead).
    - ``run_auto_clears(dataset_dir)`` returns routine entries proven clean against the
      free records at zero PBC cost.
    - Gracefully skips any reconciler whose source records are absent in a dataset.
"""

from __future__ import annotations

import datetime as dt
import re
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from forensics.case_ids import find_references, trailing_employee_id
from forensics.config import (
    RECONCILER_AUTHORITY_LIMIT_TOLERANCE,
    RECONCILER_HEADCOUNT_EXCESS_TOLERANCE,
    RECONCILER_INVENTORY_GAIN_MIN_AMOUNT,
    RECONCILER_ITEM_ADJ_COST_RATIO,
    RECONCILER_ITEM_ADJ_MIN_AMOUNT,
    RECONCILER_OPENING_ITEM_TOLERANCE,
    RECONCILER_PROPERTY_AMOUNT_TOLERANCE,
    RECONCILER_SCHEDULE_TOLERANCE,
)
from forensics.reconciler_io import (
    ReconcilerContext,
    build_clear_dict,
    build_lead_dict,
    extract_period_ym,
    extract_site_id,
    extract_wire_payee,
    first_nonempty,
    load_reconciler_context,
    norm_text,
    parse_date,
    parse_insurance_instalments,
    parse_kv_doc_fields,
    parse_money,
    parse_org_manual_text,
    parse_person_ref,
    parse_property_transfers,
    strip_party_id,
)

_EMP_NO_RE = re.compile(r"\bemployee\s+(\d+)\b", re.I)
_DEPOSIT_PAYER_RE = re.compile(r"^Deposit\s*-\s*(.+)$", re.I)
_AP_PYMT_RE = re.compile(r"^AP pymt\s*-\s*(.+?)\s+inv\s+(\S+)$", re.I)
_PERSON_OWN_DIR_RE = re.compile(
    r"(?:shareholder|owner|director|beneficial owner|officer)\s*[:|\-]\s*([A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+)",
    re.I,
)


def _actors_for_entries(
    ctx: ReconcilerContext,
    entry_ids: list[str],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    """Inspect Preparer/Approver IDs on ``entry_ids`` and build candidate actor metadata.

    Avoids naming a routine AP/GL clerk as the sole ``primary_person`` when an approver exists,
    and attaches an ``ap_clerk_trap_warning`` whenever a routine clerk appears on the entries.
    """
    if not entry_ids:
        return None, [], None
    sample = entry_ids[:500]
    placeholders = ", ".join(["?"] * len(sample))
    rows = ctx.con.execute(
        f"""
        SELECT DISTINCT "Preparer ID", "Approver ID"
        FROM ledger
        WHERE "Entry number" IN ({placeholders})
        ORDER BY "Preparer ID", "Approver ID"
        """,
        sample,
    ).fetchall()

    prep_pids: list[str] = []
    appr_pids: list[str] = []
    for prep, appr in rows:
        if prep and str(prep).strip() and str(prep).strip() not in prep_pids:
            prep_pids.append(str(prep).strip())
        if appr and str(appr).strip() and str(appr).strip() not in appr_pids:
            appr_pids.append(str(appr).strip())

    related: list[dict[str, Any]] = []
    for pid in appr_pids:
        p = ctx.person_dict(pid, role="approver")
        if p:
            related.append(p)
    for pid in prep_pids:
        p = ctx.person_dict(pid, role="preparer")
        if p:
            related.append(p)

    # Prefer a non-clerk approver as primary_person; otherwise leave primary_person unknown (None)
    # with candidates in related_people to respect the AP-clerk trap rule.
    non_clerk_apprs = [pid for pid in appr_pids if pid not in ctx.ap_clerk_pids]
    primary = ctx.person_dict(non_clerk_apprs[0]) if len(non_clerk_apprs) == 1 else None

    clerks = [ctx.staff_by_pid[p]["Name"] for p in prep_pids + appr_pids if p in ctx.ap_clerk_pids and p in ctx.staff_by_pid]
    trap_warn = None
    if clerks:
        unique_clerks = ", ".join(dict.fromkeys(clerks))
        trap_warn = (
            f"Routine clerk(s) ({unique_clerks}) appear as preparer/approver; verify who initiated "
            "or authorized the underlying record before accusing."
        )
    return primary, related, trap_warn


def _entry_is_opening_carryforward(memo: str | None) -> bool:
    """Return True for prior-year opening balance carry-forward journal entries."""
    m = (memo or "").lower()
    return "opening balance" in m and "carried forward" in m


def _entry_is_routine_accrual_or_reclass(memo: str | None) -> bool:
    """Return True for routine accrual, reversal, or account-review reclassification memos."""
    m = (memo or "").lower().strip()
    return (
        m.startswith("reclass ")
        or m.startswith("accrual -")
        or m.startswith("reversal of ")
        or _entry_is_opening_carryforward(m)
    )


def _extract_board_and_capital_entries(ctx: ReconcilerContext) -> set[str]:
    """Collect Entry numbers explicitly authorized in board resolutions or capital event files."""
    entries: set[str] = set()
    for _, doc in ctx.docs_by_kind_or_prefix("board_resolution", ("board_resolution/",)):
        entries.update(re.findall(r"\b[A-Z]{2,4}-\d{4}-\d+\b", doc["text"]))
    for _, doc in ctx.docs_by_kind_or_prefix("capital_event", ("capital_event/",)):
        entries.update(re.findall(r"\b[A-Z]{2,4}-\d{4}-\d+\b", doc["text"]))
    for _, doc in ctx.docs_by_kind_or_prefix("property_purchase_file", ("property_purchase_file/",)):
        entries.update(re.findall(r"\b[A-Z]{2,4}-\d{4}-\d+\b", doc["text"]))
    return entries


# ---------------------------------------------------------------------------
# 1. Schedule Reconciliation (Rent/Lease, Loan, Tax Filings, Insurance)
# ---------------------------------------------------------------------------

def _reconcile_schedules(ctx: ReconcilerContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Reconcile rent, loan, tax, and insurance ledger postings against free schedules/contracts."""
    leads: list[dict[str, Any]] = []
    clears: list[dict[str, Any]] = []
    tol = RECONCILER_SCHEDULE_TOLERANCE

    board_entries = _extract_board_and_capital_entries(ctx)

    # --- 1A. Rent schedules & lease agreements ---
    rent_csvs = ctx.csv_by_kind_or_prefix("rent_schedule", ("rent_schedule/",))
    lease_docs = ctx.docs_by_kind_or_prefix("lease_agreement", ("lease_agreement/",))
    if rent_csvs or lease_docs:
        leases_by_id: dict[str, dict[str, Any]] = {}
        leases_by_lessor: dict[str, list[dict[str, Any]]] = defaultdict(list)
        rent_sched_by_entry: dict[str, dict[str, Any]] = {}
        rent_sched_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

        for rel_path, doc in lease_docs:
            kv = parse_kv_doc_fields(doc["text"])
            lease_id = Path(rel_path).stem
            lessor = ""
            for ln in doc["text"].splitlines():
                clean = ln.strip(" |")
                if not clean or norm_text(clean) == norm_text(ctx.company_name):
                    continue
                if re.search(r"\b(?:LLC|Inc|Ltd|Corp|LLP|Co|Properties|Estates|Realty)\b", clean) and "Lease" not in clean and "Synthetic" not in clean:
                    lessor = clean
                    break
            info = {
                "lease_id": lease_id,
                "lessor": lessor,
                "term_starts": parse_date(kv.get("term starts")),
                "term_ends": parse_date(kv.get("term ends")),
                "monthly_rent": parse_money(kv.get("monthly rent")),
                "premises": kv.get("premises", ""),
                "path": rel_path,
            }
            leases_by_id[lease_id] = info
            if lessor:
                leases_by_lessor[norm_text(lessor)].append(info)

        for rel_path, meta, rows in rent_csvs:
            lease_id = meta.get("Lease") or Path(rel_path).stem
            lessor = meta.get("Lessor", "").strip()
            term_starts = parse_date(meta.get("Term starts"))
            term_ends = parse_date(meta.get("Term ends"))
            monthly_rent = parse_money(meta.get("Monthly rent"))
            premises = meta.get("Premises", "").strip()
            lease_info = leases_by_id.get(lease_id, {})
            if not lessor:
                lessor = lease_info.get("lessor", "")
            if term_starts is None:
                term_starts = lease_info.get("term_starts")
            if term_ends is None:
                term_ends = lease_info.get("term_ends")
            if monthly_rent is None:
                monthly_rent = lease_info.get("monthly_rent")
            if not premises:
                premises = lease_info.get("premises", "")

            merged_lease = {
                "lease_id": lease_id,
                "lessor": lessor,
                "term_starts": term_starts,
                "term_ends": term_ends,
                "monthly_rent": monthly_rent,
                "premises": premises,
                "path": rel_path,
            }
            leases_by_id[lease_id] = merged_lease
            if lessor and merged_lease not in leases_by_lessor[norm_text(lessor)]:
                leases_by_lessor[norm_text(lessor)].append(merged_lease)

            for r in rows:
                je = first_nonempty(r, ("Journal entry", "Entry number", "Journal"))
                period = first_nonempty(r, ("Period", "Month"))
                amt = parse_money(first_nonempty(r, ("Amount", "Rent", "Payment")))
                paid_on = parse_date(first_nonempty(r, ("Paid on", "Date")))
                rec = {
                    "lease_id": lease_id,
                    "lessor": lessor,
                    "period": period,
                    "amount": amt,
                    "paid_on": paid_on,
                    "term_starts": term_starts,
                    "term_ends": term_ends,
                    "monthly_rent": monthly_rent,
                    "premises": premises,
                    "path": rel_path,
                }
                if je:
                    rent_sched_by_entry[je] = rec
                if lessor and period:
                    rent_sched_by_key[(norm_text(lessor), period)].append(rec)

        rent_rows = ctx.con.execute(
            """
            SELECT "Entry number", MIN("Posting date") AS dt, MIN("Source") AS src,
                   SUM(COALESCE("Debit", 0.0)) AS dr, SUM(COALESCE("Credit", 0.0)) AS cr,
                   MIN("Memo") AS memo, MAX("Preparer ID") AS prep, MAX("Approver ID") AS appr
            FROM ledger
            WHERE account_is("Account", 'rent')
            GROUP BY "Entry number"
            ORDER BY 1
            """
        ).fetchall()

        rent_cleared: list[str] = []
        rent_overpaid: list[tuple[str, str, float, float, str]] = []
        rent_expired: list[tuple[str, str, str, str, float]] = []
        rent_unscheduled: list[tuple[str, str, float, str]] = []
        rent_unlisted_by_payee: dict[str, list[tuple[str, dt.date | None, float, str]]] = defaultdict(list)

        known_lessors_norm = set(leases_by_lessor.keys())

        for en, post_dt_raw, src, dr, cr, memo, _prep, _appr in rent_rows:
            if _entry_is_routine_accrual_or_reclass(memo) or dr <= 0.0:
                continue
            post_dt = parse_date(post_dt_raw)
            payee = extract_wire_payee(memo)
            payee_norm = norm_text(payee)
            period = extract_period_ym(memo) or (post_dt.strftime("%Y-%m") if post_dt else "")
            is_wire = (memo or "").lower().startswith("wire payment")
            is_property_rent = str(src or "").lower() == "property"

            sched = rent_sched_by_entry.get(en)
            if sched is None and payee_norm and period:
                cands = rent_sched_by_key.get((payee_norm, period), [])
                if cands:
                    sched = min(cands, key=lambda c: abs((c["amount"] or 0.0) - dr))

            if sched is not None:
                exp_amt = sched["amount"] if sched["amount"] is not None else sched["monthly_rent"]
                lessor_norm = norm_text(sched["lessor"])
                counterparty_ok = not payee_norm or not lessor_norm or lessor_norm in payee_norm or payee_norm in lessor_norm
                # Check active term (allowing another lease on the same lessor/premises to renew)
                in_term = True
                if post_dt and sched["term_ends"] and post_dt > sched["term_ends"]:
                    # Check if lessor has an active renewal covering post_dt
                    renewed = any(
                        (l["term_starts"] is None or l["term_starts"] <= post_dt)
                        and (l["term_ends"] is None or post_dt <= l["term_ends"])
                        for l in leases_by_lessor.get(lessor_norm, [])
                    )
                    if not renewed:
                        in_term = False

                if not counterparty_ok:
                    rent_unlisted_by_payee[payee or "Unknown payee"].append((en, post_dt, dr, memo or ""))
                elif not in_term:
                    rent_expired.append((en, sched["lessor"], str(post_dt), str(sched["term_ends"]), dr))
                elif exp_amt is not None and dr > exp_amt + tol:
                    rent_overpaid.append((en, sched["lessor"], dr, exp_amt, sched["lease_id"]))
                elif exp_amt is not None and abs(dr - exp_amt) <= tol:
                    rent_cleared.append(en)
                else:
                    rent_unscheduled.append((en, payee or sched["lessor"], dr, memo or ""))
            else:
                # No schedule entry matched
                if is_property_rent or (is_wire and "rent" in (memo or "").lower()):
                    # Check if paid to a known lessor after all their leases expired
                    if payee_norm in known_lessors_norm and post_dt:
                        lessor_leases = leases_by_lessor[payee_norm]
                        active = [
                            l for l in lessor_leases
                            if (l["term_starts"] is None or l["term_starts"] <= post_dt)
                            and (l["term_ends"] is None or post_dt <= l["term_ends"])
                        ]
                        if not active:
                            latest_end = max((l["term_ends"] for l in lessor_leases if l["term_ends"]), default=None)
                            rent_expired.append((en, payee, str(post_dt), str(latest_end), dr))
                        else:
                            rent_unscheduled.append((en, payee, dr, memo or ""))
                    elif payee_norm and payee_norm not in ctx.suppliers_norm:
                        rent_unlisted_by_payee[payee].append((en, post_dt, dr, memo or ""))
                    else:
                        rent_unscheduled.append((en, payee or "Unknown", dr, memo or ""))
                elif is_wire and payee_norm and payee_norm not in ctx.suppliers_norm and payee_norm not in known_lessors_norm:
                    rent_unlisted_by_payee[payee].append((en, post_dt, dr, memo or ""))

        if rent_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Scheduled Rent Payments Reconciled ({len(rent_cleared)} entries)",
                    cleared_reason="Exact match to rent_schedule CSV and active lease_agreement terms (amount, lessor, period).",
                    all_transaction_ids=rent_cleared,
                    typologies=["schedule_reconciled_rent"],
                    entity_name="Scheduled Lessors",
                    entity_id="schedule-rent",
                )
            )

        if rent_overpaid:
            eids = [x[0] for x in rent_overpaid]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(rent_overpaid, key=lambda x: x[2] - x[3])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Rent Payments Above Lease Schedule ({len(rent_overpaid)} entries)",
                    typologies=["schedule_rent_overpayment"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in rent_overpaid if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "RENT_ABOVE_SCHEDULE",
                            "severity": "high",
                            "summary": (
                                f"{len(rent_overpaid)} rent posting(s) exceed scheduled lease rent "
                                f"(e.g. {top[0]} to {top[1]}: posted ${top[2]:,.2f} vs scheduled ${top[3]:,.2f} under {top[4]})."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_instruction",
                        "reason": f"verify why ${top[2]:,.2f} was paid vs ${top[3]:,.2f} scheduled on lease {top[4]}",
                    },
                    base_risk=84.0,
                    evoi_bonus=8.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id=f"lease-{top[4]}",
                    ap_clerk_trap_warning=trap,
                )
            )

        if rent_expired:
            eids = [x[0] for x in rent_expired]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(rent_expired, key=lambda x: x[4])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Rent Payments After Lease Expiry ({len(rent_expired)} entries)",
                    typologies=["schedule_rent_post_expiry"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in rent_expired if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "RENT_AFTER_EXPIRY",
                            "severity": "high",
                            "summary": (
                                f"{len(rent_expired)} rent payment(s) posted after lease expiration with no renewal "
                                f"(e.g. {top[0]} to {top[1]} on {top[2]}, lease ended {top[3]}, ${top[4]:,.2f})."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_instruction",
                        "reason": f"confirm authorization and beneficiary for post-expiry rent payment on {top[2]}",
                    },
                    base_risk=86.0,
                    evoi_bonus=8.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id=f"lessor-{norm_text(top[1])[:24]}",
                    ap_clerk_trap_warning=trap,
                )
            )

        if rent_unscheduled:
            eids = [x[0] for x in rent_unscheduled]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(rent_unscheduled, key=lambda x: x[2])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Unscheduled Rent Payments ({len(rent_unscheduled)} entries)",
                    typologies=["schedule_rent_unscheduled"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in rent_unscheduled if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "RENT_NO_SCHEDULE_LINE",
                            "severity": "high",
                            "summary": (
                                f"{len(rent_unscheduled)} rent posting(s) have no matching rent_schedule line "
                                f"(e.g. {top[0]} to {top[1]} for ${top[2]:,.2f}: '{top[3]}')."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_instruction",
                        "reason": "verify lease agreement and beneficiary for unscheduled rent payment",
                    },
                    base_risk=82.0,
                    evoi_bonus=7.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id="unscheduled-rent",
                    ap_clerk_trap_warning=trap,
                )
            )

        if rent_unlisted_by_payee:
            all_eids = [item[0] for items in rent_unlisted_by_payee.values() for item in items]
            primary, related, trap = _actors_for_entries(ctx, all_eids)
            top_payee, top_items = max(
                rent_unlisted_by_payee.items(),
                key=lambda kv: sum(x[2] for x in kv[1]),
            )
            top_tx = max(top_items, key=lambda x: x[2])
            extra = len(rent_unlisted_by_payee) - 1
            ent_label = f"{top_payee} (+{extra} unlisted)" if extra > 0 else top_payee
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Unlisted Payee Wires on Rent Account ({ent_label})",
                    typologies=["schedule_unlisted_counterparty"],
                    all_transaction_ids=all_eids,
                    diagnostic_transaction_ids=[top_tx[0]] + [e for e in all_eids if e != top_tx[0]][:2],
                    signals=[
                        {
                            "code": "RENT_UNLISTED_COUNTERPARTY",
                            "severity": "high",
                            "summary": (
                                f"{len(all_eids)} wire(s) to {len(rent_unlisted_by_payee)} payee(s) posted to RENT "
                                f"with no lease schedule and absent from supplier-list.csv "
                                f"(largest: {top_tx[0]} to {top_payee}, ${top_tx[2]:,.2f})."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top_tx[0],
                        "document_type": "payee_setup",
                        "reason": f"identify owner/bank account behind unlisted rent-account payee {top_payee}",
                    },
                    base_risk=76.0,
                    evoi_bonus=5.0,
                    primary_person=None,
                    related_people=related,
                    entity_name=ent_label,
                    entity_id=f"unlisted-rent-{norm_text(top_payee)[:20]}",
                    ap_clerk_trap_warning=trap,
                )
            )

    # --- 1B. Loan statements & loan agreements ---
    loan_csvs = ctx.csv_by_kind_or_prefix("loan_statement", ("loan_statement/",))
    loan_docs = ctx.docs_by_kind_or_prefix("loan_agreement", ("loan_agreement/",))
    if loan_csvs or loan_docs:
        loan_by_entry: dict[str, dict[str, Any]] = {}
        loan_facilities: dict[str, dict[str, Any]] = {}
        known_lenders_norm: set[str] = set()

        for rel_path, doc in loan_docs:
            kv = parse_kv_doc_fields(doc["text"])
            fac = Path(rel_path).stem
            lender = ""
            for ln in doc["text"].splitlines():
                clean = ln.strip(" |")
                if re.search(r"\b(?:Bank|Capital|Credit|Finance|Corp|LLC|Ltd|Inc)\b", clean) and norm_text(clean) != norm_text(ctx.company_name) and "Synthetic" not in clean and "Facility" not in clean:
                    lender = clean
                    break
            loan_facilities[fac] = {
                "facility": fac,
                "lender": lender,
                "maturity": parse_date(kv.get("maturity")),
                "limit": parse_money(kv.get("facility limit")),
                "path": rel_path,
            }
            if lender:
                known_lenders_norm.add(norm_text(lender))

        for rel_path, meta, rows in loan_csvs:
            fac = meta.get("Facility") or Path(rel_path).stem
            lender = meta.get("Lender") or meta.get("Source") or loan_facilities.get(fac, {}).get("lender", "")
            maturity = parse_date(meta.get("Maturity")) or loan_facilities.get(fac, {}).get("maturity")
            if lender:
                known_lenders_norm.add(norm_text(lender))
            loan_facilities[fac] = {
                "facility": fac,
                "lender": lender,
                "maturity": maturity,
                "limit": parse_money(meta.get("Facility limit")),
                "path": rel_path,
            }
            for r in rows:
                je = first_nonempty(r, ("Journal entry", "Entry number"))
                amt = parse_money(first_nonempty(r, ("Amount",)))
                if je:
                    loan_by_entry[je] = {
                        "facility": fac,
                        "lender": lender,
                        "type": first_nonempty(r, ("Type",)),
                        "period": first_nonempty(r, ("Period",)),
                        "amount": amt,
                        "date": parse_date(first_nonempty(r, ("Date",))),
                        "maturity": maturity,
                        "path": rel_path,
                    }

        loan_rows = ctx.con.execute(
            """
            SELECT "Entry number", MIN("Posting date") AS dt, MIN("Source") AS src,
                   SUM(COALESCE("Debit", 0.0)) AS dr, MIN("Memo") AS memo
            FROM ledger
            WHERE journal_is("Source", 'treasury')
               OR account_is("Account", 'debt')
               OR account_is("Account", 'interest_expense')
               OR account_is("Account", 'interest_expense')
            GROUP BY "Entry number"
            ORDER BY 1
            """
        ).fetchall()

        loan_cleared: list[str] = []
        loan_mismatches: list[tuple[str, str, float, float, str]] = []
        loan_unscheduled: list[tuple[str, dt.date | None, float, str]] = []

        for en, post_dt_raw, _src, dr, memo in loan_rows:
            if _entry_is_opening_carryforward(memo) or en in board_entries:
                continue
            post_dt = parse_date(post_dt_raw)
            sched = loan_by_entry.get(en)
            if sched is not None:
                exp_amt = sched["amount"]
                expired = bool(post_dt and sched["maturity"] and post_dt > sched["maturity"])
                lender_norm = norm_text(sched["lender"])
                memo_l = norm_text(memo)
                # Accruals often omit lender name ("Interest accrual TL-01 2025-01"); cash payments include lender
                is_accrual = "accrual" in (sched["type"] or "").lower()
                lender_mismatch = (
                    not is_accrual
                    and lender_norm
                    and "wire payment" in memo_l
                    and lender_norm not in memo_l
                )
                if expired:
                    loan_mismatches.append((en, sched["facility"], dr, exp_amt or 0.0, f"posted {post_dt} after maturity {sched['maturity']}"))
                elif lender_mismatch:
                    loan_mismatches.append((en, sched["facility"], dr, exp_amt or 0.0, f"counterparty differs from lender {sched['lender']}"))
                elif exp_amt is not None and abs(dr - exp_amt) > tol:
                    loan_mismatches.append((en, sched["facility"], dr, exp_amt, f"posted ${dr:,.2f} vs loan statement ${exp_amt:,.2f}"))
                else:
                    loan_cleared.append(en)
            else:
                # Unscheduled Treasury / loan entry not backed by board resolution or capital event
                loan_unscheduled.append((en, post_dt, dr, memo or ""))

        if loan_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Loan Statement Postings Reconciled ({len(loan_cleared)} entries)",
                    cleared_reason="Exact match to loan_statement CSV and loan_agreement facility terms.",
                    all_transaction_ids=loan_cleared,
                    typologies=["schedule_reconciled_loan"],
                    entity_name="Scheduled Lenders",
                    entity_id="schedule-loan",
                )
            )
        if loan_mismatches:
            eids = [x[0] for x in loan_mismatches]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(loan_mismatches, key=lambda x: abs(x[2] - x[3]) + x[2] * 0.01)
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Loan Posting Mismatch vs Facility Statement ({len(loan_mismatches)} entries)",
                    typologies=["schedule_loan_mismatch"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in loan_mismatches if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "LOAN_SCHEDULE_MISMATCH",
                            "severity": "high",
                            "summary": f"{len(loan_mismatches)} loan/interest entry(ies) disagree with loan_statement ({top[0]} on {top[1]}: {top[4]}).",
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "bank_statement",
                        "reason": f"confirm actual bank debit and counterparty on facility {top[1]}",
                    },
                    base_risk=85.0,
                    evoi_bonus=8.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id=f"loan-{top[1]}",
                    ap_clerk_trap_warning=trap,
                )
            )
        if loan_unscheduled:
            eids = [x[0] for x in loan_unscheduled]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(loan_unscheduled, key=lambda x: x[2])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Unscheduled Loan / Treasury Postings ({len(loan_unscheduled)} entries)",
                    typologies=["schedule_loan_unscheduled"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in loan_unscheduled if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "LOAN_NO_STATEMENT_LINE",
                            "severity": "high",
                            "summary": f"{len(loan_unscheduled)} Treasury/loan entry(ies) do not match any loan_statement or board resolution (e.g. {top[0]}: ${top[2]:,.2f}, '{top[3]}').",
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_confirmation",
                        "reason": "verify authorization and recipient for unscheduled Treasury/loan entry",
                    },
                    base_risk=83.0,
                    evoi_bonus=7.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name="Unscheduled Treasury",
                    entity_id="schedule-loan-unmatched",
                    ap_clerk_trap_warning=trap,
                )
            )

    # --- 1C. Tax filings (reading real header "Tax authority") ---
    tax_csvs = ctx.csv_by_kind_or_prefix("tax_filings", ("tax_filings/",))
    if tax_csvs:
        tax_by_entry: dict[str, dict[str, Any]] = {}
        tax_authorities_norm: set[str] = set()
        for rel_path, _meta, rows in tax_csvs:
            for r in rows:
                je = first_nonempty(r, ("Journal entry", "Entry number"))
                # Explicitly prefer the real header "Tax authority" before fallback aliases
                authority = first_nonempty(r, ("Tax authority", "Authority", "Payee", "Recipient", "Agency"))
                amt = parse_money(first_nonempty(r, ("Amount",)))
                if authority:
                    tax_authorities_norm.add(norm_text(authority))
                if je:
                    tax_by_entry[je] = {
                        "authority": authority,
                        "tax": first_nonempty(r, ("Tax", "Type")),
                        "period": first_nonempty(r, ("Period",)),
                        "filed_on": parse_date(first_nonempty(r, ("Filed on", "Date"))),
                        "amount": amt,
                        "path": rel_path,
                    }

        # Owned sites from property titles so property tax wires for owned sites are distinguished
        owned_sites: set[str] = set()
        for rel_path, doc in ctx.docs_by_kind_or_prefix("property_title", ("property_title/",)):
            sid = extract_site_id(Path(rel_path).stem, ctx.site_pattern) or extract_site_id(doc["text"], ctx.site_pattern)
            if sid:
                owned_sites.add(sid)

        tax_rows = ctx.con.execute(
            """
            SELECT "Entry number", MIN("Posting date") AS dt, MIN("Source") AS src,
                   MIN("Account") AS acct, SUM(COALESCE("Debit", 0.0)) AS dr, MIN("Memo") AS memo
            FROM ledger
            WHERE ((account_is("Account", 'withholding')) AND COALESCE("Debit", 0.0) > 0 AND NOT journal_is("Source", 'payroll'))
               OR (account_is("Account", 'sales_tax') AND COALESCE("Debit", 0.0) > 0 AND NOT journal_is("Source", 'sales'))
               OR (account_is("Account", 'property_tax') AND COALESCE("Debit", 0.0) > 0)
            GROUP BY "Entry number"
            ORDER BY 1
            """
        ).fetchall()

        tax_cleared: list[str] = []
        tax_mismatches: list[tuple[str, str, float, float, str]] = []
        tax_unscheduled: list[tuple[str, str, float, str]] = []
        prop_tax_owned: list[str] = []

        for en, _post_dt_raw, _src, acct, dr, memo in tax_rows:
            if _entry_is_routine_accrual_or_reclass(memo):
                continue
            sched = tax_by_entry.get(en)
            payee = extract_wire_payee(memo)
            payee_norm = norm_text(payee)
            if sched is not None:
                exp_amt = sched["amount"]
                auth_norm = norm_text(sched["authority"])
                auth_ok = not payee_norm or not auth_norm or auth_norm in payee_norm or payee_norm in auth_norm
                if not auth_ok:
                    tax_mismatches.append((en, payee or "Unknown", dr, exp_amt or 0.0, f"paid to '{payee}' instead of tax authority '{sched['authority']}'"))
                elif exp_amt is not None and abs(dr - exp_amt) > tol:
                    tax_mismatches.append((en, sched["authority"], dr, exp_amt, f"posted ${dr:,.2f} vs filed ${exp_amt:,.2f} ({sched['tax']} {sched['period']})"))
                else:
                    tax_cleared.append(en)
            else:
                # Property tax for an owned site to County Treasurer is routine if backed by property_title
                if "property tax" in (acct or "").lower():
                    sid = extract_site_id(memo, ctx.site_pattern)
                    if sid and sid in owned_sites and ("county treasurer" in payee_norm or "tax" in payee_norm):
                        prop_tax_owned.append(en)
                        continue
                tax_unscheduled.append((en, payee or "Unknown", dr, memo or ""))

        if tax_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Tax Filing Remittances Reconciled ({len(tax_cleared)} entries)",
                    cleared_reason="Exact match to tax_filings/all.csv (Tax authority, amount, and Journal entry).",
                    all_transaction_ids=tax_cleared,
                    typologies=["schedule_reconciled_tax"],
                    entity_name="Tax Authorities",
                    entity_id="schedule-tax",
                )
            )
        if prop_tax_owned:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Owned-Site Property Tax Payments Verified ({len(prop_tax_owned)} entries)",
                    cleared_reason="Property tax remittances match County Treasurer for sites confirmed owned in property_title records.",
                    all_transaction_ids=prop_tax_owned,
                    typologies=["schedule_reconciled_property_tax"],
                    entity_name="County Treasurer",
                    entity_id="schedule-property-tax",
                )
            )
        if tax_mismatches:
            eids = [x[0] for x in tax_mismatches]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(tax_mismatches, key=lambda x: abs(x[2] - x[3]) + x[2] * 0.01)
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Tax Remittance Mismatch vs Tax Filings ({len(tax_mismatches)} entries)",
                    typologies=["schedule_tax_mismatch"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in tax_mismatches if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "TAX_FILING_MISMATCH",
                            "severity": "high",
                            "summary": f"{len(tax_mismatches)} tax payment(s) differ from tax_filings/all.csv ({top[0]}: {top[4]}).",
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_confirmation",
                        "reason": "verify bank recipient and amount remitted vs filed tax return",
                    },
                    base_risk=88.0,
                    evoi_bonus=9.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id="schedule-tax-mismatch",
                    ap_clerk_trap_warning=trap,
                )
            )
        if tax_unscheduled:
            eids = [x[0] for x in tax_unscheduled]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(tax_unscheduled, key=lambda x: x[2])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Unfiled Tax Payments ({len(tax_unscheduled)} entries)",
                    typologies=["schedule_tax_unscheduled"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in tax_unscheduled if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "TAX_NO_FILING",
                            "severity": "high",
                            "summary": f"{len(tax_unscheduled)} tax remittance(s) have no matching row in tax_filings/all.csv (e.g. {top[0]} to {top[1]} for ${top[2]:,.2f}).",
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_instruction",
                        "reason": "verify tax authority beneficiary for payment absent from tax filings register",
                    },
                    base_risk=85.0,
                    evoi_bonus=8.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id="schedule-tax-unfiled",
                    ap_clerk_trap_warning=trap,
                )
            )

    # --- 1D. Insurance policies ---
    ins_docs = ctx.docs_by_kind_or_prefix("insurance_policy", ("insurance_policy/",))
    if ins_docs:
        ins_by_entry: dict[str, dict[str, Any]] = {}
        ins_by_policy: dict[str, dict[str, Any]] = {}
        insurers_norm: set[str] = set()

        for rel_path, doc in ins_docs:
            kv = parse_kv_doc_fields(doc["text"])
            pol_id = Path(rel_path).stem
            insurer = ""
            for ln in doc["text"].splitlines():
                clean = ln.strip(" |")
                if re.search(r"\b(?:Insurance|Assurance|Underwriters|Mutual)\b", clean, re.I) and "Policy" not in clean and "Synthetic" not in clean:
                    insurer = clean
                    break
            if not insurer:
                m_ins = re.search(r"([A-Z][A-Za-z0-9&'.\-\s]{2,50}?\bInsurance\s+(?:Corp|Inc|LLC|Ltd|Co))", doc["text"])
                if m_ins:
                    insurer = m_ins.group(1).strip()
            if insurer:
                insurers_norm.add(norm_text(insurer))
            cover_starts = parse_date(kv.get("cover starts"))
            cover_ends = parse_date(kv.get("cover ends"))
            annual_prem = parse_money(kv.get("annual premium"))
            ins_by_policy[pol_id] = {
                "policy_id": pol_id,
                "insurer": insurer,
                "cover_starts": cover_starts,
                "cover_ends": cover_ends,
                "annual_premium": annual_prem,
                "path": rel_path,
            }
            for inst in parse_insurance_instalments(doc["text"]):
                ins_by_entry[inst["journal_entry"]] = {
                    "policy_id": pol_id,
                    "insurer": insurer,
                    "period": inst["period"],
                    "amount": inst["amount"],
                    "cover_starts": cover_starts,
                    "cover_ends": cover_ends,
                    "path": rel_path,
                }

        ins_rows = ctx.con.execute(
            """
            SELECT "Entry number", MIN("Posting date") AS dt, MIN("Source") AS src,
                   SUM(COALESCE("Debit", 0.0)) AS dr, MIN("Memo") AS memo
            FROM ledger
            WHERE account_is("Account", 'insurance')
            GROUP BY "Entry number"
            ORDER BY 1
            """
        ).fetchall()

        ins_cleared: list[str] = []
        ins_mismatches: list[tuple[str, str, float, float, str]] = []
        ins_unlisted_by_payee: dict[str, list[tuple[str, dt.date | None, float, str]]] = defaultdict(list)

        for en, post_dt_raw, _src, dr, memo in ins_rows:
            if _entry_is_routine_accrual_or_reclass(memo) or dr <= 0.0:
                continue
            post_dt = parse_date(post_dt_raw)
            payee = extract_wire_payee(memo)
            payee_norm = norm_text(payee)
            is_wire = (memo or "").lower().startswith("wire payment")

            sched = ins_by_entry.get(en)
            if sched is not None:
                exp_amt = sched["amount"]
                ins_norm = norm_text(sched["insurer"])
                expired = bool(post_dt and sched["cover_ends"] and post_dt > sched["cover_ends"])
                payee_ok = not payee_norm or not ins_norm or ins_norm in payee_norm or payee_norm in ins_norm
                if not payee_ok:
                    ins_mismatches.append((en, payee or "Unknown", dr, exp_amt, f"payee '{payee}' != policy insurer '{sched['insurer']}'"))
                elif expired:
                    ins_mismatches.append((en, sched["insurer"], dr, exp_amt, f"posted {post_dt} after policy {sched['policy_id']} ended {sched['cover_ends']}"))
                elif abs(dr - exp_amt) > tol:
                    ins_mismatches.append((en, sched["insurer"], dr, exp_amt, f"posted ${dr:,.2f} vs instalment ${exp_amt:,.2f} on {sched['policy_id']}"))
                else:
                    ins_cleared.append(en)
            elif is_wire:
                # Check if memo explicitly cites a policy ID (expired or unscheduled instalment)
                matches = find_references(memo or "", ins_by_policy)
                if len(matches) == 1:
                    pol = ins_by_policy[next(iter(matches))]
                    if post_dt and pol["cover_ends"] and post_dt > pol["cover_ends"]:
                        ins_mismatches.append((en, pol["insurer"], dr, 0.0, f"premium paid on {post_dt} after policy {pol['policy_id']} expired {pol['cover_ends']}"))
                    else:
                        ins_mismatches.append((en, pol["insurer"], dr, 0.0, f"premium wire for {pol['policy_id']} has no matching instalment line"))
                elif payee_norm and payee_norm not in ctx.suppliers_norm and payee_norm not in insurers_norm:
                    ins_unlisted_by_payee[payee].append((en, post_dt, dr, memo or ""))

        if ins_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Insurance Policy Instalments Reconciled ({len(ins_cleared)} entries)",
                    cleared_reason="Exact match to insurance_policy schedules (insurer, policy cover dates, instalment amount, Journal entry).",
                    all_transaction_ids=ins_cleared,
                    typologies=["schedule_reconciled_insurance"],
                    entity_name="Scheduled Insurers",
                    entity_id="schedule-insurance",
                )
            )
        if ins_mismatches:
            eids = [x[0] for x in ins_mismatches]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(ins_mismatches, key=lambda x: x[2])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Insurance Payment Mismatch vs Policy Schedule ({len(ins_mismatches)} entries)",
                    typologies=["schedule_insurance_mismatch"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in ins_mismatches if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "INSURANCE_POLICY_MISMATCH",
                            "severity": "high",
                            "summary": f"{len(ins_mismatches)} insurance wire(s) mismatch policy schedule ({top[0]}: {top[4]}).",
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "payment_confirmation",
                        "reason": "verify insurer beneficiary and policy renewal coverage",
                    },
                    base_risk=85.0,
                    evoi_bonus=8.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name=top[1],
                    entity_id="schedule-insurance-mismatch",
                    ap_clerk_trap_warning=trap,
                )
            )
        if ins_unlisted_by_payee:
            all_eids = [item[0] for items in ins_unlisted_by_payee.values() for item in items]
            primary, related, trap = _actors_for_entries(ctx, all_eids)
            top_payee, top_items = max(ins_unlisted_by_payee.items(), key=lambda kv: sum(x[2] for x in kv[1]))
            top_tx = max(top_items, key=lambda x: x[2])
            extra = len(ins_unlisted_by_payee) - 1
            ent_label = f"{top_payee} (+{extra} unlisted)" if extra > 0 else top_payee
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="schedule_reconciliation",
                    title=f"Unlisted Payee Wires on Insurance Account ({ent_label})",
                    typologies=["schedule_unlisted_counterparty"],
                    all_transaction_ids=all_eids,
                    diagnostic_transaction_ids=[top_tx[0]] + [e for e in all_eids if e != top_tx[0]][:2],
                    signals=[
                        {
                            "code": "INSURANCE_UNLISTED_COUNTERPARTY",
                            "severity": "high",
                            "summary": (
                                f"{len(all_eids)} wire(s) to {len(ins_unlisted_by_payee)} unlisted payee(s) posted to INSURANCE "
                                f"with no policy record and absent from supplier-list.csv "
                                f"(largest: {top_tx[0]} to {top_payee}, ${top_tx[2]:,.2f})."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top_tx[0],
                        "document_type": "payee_setup",
                        "reason": f"identify beneficiary account and requester for unlisted insurance-account wire to {top_payee}",
                    },
                    base_risk=77.0,
                    evoi_bonus=5.0,
                    primary_person=None,
                    related_people=related,
                    entity_name=ent_label,
                    entity_id=f"unlisted-ins-{norm_text(top_payee)[:20]}",
                    ap_clerk_trap_warning=trap,
                )
            )

    return leads, clears


# ---------------------------------------------------------------------------
# 2. Opening Items Reconciliation (Mismatches, Double Settlements, Lapping)
# ---------------------------------------------------------------------------

def _reconcile_opening_items(ctx: ReconcilerContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Reconcile ``opening_items/all.csv`` settlements against ledger entries and cash receipts."""
    leads: list[dict[str, Any]] = []
    clears: list[dict[str, Any]] = []
    tol = RECONCILER_OPENING_ITEM_TOLERANCE

    oi_csvs = ctx.csv_by_kind_or_prefix("opening_items", ("opening_items/",))
    if not oi_csvs:
        return leads, clears

    items: list[dict[str, Any]] = []
    for _rel, _meta, rows in oi_csvs:
        for r in rows:
            doc_no = first_nonempty(r, ("Document", "Invoice", "Reference"))
            settled_by = first_nonempty(r, ("Settled by", "Journal entry", "Entry number"))
            items.append(
                {
                    "type": first_nonempty(r, ("Type",)).lower(),
                    "party_raw": first_nonempty(r, ("Party", "Counterparty")),
                    "party": strip_party_id(first_nonempty(r, ("Party", "Counterparty"))),
                    "document": doc_no,
                    "doc_date": parse_date(first_nonempty(r, ("Document date", "Date"))),
                    "amount": parse_money(first_nonempty(r, ("Amount",))),
                    "settled_by": "" if settled_by in ("-", "None", "N/A") else settled_by,
                }
            )
    if not items:
        return leads, clears

    # Fetch all ledger entries referenced by Settled by in one ClickHouse join
    settled_ids = sorted({it["settled_by"] for it in items if it["settled_by"]})
    ledger_by_entry: dict[str, dict[str, Any]] = {}
    if settled_ids:
        ctx.con.execute("DROP TEMPORARY TABLE IF EXISTS _tmp_oi_entries")
        ctx.con.execute("CREATE TEMPORARY TABLE _tmp_oi_entries (e String) ENGINE = Memory")
        ctx.con.executemany("INSERT INTO _tmp_oi_entries VALUES (?)", [(e,) for e in settled_ids])
        for en, post_dt, src, cash_amt, ar_cr, ap_dr, doc_no, memo in ctx.con.execute(
            """
            SELECT l."Entry number",
                   MIN(l."Posting date") AS dt,
                   MIN(l."Source") AS src,
                   SUM(CASE WHEN account_is(l."Account", 'cash') THEN COALESCE(l."Debit", 0.0) + COALESCE(l."Credit", 0.0) ELSE 0.0 END) AS cash_amt,
                   SUM(CASE WHEN account_is(l."Account", 'receivables') THEN COALESCE(l."Credit", 0.0) ELSE 0.0 END) AS ar_cr,
                   SUM(CASE WHEN account_is(l."Account", 'payables') THEN COALESCE(l."Debit", 0.0) ELSE 0.0 END) AS ap_dr,
                   MIN(l."Document number") AS doc_no,
                   MIN(l."Memo") AS memo
            FROM ledger l
            INNER JOIN _tmp_oi_entries t ON l."Entry number" = t.e
            GROUP BY l."Entry number"
            ORDER BY 1
            """
        ).fetchall():
            ledger_by_entry[str(en)] = {
                "date": parse_date(post_dt),
                "source": str(src or ""),
                "cash_amt": float(cash_amt or 0.0),
                "ar_cr": float(ar_cr or 0.0),
                "ap_dr": float(ap_dr or 0.0),
                "doc_no": str(doc_no or ""),
                "memo": str(memo or ""),
            }

    # Group open items sharing one Settled by entry (supports batch settlements cleanly)
    items_by_entry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    items_by_doc_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        if it["settled_by"]:
            items_by_entry[it["settled_by"]].append(it)
        if it["document"]:
            items_by_doc_key[(it["type"], it["document"].upper())].append(it)

    cleared_entries: list[str] = []
    lapping_hits: list[tuple[str, str, str, float, str]] = []
    party_mismatch_hits: list[tuple[str, str, str, float, str]] = []
    amount_mismatch_hits: list[tuple[str, str, float, float, str]] = []
    double_settled_hits: list[tuple[str, list[str], str, float]] = []

    # Check 2A: Compare each settled opening item against its Settled by ledger entry
    for en, group in items_by_entry.items():
        led = ledger_by_entry.get(en)
        if led is None:
            continue
        memo = led["memo"]
        memo_norm = norm_text(memo)
        total_expected = sum((it["amount"] or 0.0) for it in group)
        led_amt = led["cash_amt"] if led["cash_amt"] > 0 else max(led["ar_cr"], led["ap_dr"])

        entry_has_issue = False
        if abs(led_amt - total_expected) > tol:
            entry_has_issue = True
            rep = group[0]
            amount_mismatch_hits.append((en, rep["party"], led_amt, total_expected, rep["document"]))

        # Check party alignment (and receivables lapping when Cash Receipts payer != open receivable customer)
        m_dep = _DEPOSIT_PAYER_RE.match(memo)
        deposit_payer = m_dep.group(1).strip() if m_dep else ""
        m_ap = _AP_PYMT_RE.match(memo)
        ap_payee = m_ap.group(1).strip() if m_ap else ""

        for it in group:
            p_norm = norm_text(it["party"])
            if not p_norm:
                continue
            if p_norm not in memo_norm:
                entry_has_issue = True
                if it["type"] == "receivable":
                    actual_payer = deposit_payer or memo
                    lapping_hits.append((en, it["party"], actual_payer, it["amount"] or led_amt, it["document"]))
                else:
                    actual_party = ap_payee or extract_wire_payee(memo) or memo
                    party_mismatch_hits.append((en, it["party"], actual_party, it["amount"] or led_amt, it["document"]))

        if not entry_has_issue:
            cleared_entries.append(en)

    # Check 2B: Items settled twice (in opening_items itself OR by an additional CD/CR entry referencing the same Document)
    for (_typ, doc_u), group in items_by_doc_key.items():
        distinct_e = list(dict.fromkeys(it["settled_by"] for it in group if it["settled_by"]))
        if len(distinct_e) > 1:
            double_settled_hits.append((group[0]["document"], distinct_e, group[0]["party"], group[0]["amount"] or 0.0))

    # Also scan ledger Cash Disbursements / Cash Receipts for any second settlement of an opening item Document
    oi_doc_map = {it["document"].upper(): it for it in items if it["document"] and len(it["document"]) >= 5}
    if oi_doc_map:
        doc_to_entries: dict[str, set[str]] = defaultdict(set)
        for it in items:
            if it["document"] and it["settled_by"]:
                doc_to_entries[it["document"].upper()].add(it["settled_by"])

        for en, doc_no, memo in ctx.con.execute(
            """
            SELECT DISTINCT "Entry number", "Document number", "Memo"
            FROM ledger
            WHERE (journal_is("Source", 'supplier_payments') OR journal_is("Source", 'customer_receipts'))
            ORDER BY "Entry number", "Document number", "Memo"
            """
        ).fetchall():
            en_s = str(en)
            doc_u = str(doc_no or "").strip().upper()
            if doc_u in oi_doc_map:
                doc_to_entries[doc_u].add(en_s)
            memo_s = str(memo or "")
            if memo_s:
                for reference in find_references(memo_s.upper(), oi_doc_map):
                    doc_to_entries[reference].add(en_s)

        already_flagged_docs = {x[0].upper() for x in double_settled_hits}
        for doc_u, eset in doc_to_entries.items():
            if len(eset) > 1 and doc_u not in already_flagged_docs:
                it = oi_doc_map[doc_u]
                # Remove from cleared if it was provisionally cleared
                cleared_entries = [e for e in cleared_entries if e not in eset]
                double_settled_hits.append((it["document"], sorted(eset), it["party"], it["amount"] or 0.0))

    if cleared_entries:
        clears.append(
            build_clear_dict(
                ctx,
                reconciler="opening_items",
                title=f"Opening Receivable & Payable Settlements Reconciled ({len(cleared_entries)} entries)",
                cleared_reason="Exact match to opening_items/all.csv (party, amount, single settlement).",
                all_transaction_ids=cleared_entries,
                typologies=["opening_item_reconciled"],
                entity_name="Opening AR/AP Counterparties",
                entity_id="opening-items-clean",
            )
        )

    if lapping_hits:
        eids = [x[0] for x in lapping_hits]
        primary, related, trap = _actors_for_entries(ctx, eids)
        top = max(lapping_hits, key=lambda x: x[3])
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="opening_items",
                title=f"Potential Receivables Lapping on Opening Items ({len(lapping_hits)} entries)",
                typologies=["receivables_lapping", "opening_item_party_mismatch"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[top[0]] + [x[0] for x in lapping_hits if x[0] != top[0]][:2],
                signals=[
                    {
                        "code": "RECEIVABLES_LAPPING",
                        "severity": "critical",
                        "summary": (
                            f"{len(lapping_hits)} opening receivable(s) settled by a receipt from a different customer "
                            f"(e.g. {top[0]}: open item {top[4]} for '{top[1]}' settled by '{top[2]}', ${top[3]:,.2f})."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": top[0],
                    "document_type": "bank_statement",
                    "reason": f"verify true remitter on cash receipt {top[0]} applied to {top[1]} ({top[4]})",
                },
                base_risk=91.0,
                evoi_bonus=10.0,
                primary_person=primary,
                related_people=related,
                entity_name=top[1],
                entity_id=f"lapping-{top[4]}",
                ap_clerk_trap_warning=trap,
            )
        )

    if party_mismatch_hits:
        eids = [x[0] for x in party_mismatch_hits]
        primary, related, trap = _actors_for_entries(ctx, eids)
        top = max(party_mismatch_hits, key=lambda x: x[3])
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="opening_items",
                title=f"Opening Payable Settled to Different Party ({len(party_mismatch_hits)} entries)",
                typologies=["opening_item_party_mismatch"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[top[0]] + [x[0] for x in party_mismatch_hits if x[0] != top[0]][:2],
                signals=[
                    {
                        "code": "OPENING_PAYABLE_PARTY_MISMATCH",
                        "severity": "high",
                        "summary": (
                            f"{len(party_mismatch_hits)} opening payable(s) settled to a different payee "
                            f"(e.g. {top[0]}: open item {top[4]} for '{top[1]}' paid to '{top[2]}', ${top[3]:,.2f})."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": top[0],
                    "document_type": "payment_confirmation",
                    "reason": f"verify beneficiary of payment {top[0]} settling {top[4]}",
                },
                base_risk=88.0,
                evoi_bonus=9.0,
                primary_person=primary,
                related_people=related,
                entity_name=top[1],
                entity_id=f"oi-party-{top[4]}",
                ap_clerk_trap_warning=trap,
            )
        )

    if amount_mismatch_hits:
        eids = [x[0] for x in amount_mismatch_hits]
        primary, related, trap = _actors_for_entries(ctx, eids)
        top = max(amount_mismatch_hits, key=lambda x: abs(x[2] - x[3]))
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="opening_items",
                title=f"Opening Item Settlement Amount Mismatch ({len(amount_mismatch_hits)} entries)",
                typologies=["opening_item_amount_mismatch"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[top[0]] + [x[0] for x in amount_mismatch_hits if x[0] != top[0]][:2],
                signals=[
                    {
                        "code": "OPENING_ITEM_AMOUNT_MISMATCH",
                        "severity": "high",
                        "summary": (
                            f"{len(amount_mismatch_hits)} opening item(s) settled for a different amount "
                            f"(e.g. {top[0]} for {top[1]} / {top[4]}: ledger ${top[2]:,.2f} vs open item ${top[3]:,.2f})."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": top[0],
                    "document_type": "bank_statement",
                    "reason": f"reconcile ${top[2]:,.2f} settlement vs ${top[3]:,.2f} opening balance on {top[4]}",
                },
                base_risk=84.0,
                evoi_bonus=8.0,
                primary_person=primary,
                related_people=related,
                entity_name=top[1],
                entity_id=f"oi-amt-{top[4]}",
                ap_clerk_trap_warning=trap,
            )
        )

    if double_settled_hits:
        all_eids = [e for x in double_settled_hits for e in x[1]]
        primary, related, trap = _actors_for_entries(ctx, all_eids)
        top = max(double_settled_hits, key=lambda x: x[3])
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="opening_items",
                title=f"Opening Items Settled Twice ({len(double_settled_hits)} documents)",
                typologies=["opening_item_double_settlement"],
                all_transaction_ids=all_eids,
                diagnostic_transaction_ids=top[1][:2],
                signals=[
                    {
                        "code": "OPENING_ITEM_SETTLED_TWICE",
                        "severity": "critical",
                        "summary": (
                            f"{len(double_settled_hits)} opening document(s) settled more than once "
                            f"(e.g. {top[0]} for {top[2]}, ${top[3]:,.2f}, entries {', '.join(top[1])})."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": top[1][-1],
                    "document_type": "payment_confirmation",
                    "reason": f"check duplicate settlement of opening document {top[0]}",
                },
                base_risk=90.0,
                evoi_bonus=10.0,
                primary_person=primary,
                related_people=related,
                entity_name=top[2],
                entity_id=f"oi-dup-{top[0]}",
                ap_clerk_trap_warning=trap,
            )
        )

    return leads, clears


# ---------------------------------------------------------------------------
# 3. Headcount and Payroll Reconciliation
# ---------------------------------------------------------------------------

def _reconcile_headcount_payroll(ctx: ReconcilerContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compare organisation manual headcounts & staff directory against monthly paid employees."""
    leads: list[dict[str, Any]] = []
    clears: list[dict[str, Any]] = []

    manual_docs = ctx.docs_by_kind_or_prefix("organisation_manual", ("organisation-manual", "organization-manual"))
    if not manual_docs and not ctx.staff:
        return leads, clears

    manual = parse_org_manual_text(manual_docs[0][1]["text"], ctx.site_pattern) if manual_docs else {
        "as_of_date": None,
        "total_headcount": None,
        "departments": {},
        "sites": {},
    }

    pay_rows = ctx.con.execute(
        """
        SELECT formatDateTime("Posting date", '%Y-%m') AS ym,
               "Entry number",
               "Document number",
               "Memo",
               COALESCE("Debit", 0.0) AS gross
        FROM ledger
        WHERE journal_is("Source", 'payroll')
          AND (account_is("Account", 'payroll_expense'))
          AND COALESCE("Debit", 0.0) > 0
        ORDER BY ym, "Entry number", "Document number", "Memo", gross
        """
    ).fetchall()
    if not pay_rows:
        return leads, clears

    # Parse monthly employee payroll map
    paid_by_ym: dict[str, dict[str, tuple[str, float]]] = defaultdict(dict)
    dept_paid_by_ym: dict[str, dict[str, dict[str, tuple[str, float]]]] = defaultdict(lambda: defaultdict(dict))
    unlisted_emps: dict[str, list[tuple[str, str, float, str]]] = defaultdict(list)
    emp_months: dict[str, list[str]] = defaultdict(list)

    for ym, en, doc_no, memo, gross in pay_rows:
        m = _EMP_NO_RE.search(memo or "")
        empno = m.group(1).strip() if m else trailing_employee_id(doc_no or "", ctx.staff_by_empno)
        if not empno:
            continue
        ym_s = str(ym)
        en_s = str(en)
        gross_f = float(gross or 0.0)
        paid_by_ym[ym_s][empno] = (en_s, gross_f)
        emp_months[empno].append(ym_s)

        st = ctx.staff_by_empno.get(empno)
        if st is None:
            unlisted_emps[empno].append((ym_s, en_s, gross_f, str(memo or "")))
        else:
            dept = first_nonempty(st, ("Department",)) or "Unknown"
            dept_paid_by_ym[ym_s][dept][empno] = (en_s, gross_f)

    # Check 3A: Paid employee numbers completely missing from staff-directory.csv (ghost employees)
    for empno, rows in sorted(unlisted_emps.items()):
        eids = [r[1] for r in rows]
        total_gross = sum(r[2] for r in rows)
        primary, related, trap = _actors_for_entries(ctx, eids)
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="headcount_payroll",
                title=f"Ghost Employee Paid Not in Staff Directory (emp {empno})",
                typologies=["ghost_employee_unlisted"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[eids[-1], eids[0]][:2],
                signals=[
                    {
                        "code": "PAYROLL_EMPLOYEE_NOT_IN_DIRECTORY",
                        "severity": "critical",
                        "summary": (
                            f"Employee number {empno} received {len(rows)} payroll payment(s) totaling "
                            f"${total_gross:,.2f} across {rows[0][0]}..{rows[-1][0]} but does not exist in staff-directory.csv."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": eids[-1],
                    "document_type": "personnel_file",
                    "reason": f"confirm employment record and bank account for unlisted employee {empno}",
                },
                base_risk=94.0,
                evoi_bonus=12.0,
                primary_person=primary,
                related_people=related,
                entity_name=f"Unlisted Employee {empno}",
                entity_id=f"emp-{empno}",
                ap_clerk_trap_warning=trap,
            )
        )

    # Check 3B: Department & total headcount vs organisation manual
    # Use the manual's "As at" month (and any subsequent month) for exact headcount comparison,
    # because prior months reflect normal turnover of employees still listed in staff-directory.csv.
    # For earlier months, flag only if a department exceeds the entire staff-directory count for that department.
    as_of_date: dt.date | None = manual.get("as_of_date")
    as_of_ym = as_of_date.strftime("%Y-%m") if as_of_date else None
    manual_depts: dict[str, int] = manual.get("departments", {})
    manual_total: int | None = manual.get("total_headcount")

    staff_dept_totals: dict[str, int] = defaultdict(int)
    for st in ctx.staff:
        dept = first_nonempty(st, ("Department",)) or "Unknown"
        staff_dept_totals[dept] += 1

    all_yms = sorted(paid_by_ym.keys())
    flagged_emp_entries: set[str] = set()
    cleared_payroll_entries: list[str] = []

    if manual_depts or manual_total is not None:
        # Match department names case-insensitively
        manual_dept_norm = {norm_text(k): (k, v) for k, v in manual_depts.items()}

        for ym_idx, ym in enumerate(all_yms):
            is_snapshot_or_after = as_of_ym is None or ym >= as_of_ym
            next_ym = all_yms[ym_idx + 1] if ym_idx + 1 < len(all_yms) else None
            ym_has_excess = False

            for dept, emps_dict in sorted(dept_paid_by_ym[ym].items()):
                paid_cnt = len(emps_dict)
                manual_entry = manual_dept_norm.get(norm_text(dept))
                cap = manual_entry[1] if (is_snapshot_or_after and manual_entry) else staff_dept_totals.get(dept, paid_cnt)
                if paid_cnt > cap + RECONCILER_HEADCOUNT_EXCESS_TOLERANCE:
                    ym_has_excess = True
                    excess = paid_cnt - cap
                    # Narrow candidate employees driving the excess:
                    # 1) paid in ym but NOT paid in next_ym, or 2) had a gap in payment history (restarted after leaving)
                    next_set = set(dept_paid_by_ym[next_ym][dept].keys()) if next_ym else set()
                    suspect_emps: list[tuple[int, str, str, float, str]] = []
                    for eno, (en_s, gr) in emps_dict.items():
                        ms = sorted(set(emp_months[eno]))
                        has_gap = any(
                            (int(ms[i + 1][:4]) * 12 + int(ms[i + 1][5:])) - (int(ms[i][:4]) * 12 + int(ms[i][5:])) > 1
                            for i in range(len(ms) - 1)
                        )
                        absent_next = bool(next_ym) and eno not in next_set
                        score = (2 if has_gap else 0) + (2 if absent_next else 0)
                        if score > 0:
                            reason_bits = []
                            if has_gap:
                                reason_bits.append("payment gap then restarted")
                            if absent_next:
                                reason_bits.append(f"dropped off payroll in {next_ym}")
                            suspect_emps.append((score, eno, en_s, gr, "; ".join(reason_bits)))

                    suspect_emps.sort(key=lambda x: (-x[0], -x[3], x[1]))
                    if suspect_emps:
                        target_eids = [x[2] for x in suspect_emps]
                        candidates = [ctx.person_dict(x[1], role="excess_paid_employee") for x in suspect_emps]
                        candidates = [c for c in candidates if c]
                        top_eno, top_en, top_gr, top_why = suspect_emps[0][1], suspect_emps[0][2], suspect_emps[0][3], suspect_emps[0][4]
                        top_st = ctx.staff_by_empno.get(top_eno, {})
                        detail = (
                            f"Candidate driver: emp {top_eno} ({top_st.get('Name', 'Unknown')}, {top_en}, ${top_gr:,.2f}: {top_why})."
                        )
                        # Also include HR/payroll manager as related candidate if present
                        mgr_pid = top_st.get("Manager")
                        if mgr_pid:
                            mp = ctx.person_dict(mgr_pid, role="department_manager")
                            if mp:
                                candidates.append(mp)
                        primary_p = None
                    else:
                        target_eids = [en_s for en_s, _ in list(emps_dict.values())[:10]]
                        candidates = []
                        top_en = target_eids[0]
                        detail = "No single leaver/rehire isolated; inspect monthly department payroll register."
                        primary_p = None

                    flagged_emp_entries.update(target_eids)
                    leads.append(
                        build_lead_dict(
                            ctx,
                            reconciler="headcount_payroll",
                            title=f"Payroll Headcount Exceeds Organisation Manual ({dept} {ym}: {paid_cnt} vs {cap})",
                            typologies=["payroll_headcount_excess"],
                            all_transaction_ids=target_eids,
                            diagnostic_transaction_ids=target_eids[:2],
                            signals=[
                                {
                                    "code": "DEPT_HEADCOUNT_EXCEEDS_MANUAL",
                                    "severity": "high",
                                    "summary": (
                                        f"In {ym}, {dept} paid {paid_cnt} distinct employees vs {cap} listed in "
                                        f"organisation-manual.pdf (+{excess}). {detail}"
                                    ),
                                }
                            ],
                            recommended_pbc={
                                "entry_number": top_en,
                                "document_type": "personnel_file",
                                "reason": f"verify leave date, bank details, and active status for excess {dept} payroll entry {top_en}",
                            },
                            base_risk=87.0,
                            evoi_bonus=10.0,
                            primary_person=primary_p,
                            related_people=candidates,
                            entity_name=f"{dept} Payroll ({ym})",
                            entity_id=f"payroll-hc-{norm_text(dept)}-{ym}",
                        )
                    )

            # Check total headcount at/after snapshot month if no department excess already caught it
            total_paid = len(paid_by_ym[ym])
            if is_snapshot_or_after and manual_total is not None and total_paid > manual_total + RECONCILER_HEADCOUNT_EXCESS_TOLERANCE:
                if not ym_has_excess:
                    sample_eids = [en_s for en_s, _ in list(paid_by_ym[ym].values())[:5]]
                    leads.append(
                        build_lead_dict(
                            ctx,
                            reconciler="headcount_payroll",
                            title=f"Total Monthly Payroll Exceeds Organisation Manual ({ym}: {total_paid} vs {manual_total})",
                            typologies=["payroll_headcount_excess"],
                            all_transaction_ids=sample_eids,
                            diagnostic_transaction_ids=sample_eids[:2],
                            signals=[
                                {
                                    "code": "TOTAL_HEADCOUNT_EXCEEDS_MANUAL",
                                    "severity": "high",
                                    "summary": f"In {ym}, {total_paid} distinct employees were paid vs {manual_total} total headcount in organisation-manual.pdf.",
                                }
                            ],
                            recommended_pbc={
                                "entry_number": sample_eids[0],
                                "document_type": "payroll_register",
                                "reason": f"reconcile total paid headcount ({total_paid}) against org manual ({manual_total}) in {ym}",
                            },
                            base_risk=84.0,
                            evoi_bonus=8.0,
                            entity_name=f"Company Payroll ({ym})",
                            entity_id=f"payroll-total-{ym}",
                        )
                    )
                    ym_has_excess = True

            # Auto-clear months at/after snapshot where every department & total reconcile cleanly
            if is_snapshot_or_after and not ym_has_excess:
                for eno, (en_s, _) in paid_by_ym[ym].items():
                    if eno not in unlisted_emps and en_s not in flagged_emp_entries:
                        cleared_payroll_entries.append(en_s)

    if cleared_payroll_entries:
        clears.append(
            build_clear_dict(
                ctx,
                reconciler="headcount_payroll",
                title=f"Reconciled Monthly Payroll Entries ({len(cleared_payroll_entries)} entries)",
                cleared_reason="All paid employee numbers match staff-directory.csv and monthly department/total counts match organisation-manual.pdf.",
                all_transaction_ids=cleared_payroll_entries,
                typologies=["payroll_headcount_reconciled"],
                entity_name="Reconciled Payroll",
                entity_id="payroll-reconciled",
            )
        )

    return leads, clears


# ---------------------------------------------------------------------------
# 4. Item Master & Inventory Reconciliation
# ---------------------------------------------------------------------------

def _reconcile_item_master(ctx: ReconcilerContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Flag inventory count gains (phantom stock), unstocked-site movements, and oversized adjustments."""
    leads: list[dict[str, Any]] = []
    clears: list[dict[str, Any]] = []

    im_csvs = ctx.csv_by_kind_or_prefix("item_master", ("item_master/",))
    if not im_csvs:
        return leads, clears

    items_by_code: dict[str, dict[str, Any]] = {}
    stocked_sites: set[str] = set()
    site_batch_values: dict[str, list[float]] = defaultdict(list)
    all_batch_values: list[float] = []

    for _rel, _meta, rows in im_csvs:
        for r in rows:
            code = first_nonempty(r, ("Item", "SKU", "Item code")).upper()
            std_cost = parse_money(first_nonempty(r, ("Standard cost", "Unit cost", "Cost")))
            site = first_nonempty(r, ("Stocked at", "Site", "Warehouse")).upper()
            reorder_qty = parse_money(first_nonempty(r, ("Reorder quantity", "Typical quantity", "Qty"))) or 1.0
            if site:
                stocked_sites.add(site)
            if code:
                items_by_code[code] = {
                    "code": code,
                    "description": first_nonempty(r, ("Description", "Name")),
                    "std_cost": std_cost or 0.0,
                    "stocked_at": site,
                    "reorder_qty": reorder_qty,
                    "typical_val": (std_cost or 0.0) * reorder_qty,
                }
            if std_cost is not None and std_cost > 0:
                bval = std_cost * reorder_qty
                all_batch_values.append(bval)
                if site:
                    site_batch_values[site].append(bval)

    if not items_by_code:
        return leads, clears

    overall_median_batch = statistics.median(all_batch_values) if all_batch_values else 5000.0
    site_median_batch = {
        s: statistics.median(vals) for s, vals in site_batch_values.items() if vals
    }

    # Pull all stock count adjustments + any non-routine Inventory entries (excluding COGS shipment relief & AP purchases)
    inv_rows = ctx.con.execute(
        """
        SELECT "Entry number",
               MIN("Posting date") AS dt,
               MIN("Source") AS src,
               MIN("Document number") AS doc_no,
               MIN("Memo") AS memo,
               SUM(CASE WHEN account_is("Account", 'inventory_adjustment')
                        THEN COALESCE("Debit", 0.0) ELSE 0.0 END) AS adj_dr,
               SUM(CASE WHEN account_is("Account", 'inventory_adjustment')
                        THEN COALESCE("Credit", 0.0) ELSE 0.0 END) AS adj_cr,
               SUM(CASE WHEN account_is("Account", 'inventory')
                        THEN COALESCE("Debit", 0.0) ELSE 0.0 END) AS inv_dr,
               SUM(CASE WHEN account_is("Account", 'inventory')
                        THEN COALESCE("Credit", 0.0) ELSE 0.0 END) AS inv_cr
        FROM ledger
        WHERE account_is("Account", 'inventory_adjustment')
           OR account_is("Account", 'inventory_adjustment')
           OR (journal_is("Source", 'inventory') AND "Memo" NOT ILIKE 'Cost of goods sold relief%')
        GROUP BY "Entry number"
        ORDER BY 1
        """
    ).fetchall()

    if not inv_rows:
        return leads, clears

    item_code_re = re.compile(r"\b([A-Z]{1,4}-\d{2,6})\b")

    gains_by_site: dict[str, list[tuple[str, dt.date | None, float, str]]] = defaultdict(list)
    unstocked_hits: list[tuple[str, str, str, float, str]] = []
    large_adj_by_site: dict[str, list[tuple[str, dt.date | None, float, float, str]]] = defaultdict(list)
    cleared_adj: list[str] = []

    for en, post_dt_raw, _src, doc_no, memo, adj_dr, adj_cr, inv_dr, inv_cr in inv_rows:
        if _entry_is_opening_carryforward(memo):
            continue
        post_dt = parse_date(post_dt_raw)
        combined = f"{doc_no or ''} {memo or ''}"
        site = extract_site_id(combined, ctx.site_pattern)
        amt = max(float(adj_dr or 0.0), float(adj_cr or 0.0), float(inv_dr or 0.0), float(inv_cr or 0.0))
        is_adj_account = (adj_dr or 0.0) > 0 or (adj_cr or 0.0) > 0

        flagged_this_entry = False

        # 4A. Count GAIN (phantom stock: Credit to INVENTORY ADJ / Debit to INVENTORY 001)
        if float(adj_cr or 0.0) >= RECONCILER_INVENTORY_GAIN_MIN_AMOUNT:
            flagged_this_entry = True
            gains_by_site[site or "UNKNOWN-SITE"].append((str(en), post_dt, float(adj_cr), str(doc_no or memo or "")))

        # 4B. Movement/adjustment at a site where the item (or any item) is not stocked
        referenced_codes = [c for c in item_code_re.findall(combined.upper()) if c in items_by_code]
        if referenced_codes and site:
            for code in referenced_codes:
                expected_site = items_by_code[code]["stocked_at"]
                if expected_site and site != expected_site:
                    flagged_this_entry = True
                    unstocked_hits.append(
                        (str(en), code, f"moved/adjusted at {site} but item_master stocks {code} at {expected_site}", amt, str(memo or ""))
                    )
        elif site and site not in stocked_sites:
            flagged_this_entry = True
            unstocked_hits.append(
                (str(en), site, f"inventory movement/adjustment at {site}, which has zero items in item_master/list.csv", amt, str(memo or ""))
            )

        # 4C. Large adjustment relative to Standard cost * typical quantity (Reorder quantity)
        if is_adj_account and amt >= RECONCILER_ITEM_ADJ_MIN_AMOUNT:
            if referenced_codes:
                ref_typical = sum(items_by_code[c]["typical_val"] for c in referenced_codes)
            else:
                ref_typical = site_median_batch.get(site or "", overall_median_batch)
            if ref_typical > 0 and amt >= ref_typical * RECONCILER_ITEM_ADJ_COST_RATIO:
                flagged_this_entry = True
                large_adj_by_site[site or "UNKNOWN-SITE"].append((str(en), post_dt, amt, ref_typical, str(doc_no or memo or "")))

        if is_adj_account and not flagged_this_entry:
            cleared_adj.append(str(en))

    if cleared_adj:
        clears.append(
            build_clear_dict(
                ctx,
                reconciler="item_master",
                title=f"Routine Stock Count Variances Within Item Master Bounds ({len(cleared_adj)} entries)",
                cleared_reason="Normal small negative stock-count variances at valid stocked sites below standard-cost multiple threshold.",
                all_transaction_ids=cleared_adj,
                typologies=["inventory_variance_routine"],
                entity_name="Stocked Sites",
                entity_id="item-master-clean",
            )
        )

    for site, items_list in sorted(gains_by_site.items()):
        eids = [x[0] for x in items_list]
        primary, related, trap = _actors_for_entries(ctx, eids)
        top = max(items_list, key=lambda x: x[2])
        total_gain = sum(x[2] for x in items_list)
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="item_master",
                title=f"Inventory Count Gains / Phantom Stock at {site} ({len(items_list)} entries)",
                typologies=["inventory_phantom_stock_gain"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[top[0]] + [x[0] for x in items_list if x[0] != top[0]][:2],
                signals=[
                    {
                        "code": "INVENTORY_COUNT_GAIN",
                        "severity": "high",
                        "summary": (
                            f"{len(items_list)} upward stock-count gain(s) totaling ${total_gain:,.2f} credited "
                            f"INVENTORY ADJ (debited INVENTORY) at {site} (largest: {top[0]} {top[3]}, +${top[2]:,.2f})."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": top[0],
                    "document_type": "stock_count_sheet",
                    "reason": f"verify physical count sheet and who signed off upward stock gain {top[3]} at {site}",
                },
                base_risk=82.0,
                evoi_bonus=8.0,
                primary_person=None,
                related_people=related,
                entity_name=f"{site} Inventory",
                entity_id=f"inv-gain-{site}",
                ap_clerk_trap_warning=trap,
            )
        )

    if unstocked_hits:
        eids = [x[0] for x in unstocked_hits]
        primary, related, trap = _actors_for_entries(ctx, eids)
        top = max(unstocked_hits, key=lambda x: x[3])
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="item_master",
                title=f"Inventory Movement at Unstocked Site ({len(unstocked_hits)} entries)",
                typologies=["inventory_unstocked_site"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[top[0]] + [x[0] for x in unstocked_hits if x[0] != top[0]][:2],
                signals=[
                    {
                        "code": "INVENTORY_UNSTOCKED_SITE",
                        "severity": "high",
                        "summary": f"{len(unstocked_hits)} entry(ies) reference an item/site not stocked in item_master/list.csv ({top[0]}: {top[2]}, ${top[3]:,.2f}).",
                    }
                ],
                recommended_pbc={
                    "entry_number": top[0],
                    "document_type": "stock_count_sheet",
                    "reason": f"confirm physical location and item code on unstocked-site entry {top[0]}",
                },
                base_risk=86.0,
                evoi_bonus=9.0,
                primary_person=primary,
                related_people=related,
                entity_name=top[1],
                entity_id=f"inv-unstocked-{top[1]}",
                ap_clerk_trap_warning=trap,
            )
        )

    for site, items_list in sorted(large_adj_by_site.items()):
        eids = [x[0] for x in items_list]
        primary, related, trap = _actors_for_entries(ctx, eids)
        top = max(items_list, key=lambda x: x[2])
        ratio = top[2] / top[3] if top[3] > 0 else 0.0
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="item_master",
                title=f"Oversized Inventory Adjustment at {site} ({ratio:.1f}x Item Master Benchmark)",
                typologies=["inventory_large_adjustment"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=[top[0]] + [x[0] for x in items_list if x[0] != top[0]][:2],
                signals=[
                    {
                        "code": "INVENTORY_LARGE_VS_ITEM_MASTER",
                        "severity": "high",
                        "summary": (
                            f"{len(items_list)} stock-count adjustment(s) at {site} exceed {RECONCILER_ITEM_ADJ_COST_RATIO:.2f}x "
                            f"typical batch value (Standard cost * Reorder qty = ${top[3]:,.2f}; "
                            f"largest: {top[0]} {top[4]} = ${top[2]:,.2f}, {ratio:.2f}x)."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": top[0],
                    "document_type": "stock_count_sheet",
                    "reason": f"inspect item-level count variance and sign-off on {top[4]} (${top[2]:,.2f})",
                },
                base_risk=83.0,
                evoi_bonus=8.0,
                primary_person=None,
                related_people=related,
                entity_name=f"{site} Inventory",
                entity_id=f"inv-large-{site}",
                ap_clerk_trap_warning=trap,
            )
        )

    return leads, clears


# ---------------------------------------------------------------------------
# 5. Authority Matrix, Delegations, and Disclosures Reconciliation
# ---------------------------------------------------------------------------

def _delegation_scope_matches(scope: str, source: str, memo: str, post_dt: dt.date) -> bool:
    """Return True if a delegation scope covers the posting's source, memo, and date."""
    s = norm_text(scope)
    src = norm_text(source)
    if not s or s in ("all", "any", "full", "general"):
        return True
    if "standing journal" in s:
        return src in ("general", "property", "treasury", "inventory", "accounts payable")
    if "period-end close" in s or "period end" in s:
        # Period-end close delegations cover General/Inventory close journals (accruals, reclasses,
        # stock counts, depreciation), NOT ad-hoc non-close manual wire disbursements to external payees.
        if src not in ("general", "inventory"):
            return False
        return not norm_text(memo).startswith("wire payment")
    if "expense" in s:
        return src == "expense claims"
    if "sales" in s or "credit note" in s:
        return src == "sales"
    if "payable" in s or "procurement" in s:
        return src in ("accounts payable", "cash disbursements")
    return True


def _reconcile_authority_disclosures(ctx: ReconcilerContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Check approval limits, delegation date/scope validity, out-of-scope approvals, and late disclosures."""
    leads: list[dict[str, Any]] = []
    clears: list[dict[str, Any]] = []
    tol = RECONCILER_AUTHORITY_LIMIT_TOLERANCE

    auth_csvs = ctx.csv_by_kind_or_prefix("authority_matrix", ("company/authority-matrix.csv", "authority_matrix/"))
    deleg_csvs = ctx.csv_by_kind_or_prefix("delegations", ("delegations/",))
    disc_csvs = ctx.csv_by_kind_or_prefix("disclosures", ("disclosures/",))

    board_entries = _extract_board_and_capital_entries(ctx)

    # --- 5A & 5B. Authority limits, delegation windows, and scope ---
    if auth_csvs and ctx.staff:
        limit_by_title: dict[str, float | None] = {}
        scope_by_title: dict[str, str] = {}
        for _rel, _meta, rows in auth_csvs:
            for r in rows:
                title_l = norm_text(first_nonempty(r, ("Title", "Role")))
                if not title_l:
                    continue
                lim_raw = first_nonempty(r, ("Approval limit", "Limit"))
                is_unlim = lim_raw.lower() == "unlimited"
                limit_by_title[title_l] = None if is_unlim else (parse_money(lim_raw) or 0.0)
                scope_by_title[title_l] = norm_text(first_nonempty(r, ("Scope",)))

        deleg_by_to: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for _rel, _meta, rows in deleg_csvs:
            for r in rows:
                _fn, from_pid = parse_person_ref(first_nonempty(r, ("From",)))
                _tn, to_pid = parse_person_ref(first_nonempty(r, ("To",)))
                if not to_pid:
                    continue
                deleg_by_to[to_pid].append(
                    {
                        "from_pid": from_pid,
                        "valid_from": parse_date(first_nonempty(r, ("Valid from", "Start date"))),
                        "valid_to": parse_date(first_nonempty(r, ("Valid to", "End date"))),
                        "scope": first_nonempty(r, ("Scope",)),
                    }
                )

        # Map AP invoice -> AP approver (so Treasury payment run releases of CFO-approved AP invoices are not false positives)
        ap_approver_by_doc: dict[str, str] = {}
        for doc_no, appr_id in ctx.con.execute(
            """
            SELECT "Document number", MAX("Approver ID")
            FROM ledger
            WHERE journal_is("Source", 'supplier_invoices') AND "Document number" IS NOT NULL AND "Approver ID" IS NOT NULL
            GROUP BY 1
            ORDER BY 1
            """
        ).fetchall():
            ap_approver_by_doc[str(doc_no).strip().upper()] = str(appr_id).strip()

        # Opening item entries (prior-year approved invoices paid in current period)
        oi_entries: set[str] = set()
        for _rel, _meta, rows in ctx.csv_by_kind_or_prefix("opening_items", ("opening_items/",)):
            for r in rows:
                sb = first_nonempty(r, ("Settled by",))
                if sb and sb != "-":
                    oi_entries.add(sb)

        appr_rows = ctx.con.execute(
            """
            SELECT "Entry number",
                   MIN("Posting date") AS dt,
                   MIN("Source") AS src,
                   MAX("Approver ID") AS appr,
                   MAX("Preparer ID") AS prep,
                   MIN("Memo") AS memo
            FROM ledger
            WHERE "Approver ID" IS NOT NULL AND "Approver ID" != ''
            GROUP BY "Entry number"
            ORDER BY 1
            """
        ).fetchall()

        delegated_cleared: list[str] = []
        limit_breach_by_appr: dict[str, list[tuple[str, dt.date | None, float, float, str, str]]] = defaultdict(list)
        scope_breach_by_appr: dict[str, list[tuple[str, dt.date | None, float, str, str]]] = defaultdict(list)

        for en, post_dt_raw, src_raw, appr_raw, _prep_raw, memo_raw in appr_rows:
            en_s = str(en)
            if en_s in board_entries or _entry_is_opening_carryforward(memo_raw):
                continue
            appr = str(appr_raw).strip()
            st = ctx.staff_by_pid.get(appr)
            if not st:
                continue
            post_dt = parse_date(post_dt_raw)
            src = str(src_raw or "")
            memo = str(memo_raw or "")
            amt = ctx.entry_amounts.get(en_s, 0.0)

            title_l = norm_text(first_nonempty(st, ("Title",)))
            dept_l = norm_text(first_nonempty(st, ("Department",)))
            lim = limit_by_title.get(title_l, 0.0)
            scope = scope_by_title.get(title_l, "own function")

            # Check 5A: Scope == 'none' approving any entry
            if scope == "none":
                scope_breach_by_appr[appr].append((en_s, post_dt, amt, f"role '{st.get('Title')}' has Scope=none", memo))
                continue

            # Check 5B: Over approval limit
            if lim is not None and amt > lim + tol:
                # Treasury payment-run execution of an AP invoice already approved by someone with higher/unlimited limit
                if src in ctx.roles["journal"]["supplier_payments"] and "treasury" in title_l:
                    if en_s in oi_entries:
                        delegated_cleared.append(en_s)
                        continue
                    m_ap = _AP_PYMT_RE.match(memo)
                    if m_ap:
                        inv_appr = ap_approver_by_doc.get(m_ap.group(2).strip().upper())
                        if inv_appr:
                            inv_st = ctx.staff_by_pid.get(inv_appr)
                            inv_lim = limit_by_title.get(norm_text(inv_st.get("Title", "")), 0.0) if inv_st else 0.0
                            if inv_lim is None or inv_lim >= amt - tol:
                                delegated_cleared.append(en_s)
                                continue

                # Check delegations/all.csv for active window + scope + delegator limit
                matched_window = False
                matched_scope = False
                for d in deleg_by_to.get(appr, []):
                    vf, vt = d["valid_from"], d["valid_to"]
                    if post_dt and vf and vt and vf <= post_dt <= vt:
                        fr_st = ctx.staff_by_pid.get(d["from_pid"] or "")
                        fr_lim = limit_by_title.get(norm_text(fr_st.get("Title", "")), 0.0) if fr_st else None
                        if fr_lim is None or amt <= fr_lim + tol:
                            matched_window = True
                            if _delegation_scope_matches(d["scope"], src, memo, post_dt):
                                matched_scope = True
                                break
                if matched_window and matched_scope:
                    delegated_cleared.append(en_s)
                elif matched_window and not matched_scope:
                    scope_breach_by_appr[appr].append(
                        (en_s, post_dt, amt, f"delegation scope does not cover '{src}' wire ('{memo[:60]}')", memo)
                    )
                else:
                    limit_breach_by_appr[appr].append(
                        (en_s, post_dt, amt, lim, f"no active delegation on {post_dt}", memo)
                    )
                continue

            # Check 5C: Own-function scope check on Expense Claims (claimant outside approver's department & reporting chain)
            if scope == "own function" and src in ctx.roles["journal"]["expense_claims"]:
                m_emp = _EMP_NO_RE.search(memo)
                if m_emp:
                    claimant = ctx.staff_by_empno.get(m_emp.group(1))
                    if claimant:
                        c_pid = first_nonempty(claimant, ("Person ID",))
                        c_dept = norm_text(first_nonempty(claimant, ("Department",)))
                        if (
                            c_dept
                            and dept_l
                            and c_dept != dept_l
                            and not ctx.is_manager_in_chain(c_pid, appr)
                        ):
                            scope_breach_by_appr[appr].append(
                                (
                                    en_s,
                                    post_dt,
                                    amt,
                                    f"approved Expense Claim for {claimant.get('Name')} ({claimant.get('Department')}) outside own function ({st.get('Department')})",
                                    memo,
                                )
                            )

        if delegated_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="authority_disclosures",
                    title=f"Delegation & Pre-Approved Payment Releases Reconciled ({len(delegated_cleared)} entries)",
                    cleared_reason="Approvals above base role limit are covered by active written delegations in delegations/all.csv or prior CFO AP approval.",
                    all_transaction_ids=delegated_cleared,
                    typologies=["delegation_covered_approval"],
                    entity_name="Delegated Approvals",
                    entity_id="authority-delegated-clean",
                )
            )

        for appr, items_list in sorted(limit_breach_by_appr.items(), key=lambda kv: -sum(x[2] for x in kv[1])):
            st = ctx.staff_by_pid.get(appr, {})
            eids = [x[0] for x in items_list]
            top = max(items_list, key=lambda x: x[2])
            person = ctx.person_dict(appr)
            trap = (
                f"{st.get('Name')} holds a routine accounting/clerk title ({st.get('Title')}); inspect entry_change_history and correspondence."
                if appr in ctx.ap_clerk_pids
                else None
            )
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="authority_disclosures",
                    title=f"Approval Above Limit Without Valid Delegation ({st.get('Name', appr)}, {len(items_list)} entries)",
                    typologies=["authority_limit_no_delegation"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in items_list if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "APPROVAL_ABOVE_LIMIT_NO_DELEGATION",
                            "severity": "high",
                            "summary": (
                                f"{st.get('Name', appr)} ({st.get('Title', '')}, limit ${top[3]:,.2f}) approved "
                                f"{len(items_list)} entry(ies) above limit with no active delegation in delegations/all.csv "
                                f"(largest: {top[0]} on {top[1]}, ${top[2]:,.2f}: '{top[5][:70]}')."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "entry_change_history",
                        "reason": f"check workflow override and who directed approval of {top[0]} outside delegation dates",
                    },
                    base_risk=85.0,
                    evoi_bonus=8.0,
                    primary_person=person,
                    related_people=[],
                    entity_name=st.get("Name", appr),
                    entity_id=appr,
                    ap_clerk_trap_warning=trap,
                )
            )

        for appr, items_list in sorted(scope_breach_by_appr.items(), key=lambda kv: -sum(x[2] for x in kv[1])):
            st = ctx.staff_by_pid.get(appr, {})
            eids = [x[0] for x in items_list]
            top = max(items_list, key=lambda x: x[2])
            person = ctx.person_dict(appr)
            trap = (
                f"{st.get('Name')} holds a routine accounting title ({st.get('Title')}); verify who initiated these wires."
                if appr in ctx.ap_clerk_pids
                else None
            )
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="authority_disclosures",
                    title=f"Out-of-Scope Approval ({st.get('Name', appr)}, {len(items_list)} entries)",
                    typologies=["authority_scope_breach"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in items_list if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "APPROVAL_OUTSIDE_SCOPE",
                            "severity": "high",
                            "summary": (
                                f"{st.get('Name', appr)} ({st.get('Title', '')}) approved {len(items_list)} entry(ies) "
                                f"outside authority/delegation scope (e.g. {top[0]} on {top[1]}, ${top[2]:,.2f}: {top[3]})."
                            ),
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "entry_correspondence",
                        "reason": f"verify why {st.get('Name', appr)} approved out-of-scope entry {top[0]}",
                    },
                    base_risk=80.0,
                    evoi_bonus=7.0,
                    primary_person=person,
                    related_people=[],
                    entity_name=st.get("Name", appr),
                    entity_id=appr,
                    ap_clerk_trap_warning=trap,
                )
            )

    # --- 5D. Disclosures filed AFTER related postings ---
    if disc_csvs:
        pre_disclosed_cleared: list[str] = []
        for _rel, _meta, rows in disc_csvs:
            for r in rows:
                filed_on = parse_date(first_nonempty(r, ("Filed on", "Date")))
                emp_name, emp_pid = parse_person_ref(first_nonempty(r, ("Employee",)))
                supplier = first_nonempty(r, ("Supplier", "Entity"))
                supplier_id = first_nonempty(r, ("Supplier ID",))
                nature = first_nonempty(r, ("Nature",))
                if not filed_on or not supplier or supplier == "-":
                    continue

                tx_rows = ctx.con.execute(
                    """
                    SELECT "Entry number", MIN("Posting date") AS dt, MIN("Source") AS src
                    FROM ledger
                    WHERE "Memo" ILIKE ?
                    GROUP BY "Entry number"
                    ORDER BY dt ASC, "Entry number"
                    """,
                    [f"%{supplier}%"],
                ).fetchall()
                if not tx_rows:
                    continue

                pre_entries: list[tuple[str, dt.date]] = []
                post_entries: list[str] = []
                for en, post_dt_raw, _src in tx_rows:
                    pd = parse_date(post_dt_raw)
                    if pd and pd < filed_on:
                        pre_entries.append((str(en), pd))
                    else:
                        post_entries.append(str(en))

                pre_disclosed_cleared.extend(post_entries)

                if pre_entries:
                    eids = [x[0] for x in pre_entries]
                    first_en, first_dt = pre_entries[0]
                    days_late = (filed_on - first_dt).days
                    emp_person = ctx.person_dict(emp_pid, fallback_name=emp_name)
                    _, entry_actors, _ = _actors_for_entries(ctx, eids[:50])
                    leads.append(
                        build_lead_dict(
                            ctx,
                            reconciler="authority_disclosures",
                            title=f"Conflict Disclosed After Related Postings ({emp_name or emp_pid} / {supplier})",
                            typologies=["late_conflict_disclosure"],
                            all_transaction_ids=eids,
                            diagnostic_transaction_ids=[first_en, eids[-1]][:2] if len(eids) > 1 else [first_en],
                            signals=[
                                {
                                    "code": "LATE_CONFLICT_DISCLOSURE",
                                    "severity": "high",
                                    "summary": (
                                        f"{emp_name or emp_pid} disclosed '{nature}' in {supplier} on {filed_on}, "
                                        f"which is {days_late} day(s) AFTER the first ledger posting ({first_en} on {first_dt}; "
                                        f"{len(eids)} pre-disclosure entries)."
                                    ),
                                }
                            ],
                            recommended_pbc={
                                "entry_number": first_en,
                                "document_type": "vendor_master",
                                "reason": f"check who onboarded {supplier} and whether {emp_name} had an active procurement role before {filed_on}",
                            },
                            base_risk=78.0,
                            evoi_bonus=7.0,
                            primary_person=emp_person,
                            related_people=entry_actors,
                            entity_name=supplier,
                            entity_id=supplier_id if supplier_id and supplier_id != "-" else norm_text(supplier),
                        )
                    )

        if pre_disclosed_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="authority_disclosures",
                    title=f"Pre-Disclosed Related-Supplier Postings ({len(set(pre_disclosed_cleared))} entries)",
                    cleared_reason="Related-party interest was filed in disclosures/all.csv on or before the ledger posting date.",
                    all_transaction_ids=list(dict.fromkeys(pre_disclosed_cleared)),
                    typologies=["pre_disclosed_interest"],
                    entity_name="Disclosed Suppliers",
                    entity_id="disclosures-clean",
                )
            )

    return leads, clears


# ---------------------------------------------------------------------------
# 6. Share Register & Property Titles Reconciliation
# ---------------------------------------------------------------------------

def _reconcile_share_register_property(ctx: ReconcilerContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Check share register / counterparty owners against staff, and land/building postings vs property titles."""
    leads: list[dict[str, Any]] = []
    clears: list[dict[str, Any]] = []
    tol = RECONCILER_PROPERTY_AMOUNT_TOLERANCE

    # --- 6A. Share register & counterparty owners/directors matching staff ---
    sr_csvs = ctx.csv_by_kind_or_prefix("share_register", ("share_register/",))
    owner_docs = (
        ctx.docs_by_kind_or_prefix("registry_extract", ("registry_extract/", "shareholders/", "beneficial_owners/"))
    )

    staff_name_map = ctx.staff_by_name  # norm_text(name) -> staff row
    share_holders: list[str] = []
    share_staff_hits: list[tuple[str, dict[str, str], str]] = []

    if sr_csvs:
        expected_share_cap = 0.0
        expected_paid_in = 0.0
        for rel_path, _meta, rows in sr_csvs:
            for r in rows:
                holder = first_nonempty(r, ("Holder", "Shareholder", "Owner", "Name"))
                shares = parse_money(first_nonempty(r, ("Shares",))) or 0.0
                par = parse_money(first_nonempty(r, ("Par value",))) or 0.0
                paid_in = parse_money(first_nonempty(r, ("Paid in",))) or 0.0
                expected_share_cap += shares * par
                expected_paid_in += paid_in
                if holder:
                    share_holders.append(holder)
                    st = staff_name_map.get(norm_text(holder))
                    if st:
                        share_staff_hits.append((holder, st, f"listed as shareholder in {rel_path}"))

        # Check SHARE CAPITAL / SHARE PREMIUM balances against share register if present in ledger
        cap_rows = ctx.con.execute(
            """
            SELECT "Entry number", "Account", COALESCE("Debit", 0.0), COALESCE("Credit", 0.0), "Memo"
            FROM ledger
            WHERE account_is("Account", 'share_capital') OR account_is("Account", 'share_premium')
               OR account_is("Account", 'dividends_payable')
            ORDER BY "Entry number", "Account"
            """
        ).fetchall()
        if cap_rows:
            cap_entries = list(dict.fromkeys(str(r[0]) for r in cap_rows))
            share_cap_cr = sum(float(r[3]) - float(r[2]) for r in cap_rows if str(r[1]) in ctx.roles["account"]["share_capital"])
            share_prem_cr = sum(float(r[3]) - float(r[2]) for r in cap_rows if str(r[1]) in ctx.roles["account"]["share_premium"])
            expected_prem = max(0.0, expected_paid_in - expected_share_cap)
            if abs(share_cap_cr - expected_share_cap) <= tol and abs(share_prem_cr - expected_prem) <= tol:
                clears.append(
                    build_clear_dict(
                        ctx,
                        reconciler="share_register_property",
                        title=f"Share Capital & Dividend Postings Reconciled ({len(cap_entries)} entries)",
                        cleared_reason="Ledger Share Capital / Share Premium balances reconcile exactly to share_register/all.csv.",
                        all_transaction_ids=cap_entries,
                        typologies=["share_register_reconciled"],
                        entity_name=", ".join(dict.fromkeys(share_holders)) or "Shareholders",
                        entity_id="share-register-clean",
                    )
                )
            elif expected_paid_in > 0:
                leads.append(
                    build_lead_dict(
                        ctx,
                        reconciler="share_register_property",
                        title="Share Capital / Paid-In Balance Mismatch vs Share Register",
                        typologies=["share_register_balance_mismatch"],
                        all_transaction_ids=cap_entries,
                        diagnostic_transaction_ids=cap_entries[:2],
                        signals=[
                            {
                                "code": "SHARE_CAPITAL_MISMATCH",
                                "severity": "high",
                                "summary": (
                                    f"Ledger Share Capital (${share_cap_cr:,.2f}) / Share Premium (${share_prem_cr:,.2f}) "
                                    f"differs from share_register/all.csv (par ${expected_share_cap:,.2f}, premium ${expected_prem:,.2f})."
                                ),
                            }
                        ],
                        recommended_pbc={
                            "entry_number": cap_entries[0],
                            "document_type": "board_resolution",
                            "reason": "verify equity issuance/capitalization terms against share register",
                        },
                        base_risk=84.0,
                        evoi_bonus=7.0,
                        entity_name="Share Capital",
                        entity_id="share-register-mismatch",
                    )
                )

    # Check counterparty lists & any registry/owner records for staff matches
    disclosed_pairs: set[tuple[str, str]] = set()
    for _rel, _meta, rows in ctx.csv_by_kind_or_prefix("disclosures", ("disclosures/",)):
        for r in rows:
            enm, _ = parse_person_ref(first_nonempty(r, ("Employee",)))
            sup = first_nonempty(r, ("Supplier",))
            if enm and sup and sup != "-":
                disclosed_pairs.add((norm_text(enm), norm_text(sup)))

    counterparty_owner_hits: list[tuple[str, dict[str, str], str]] = list(share_staff_hits)

    # Direct match: supplier or customer named identically to an employee
    for cp_norm in sorted(ctx.suppliers_norm | ctx.customers_norm):
        if cp_norm in staff_name_map:
            st = staff_name_map[cp_norm]
            if (cp_norm, cp_norm) not in disclosed_pairs:
                counterparty_owner_hits.append((st["Name"], st, "counterparty name matches employee in staff-directory.csv"))

    # Any registry/shareholder documents in records/ naming a staff member as owner/director
    for rel_path, doc in owner_docs:
        text = doc["text"]
        # Identify counterparty name in doc (first company-like line)
        entity = Path(rel_path).stem
        for ln in text.splitlines():
            clean = ln.strip(" |")
            if re.search(r"\b(?:LLC|Inc|Ltd|Corp|LLP|Co|Holdings|Estates|Properties)\b", clean) and norm_text(clean) != norm_text(ctx.company_name):
                entity = clean
                break
        for m in _PERSON_OWN_DIR_RE.finditer(text):
            cand_norm = norm_text(m.group(1))
            if cand_norm in staff_name_map:
                st = staff_name_map[cand_norm]
                if (cand_norm, norm_text(entity)) not in disclosed_pairs:
                    counterparty_owner_hits.append((entity, st, f"named as owner/director of {entity} in {rel_path}"))
        # Also scan for exact staff full names anywhere in registry extract docs
        if staff_name_map:
            text_norm = norm_text(text)
            for sname_norm, st in staff_name_map.items():
                if len(sname_norm) >= 6 and sname_norm in text_norm:
                    if (sname_norm, norm_text(entity)) not in disclosed_pairs:
                        if not any(h[0] == entity and h[1].get("Person ID") == st.get("Person ID") for h in counterparty_owner_hits):
                            counterparty_owner_hits.append((entity, st, f"employee appears as owner/director in {rel_path}"))

    for entity_name, st, why in counterparty_owner_hits:
        tx_rows = ctx.con.execute(
            """
            SELECT DISTINCT "Entry number"
            FROM ledger
            WHERE "Memo" ILIKE ?
            ORDER BY "Entry number"
            """,
            [f"%{entity_name}%"],
        ).fetchall()
        eids = [str(r[0]) for r in tx_rows]
        if not eids:
            continue
        person = ctx.person_dict(st.get("Person ID"))
        _, actors, trap = _actors_for_entries(ctx, eids[:50])
        leads.append(
            build_lead_dict(
                ctx,
                reconciler="share_register_property",
                title=f"Staff Owner/Director Match on Counterparty ({st.get('Name')} / {entity_name})",
                typologies=["undisclosed_staff_owner_director"],
                all_transaction_ids=eids,
                diagnostic_transaction_ids=eids[:2],
                signals=[
                    {
                        "code": "STAFF_COUNTERPARTY_OWNER_MATCH",
                        "severity": "high",
                        "summary": (
                            f"Staff member {st.get('Name')} ({st.get('Title')}, {st.get('Department')}) "
                            f"matches {entity_name} ({why}) across {len(eids)} ledger entry(ies) with no prior disclosure."
                        ),
                    }
                ],
                recommended_pbc={
                    "entry_number": eids[0],
                    "document_type": "purchase_order",
                    "reason": f"confirm whether {st.get('Name')} had an active transactional role (not passive shareholder) on {entity_name}",
                },
                base_risk=83.0,
                evoi_bonus=8.0,
                primary_person=person,
                related_people=actors,
                entity_name=entity_name,
                entity_id=f"owner-match-{norm_text(entity_name)[:20]}",
                ap_clerk_trap_warning=trap,
            )
        )

    # --- 6B. Land & Buildings postings vs Property Titles & Property Purchase Files ---
    title_docs = ctx.docs_by_kind_or_prefix("property_title", ("property_title/",))
    purchase_docs = ctx.docs_by_kind_or_prefix("property_purchase_file", ("property_purchase_file/",))

    if title_docs or purchase_docs:
        titles: list[dict[str, Any]] = []
        for rel_path, doc in title_docs:
            kv = parse_kv_doc_fields(doc["text"])
            sid = extract_site_id(Path(rel_path).stem, ctx.site_pattern) or extract_site_id(kv.get("property", ""), ctx.site_pattern) or extract_site_id(doc["text"], ctx.site_pattern)
            titles.append(
                {
                    "path": rel_path,
                    "site_id": sid or Path(rel_path).stem,
                    "property": kv.get("property", ""),
                    "registered_owner": kv.get("registered owner", ""),
                    "acquired_on": parse_date(kv.get("acquired on")),
                    "land_cost": parse_money(kv.get("land cost")) or 0.0,
                    "building_cost": parse_money(kv.get("building cost")) or 0.0,
                    "status": norm_text(kv.get("status", "")),
                    "transfers": parse_property_transfers(doc["text"]),
                }
            )

        purchases_by_entry: dict[str, dict[str, Any]] = {}
        for rel_path, doc in purchase_docs:
            kv = parse_kv_doc_fields(doc["text"])
            je = kv.get("settlement journal", "").strip()
            pinfo = {
                "path": rel_path,
                "site_id": extract_site_id(kv.get("property", ""), ctx.site_pattern) or extract_site_id(doc["text"], ctx.site_pattern) or "",
                "property": kv.get("property", ""),
                "seller": kv.get("seller", "") or kv.get("grantor", ""),
                "settlement_date": parse_date(kv.get("settlement date")),
                "land_cost": parse_money(kv.get("of which land")) or 0.0,
                "building_cost": parse_money(kv.get("of which building")) or 0.0,
                "closing_costs": parse_money(kv.get("closing costs")) or 0.0,
                "price": parse_money(kv.get("price")) or 0.0,
                "journal_entry": je,
            }
            if je:
                purchases_by_entry[je] = pinfo

        prop_rows = ctx.con.execute(
            """
            SELECT "Entry number",
                   MIN("Posting date") AS dt,
                   MIN("Source") AS src,
                   SUM(CASE WHEN account_is("Account", 'land') THEN COALESCE("Debit", 0.0) - COALESCE("Credit", 0.0) ELSE 0.0 END) AS net_land,
                   SUM(CASE WHEN account_is("Account", 'buildings') THEN COALESCE("Debit", 0.0) - COALESCE("Credit", 0.0) ELSE 0.0 END) AS net_bldg,
                   MIN("Memo") AS memo
            FROM ledger
            WHERE account_is("Account", 'land')
               OR account_is("Account", 'buildings')
            GROUP BY "Entry number"
            ORDER BY 1
            """
        ).fetchall()

        prop_cleared: list[str] = []
        prop_mismatches: list[tuple[str, dt.date | None, float, str]] = []

        # Opening balance expectations: properties acquired strictly before ctx.min_date (or with no in-period transfer)
        prior_titles = [
            t for t in titles
            if (ctx.min_date is None or (t["acquired_on"] and t["acquired_on"] < ctx.min_date))
        ]
        in_period_titles = [
            t for t in titles
            if t not in prior_titles
        ]
        exp_open_land = sum(t["land_cost"] for t in prior_titles)
        exp_open_bldg = sum(t["building_cost"] for t in prior_titles)

        for en, post_dt_raw, _src, net_land, net_bldg, memo in prop_rows:
            en_s = str(en)
            post_dt = parse_date(post_dt_raw)
            nl = float(net_land or 0.0)
            nb = float(net_bldg or 0.0)
            tot = abs(nl) + abs(nb)
            memo_s = str(memo or "")

            if _entry_is_opening_carryforward(memo_s):
                if abs(nl - exp_open_land) <= tol and abs(nb - exp_open_bldg) <= tol:
                    prop_cleared.append(en_s)
                else:
                    prop_mismatches.append(
                        (
                            en_s,
                            post_dt,
                            tot,
                            f"opening Land=${nl:,.2f}/Buildings=${nb:,.2f} differs from prior property_title totals Land=${exp_open_land:,.2f}/Buildings=${exp_open_bldg:,.2f}",
                        )
                    )
                continue

            # Match against property_purchase_file or in-period property_title
            pfile = purchases_by_entry.get(en_s)
            matched_title = None
            if pfile:
                matched_title = next((t for t in titles if t["site_id"] == pfile["site_id"]), None)
                exp_l = pfile["land_cost"]
                exp_b = pfile["building_cost"]
                seller_norm = norm_text(pfile["seller"])
                payee_norm = norm_text(extract_wire_payee(memo_s))
                seller_ok = not seller_norm or not payee_norm or seller_norm in payee_norm or payee_norm in seller_norm
                owner_ok = (
                    matched_title is None
                    or not ctx.company_name
                    or norm_text(ctx.company_name) in norm_text(matched_title["registered_owner"])
                )
                title_amt_ok = (
                    matched_title is None
                    or (abs(matched_title["land_cost"] - exp_l) <= tol and abs(matched_title["building_cost"] - exp_b) <= tol)
                )
                if abs(nl - exp_l) <= tol and abs(nb - exp_b) <= tol and seller_ok and owner_ok and title_amt_ok:
                    prop_cleared.append(en_s)
                else:
                    reasons = []
                    if abs(nl - exp_l) > tol or abs(nb - exp_b) > tol:
                        reasons.append(f"ledger Land=${nl:,.2f}/Bldg=${nb:,.2f} vs purchase file Land=${exp_l:,.2f}/Bldg=${exp_b:,.2f}")
                    if not seller_ok:
                        reasons.append(f"payee '{extract_wire_payee(memo_s)}' != seller '{pfile['seller']}'")
                    if not owner_ok and matched_title:
                        reasons.append(f"title registered owner is '{matched_title['registered_owner']}'")
                    if not title_amt_ok and matched_title:
                        reasons.append("property title cost disagrees with purchase file")
                    prop_mismatches.append((en_s, post_dt, tot, "; ".join(reasons)))
            else:
                # Try matching directly to an in-period property_title by site/amount
                sid = extract_site_id(memo_s, ctx.site_pattern)
                cand_title = None
                for t in in_period_titles:
                    if (sid and t["site_id"] == sid) or (abs(nl - t["land_cost"]) <= tol and abs(nb - t["building_cost"]) <= tol):
                        cand_title = t
                        break
                if cand_title is not None and abs(nl - cand_title["land_cost"]) <= tol and abs(nb - cand_title["building_cost"]) <= tol:
                    owner_ok = not ctx.company_name or norm_text(ctx.company_name) in norm_text(cand_title["registered_owner"])
                    if owner_ok:
                        prop_cleared.append(en_s)
                    else:
                        prop_mismatches.append(
                            (en_s, post_dt, tot, f"title for {cand_title['site_id']} registered to '{cand_title['registered_owner']}', not company")
                        )
                else:
                    prop_mismatches.append(
                        (
                            en_s,
                            post_dt,
                            tot,
                            f"Land=${nl:,.2f}/Buildings=${nb:,.2f} posting ('{memo_s[:70]}') has no matching property_title or purchase file record",
                        )
                    )

        if prop_cleared:
            clears.append(
                build_clear_dict(
                    ctx,
                    reconciler="share_register_property",
                    title=f"Land & Building Postings Reconciled to Property Titles ({len(prop_cleared)} entries)",
                    cleared_reason="Opening balances and in-period property acquisitions match property_title and property_purchase_file records.",
                    all_transaction_ids=prop_cleared,
                    typologies=["property_title_reconciled"],
                    entity_name="Owned Properties",
                    entity_id="property-titles-clean",
                )
            )

        if prop_mismatches:
            eids = [x[0] for x in prop_mismatches]
            primary, related, trap = _actors_for_entries(ctx, eids)
            top = max(prop_mismatches, key=lambda x: x[2])
            leads.append(
                build_lead_dict(
                    ctx,
                    reconciler="share_register_property",
                    title=f"Land / Building Posting Mismatch vs Property Titles ({len(prop_mismatches)} entries)",
                    typologies=["property_title_mismatch"],
                    all_transaction_ids=eids,
                    diagnostic_transaction_ids=[top[0]] + [x[0] for x in prop_mismatches if x[0] != top[0]][:2],
                    signals=[
                        {
                            "code": "PROPERTY_TITLE_MISMATCH",
                            "severity": "critical",
                            "summary": f"{len(prop_mismatches)} Land/Building entry(ies) do not match property_title records ({top[0]} on {top[1]}: {top[3]}).",
                        }
                    ],
                    recommended_pbc={
                        "entry_number": top[0],
                        "document_type": "settlement_statement",
                        "reason": f"verify deed, registered owner, and consideration for Land/Building entry {top[0]}",
                    },
                    base_risk=90.0,
                    evoi_bonus=9.0,
                    primary_person=primary,
                    related_people=related,
                    entity_name="Land & Buildings",
                    entity_id="property-title-mismatch",
                    ap_clerk_trap_warning=trap,
                )
            )

    return leads, clears


# ---------------------------------------------------------------------------
# Public Entry Points
# ---------------------------------------------------------------------------

_RECONCILER_PIPELINE = (
    ("schedule_reconciliation", _reconcile_schedules),
    ("opening_items", _reconcile_opening_items),
    ("headcount_payroll", _reconcile_headcount_payroll),
    ("item_master", _reconcile_item_master),
    ("authority_disclosures", _reconcile_authority_disclosures),
    ("share_register_property", _reconcile_share_register_property),
)


def run_reconcilers_with_clears(
    dataset_dir: str | Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run all six corporate-records reconcilers and return ``(leads, auto_clears)``."""
    ctx = load_reconciler_context(dataset_dir)
    all_leads: list[dict[str, Any]] = []
    all_clears: list[dict[str, Any]] = []

    for _name, fn in _RECONCILER_PIPELINE:
        rec_leads, rec_clears = fn(ctx)
        all_leads.extend(rec_leads)
        all_clears.extend(rec_clears)

    all_leads.sort(key=lambda x: (-x["evoi_score"], -x["risk_score"], -x["exposure_amount"], x["title"]))
    for idx, lead in enumerate(all_leads, start=1):
        lead["lead_id"] = f"rec-{idx:03d}"

    all_clears.sort(key=lambda x: (-x["distinct_entry_count"], -x["exposure_amount"], x["title"]))
    for idx, cl in enumerate(all_clears, start=1):
        cl["lead_id"] = f"rec-cleared-{idx:03d}"

    return all_leads, all_clears


def run_reconcilers(dataset_dir: str | Path) -> list[dict[str, Any]]:
    """Run all six corporate-records reconcilers on ``dataset_dir`` and return suspect lead dicts."""
    leads, _ = run_reconcilers_with_clears(dataset_dir)
    return leads


def run_auto_clears(dataset_dir: str | Path) -> list[dict[str, Any]]:
    """Return routine entries proven clean against corporate records in ``dataset_dir``."""
    _, clears = run_reconcilers_with_clears(dataset_dir)
    return clears
