"""Neutralizer for original Practice anomalies before injecting fresh schemes.

Removes or normalizes the known wrongdoing and strong anomaly clusters present
in the Practice background ledger (see docs/PRACTICE_FINDINGS.md) while keeping
double-entry debits == credits balanced and preserving the full statistical
texture of the real ledger.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from collections import defaultdict
from typing import Any

from forensics.gym.generators.inject.config import (
    PRACTICE_CAPEX_THRESHOLD,
    PRACTICE_EXPENSE_STRUCTURING_MAX,
    PRACTICE_EXPENSE_STRUCTURING_MIN,
    PRACTICE_KNOWN_CULPRIT_VENDOR,
    PRACTICE_KNOWN_DUP_VENDOR,
    PRACTICE_STOCK_VAR_MAX_CLEAN,
)
from forensics.gym.generators.inject.renamer import RenamePlan

_AFFIX_RE = re.compile(r"^(?:A|R|CR|DUP|REV|COPY)-", re.IGNORECASE)


def _entry_amount(lines: list[dict[str, str]]) -> float:
    """Return total debit amount for a balanced journal entry."""
    return round(sum(float(r["Debit"]) for r in lines if r["Debit"]), 2)


def _scale_entry_amount(lines: list[dict[str, str]], new_total: float) -> None:
    """Scale a balanced journal entry proportionally to a new exact total debit."""
    old_total = _entry_amount(lines)
    if old_total <= 0 or new_total <= 0:
        return
    ratio = new_total / old_total
    deb_rows = [r for r in lines if r["Debit"]]
    cred_rows = [r for r in lines if r["Credit"]]
    if not deb_rows or not cred_rows:
        return

    # Scale debits and adjust last debit for rounding exactness
    deb_sum = 0.0
    for r in deb_rows[:-1]:
        val = round(float(r["Debit"]) * ratio, 2)
        r["Debit"] = f"{val:.2f}"
        deb_sum += val
    deb_rows[-1]["Debit"] = f"{max(0.01, round(new_total - deb_sum, 2)):.2f}"
    actual_total = round(sum(float(r["Debit"]) for r in deb_rows), 2)

    # Scale credits to match actual_total exactly
    cred_sum = 0.0
    for r in cred_rows[:-1]:
        val = round(float(r["Credit"]) * ratio, 2)
        r["Credit"] = f"{val:.2f}"
        cred_sum += val
    cred_rows[-1]["Credit"] = f"{max(0.01, round(actual_total - cred_sum, 2)):.2f}"


def _parse_mdy(raw: str) -> dt.date:
    """Parse MM/DD/YYYY posting date."""
    return dt.datetime.strptime(raw.strip(), "%m/%d/%Y").date()


def neutralize_practice_anomalies(
    entries: list[list[dict[str, str]]],
    plan: RenamePlan,
    staff_by_pid: dict[str, dict[str, str]],
    delegations_rows: list[dict[str, str]],
    rng: random.Random,
) -> tuple[list[list[dict[str, str]]], dict[str, int]]:
    """Neutralize known original Practice wrongdoing and extreme anomaly clusters.

    Operates on already-renamed entries (list of entries, each entry is a list of
    ledger row dicts) so every planted scheme and look-alike starts from a clean,
    realistic background without accidental unlabelled Practice culprits.

    Args:
        entries: Renamed journal entries grouped by Entry number.
        plan: RenamePlan (used to locate renamed versions of known Practice vendors).
        staff_by_pid: Renamed staff directory keyed by Person ID.
        delegations_rows: Renamed delegations register rows (for checking covered wires).
        rng: Seeded random generator for deterministic normalization.

    Returns:
        Tuple of (cleaned entries list, summary counts of neutralized categories).
    """
    stats: dict[str, int] = defaultdict(int)

    # Locate Finance Manager / CFO / Controller approver for neutralizing unapproved items
    cfo_row = next(
        (r for r in staff_by_pid.values() if "chief financial officer" in r.get("Title", "").lower()),
        None,
    )
    controller_row = next(
        (r for r in staff_by_pid.values() if "controller" in r.get("Title", "").lower() or "finance manager" in r.get("Title", "").lower()),
        cfo_row,
    )
    fallback_approver = controller_row or cfo_row or next(iter(staff_by_pid.values()))
    cfo_approver = cfo_row or fallback_approver

    renamed_culprit_vendor = plan.entity_map.get(PRACTICE_KNOWN_CULPRIT_VENDOR, "")
    renamed_dup_vendor = plan.entity_map.get(PRACTICE_KNOWN_DUP_VENDOR, "")

    # Track AP invoice signatures (vendor_prefix, amount) to neutralize duplicate pairs
    seen_ap_amount: dict[tuple[str, float], int] = defaultdict(int)
    seen_ap_core_doc: set[tuple[str, str]] = set()
    # Track payroll amounts per employee to neutralize >10x bonus spikes
    emp_pay_hist: dict[str, list[float]] = defaultdict(list)
    for ent in entries:
        if ent[0]["Source"] == "Payroll":
            emp = ent[0]["Document number"].split("-")[-1]
            emp_pay_hist[emp].append(_entry_amount(ent))
    emp_pay_median: dict[str, float] = {}
    for emp, vals in emp_pay_hist.items():
        s = sorted(vals)
        emp_pay_median[emp] = s[len(s) // 2]

    # Track supplier early-year AP median to smooth extreme >2.4x upward drift
    sup_amounts: dict[str, list[tuple[dt.date, float]]] = defaultdict(list)
    for ent in entries:
        if ent[0]["Source"] == "Accounts Payable":
            m_parts = ent[0]["Memo"].split(" inv ")
            if len(m_parts) == 2:
                sup_amounts[m_parts[0]].append((_parse_mdy(ent[0]["Posting date"]), _entry_amount(ent)))
    sup_early_med: dict[str, float] = {}
    for sup, pts in sup_amounts.items():
        if len(pts) >= 6:
            pts.sort(key=lambda x: x[0])
            early = sorted(v for _, v in pts[: max(3, len(pts) // 3)])
            late = sorted(v for _, v in pts[-max(3, len(pts) // 3) :])
            em, lm = early[len(early) // 2], late[len(late) // 2]
            if em > 0 and lm / em >= 2.2:
                sup_early_med[sup] = em

    cleaned: list[list[dict[str, str]]] = []
    for ent in entries:
        r0 = ent[0]
        src = r0["Source"]
        dn = r0["Document number"]
        memo = r0["Memo"]
        amt = _entry_amount(ent)
        pdate = _parse_mdy(r0["Posting date"])

        # 1. Drop Practice's original Jan FY+1 sales credit notes reversing Dec FY revenue
        if src == "Sales" and dn.startswith("CN-") and pdate.year == plan.fiscal_year + 1:
            stats["dropped_jan_credit_notes"] += 1
            continue

        # 2. Neutralize AP duplicate-invoice pairs (especially known culprit & dup vendors)
        if src == "Accounts Payable":
            sup_name = memo.split(" inv ")[0] if " inv " in memo else ""
            core_dn = _AFFIX_RE.sub("", dn.upper())
            is_dup_amt = seen_ap_amount[(sup_name, amt)] > 0
            is_dup_doc = bool(sup_name and (sup_name, core_dn) in seen_ap_core_doc)
            is_prefixed_dup = dn.upper().startswith(("R-INV-", "CR-INV-"))

            if is_prefixed_dup or is_dup_doc or (
                is_dup_amt and sup_name in (renamed_culprit_vendor, renamed_dup_vendor)
            ):
                # Drop the redundant duplicate entry cleanly so original Practice double-pays vanish
                stats["dropped_ap_duplicates"] += 1
                continue

            if is_dup_amt and amt >= 500.0:
                # Slightly perturb amount & doc number so accidental exact-amount pairs don't fire
                jitter = round(rng.uniform(3.17, 47.83), 2)
                _scale_entry_amount(ent, round(amt + jitter, 2))
                amt = _entry_amount(ent)
                stats["jittered_ap_same_amount"] += 1

            seen_ap_amount[(sup_name, amt)] += 1
            if sup_name:
                seen_ap_core_doc.add((sup_name, core_dn))

            # 3. Neutralize unapproved high-value FIXED ASSET 001 capitalizations
            has_capex = any("FIXED ASSET 001" in r["Account"] and r["Debit"] for r in ent)
            if has_capex and amt >= PRACTICE_CAPEX_THRESHOLD and not r0["Approver"]:
                for r in ent:
                    r["Approver"] = cfo_approver["Name"]
                    r["Approver ID"] = cfo_approver["Person ID"]
                stats["approved_background_capex"] += 1

            # 4. Smooth original Practice extreme price-drift suppliers (>2.2x)
            if sup_name in sup_early_med and amt > sup_early_med[sup_name] * 1.9:
                target = round(sup_early_med[sup_name] * rng.uniform(0.95, 1.35), 2)
                _scale_entry_amount(ent, target)
                stats["smoothed_price_drift"] += 1

        # 5. Neutralize Cash Disbursements matching dropped R-INV / CR-INV duplicates
        elif src == "Cash Disbursements":
            if " inv R-INV-" in memo or " inv CR-INV-" in memo:
                stats["dropped_cd_duplicates"] += 1
                continue

        # 6. Neutralize Practice stock-count variance spikes (`SC-...`)
        elif src == "Inventory" and dn.startswith("SC-"):
            if amt > PRACTICE_STOCK_VAR_MAX_CLEAN:
                clean_var = round(rng.uniform(42.15, 295.80), 2)
                _scale_entry_amount(ent, clean_var)
                stats["normalized_stock_variances"] += 1

        # 7. Neutralize Practice expense structuring below $500 (keep realistic amounts outside narrow 450..499 band)
        elif src == "Expense Claims":
            if PRACTICE_EXPENSE_STRUCTURING_MIN <= amt <= PRACTICE_EXPENSE_STRUCTURING_MAX:
                new_amt = round(rng.uniform(118.40, 389.75), 2)
                _scale_entry_amount(ent, new_amt)
                stats["normalized_expense_structuring"] += 1
            if r0["Preparer ID"] and r0["Preparer ID"] == r0["Approver ID"]:
                for r in ent:
                    r["Approver"] = fallback_approver["Name"]
                    r["Approver ID"] = fallback_approver["Person ID"]
                stats["fixed_self_approved_expenses"] += 1

        # 8. Neutralize Practice self-approved manual wires outside delegation
        elif src in ("General", "Property", "Treasury") and dn.startswith("WIRE-"):
            if r0["Preparer ID"] and (r0["Preparer ID"] == r0["Approver ID"] or not r0["Approver ID"]):
                appr = cfo_approver if amt >= 50000.0 else fallback_approver
                if appr["Person ID"] == r0["Preparer ID"]:
                    appr = cfo_approver
                for r in ent:
                    r["Approver"] = appr["Name"]
                    r["Approver ID"] = appr["Person ID"]
                stats["fixed_self_approved_wires"] += 1

        # 9. Neutralize extreme Practice payroll bonus spikes (>4x median)
        elif src == "Payroll":
            emp = dn.split("-")[-1]
            med = emp_pay_median.get(emp, amt)
            if med > 0 and amt > med * 4.0:
                _scale_entry_amount(ent, round(med * rng.uniform(1.02, 1.18), 2))
                stats["normalized_payroll_spikes"] += 1

        cleaned.append(ent)

    return cleaned, dict(stats)
