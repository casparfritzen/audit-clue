"""Planted fraud schemes, innocent look-alikes, and PBC document bundle builders.

Overview:
    Implements 15 distinct fraud scheme families and 13 distinct innocent
    look-alike families executed directly through the same bottom-up accounting
    process helpers and ``IdAllocator`` used by ``processes.py``. Renders complete
    journal-consistent PBC document bundles (``documents/<Entry number>/<filename>``
    + ``manifest.json``) via ``pbc_documents.py`` after final ``GJ-...`` entry
    numbers are assigned so all cross-references are exact.

Use Cases:
    - Called by ``generate.py`` to inject planted culprits and innocent look-alikes
      with zero surface-feature artifacts and full documentary ground truth.
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import math
import random
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from forensics.gym.generators.patterns.company import (
    CompanyWorld,
    Customer,
    Delegation,
    Disclosure,
    Employee,
    Supplier,
    _acct_no,
    _address,
    _reg_no,
    _title_case_token,
)
from forensics.gym.generators.patterns.config import (
    ENTITY_PREFIXES,
    LOOKALIKE_FAMILIES,
    SCHEME_FAMILIES,
)
from forensics.gym.generators.patterns.llm_phrasing import PhrasingEngine
from forensics.gym.generators.patterns.pbc_documents import (
    emit_ap_packet,
    emit_expense_packet,
    emit_general_wire_packet,
    emit_inventory_count_packet,
    emit_payroll_packet,
    emit_sales_cn_packet,
    emit_sales_invoice_packet,
    entry_num_suffix,
    make_asset_record_html,
    make_bank_statement_csv,
    make_change_history_csv,
    make_correspondence_html,
    make_customer_master_csv,
    make_journal_voucher_csv,
    make_payee_setup_html,
    make_registry_doc,
)
from forensics.gym.generators.patterns.processes import (
    IdAllocator,
    RawJournalEntry,
    format_ap_invoice_entry,
    format_cd_payment_entry,
    format_credit_note_entry,
    format_sales_invoice_entry,
    next_business_day,
    next_payment_run_day,
    pick_valid_approver,
)

_EMP_NO_RE = re.compile(r"\bemployee\s+([A-Za-z0-9_-]+)\b")


@dataclass
class PlantedOutcome:
    """Entries, corporate record side-effects, and truth metadata for planted runs."""

    entries: list[RawJournalEntry] = field(default_factory=list)
    culprit_specs: list[dict[str, Any]] = field(default_factory=list)
    lookalike_specs: list[dict[str, Any]] = field(default_factory=list)
    covenant_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)


def _doc_bundle_writer(entry_dir: Path, manifest_list: list[dict[str, str]]) -> Callable[[str, str, str, str | bytes], None]:
    """Return a helper that writes one PBC document file and appends to ``manifest_list``."""
    entry_dir.mkdir(parents=True, exist_ok=True)

    def add_doc(filename: str, mime_type: str, document_type: str, content: str | bytes) -> None:
        fp = entry_dir / filename
        if isinstance(content, bytes):
            fp.write_bytes(content)
        else:
            fp.write_text(content, encoding="utf-8")
        manifest_list.append(
            {
                "filename": filename,
                "mime_type": mime_type,
                "document_type": document_type,
            }
        )

    return add_doc


def _site_for_emp(world: CompanyWorld, emp: Employee) -> Any:
    return next((s for s in world.sites if s.site_id == emp.site_id), world.sites[0])


# --- Scheme & Look-alike Injection ---


def plant_schemes_and_lookalikes(
    world: CompanyWorld,
    ids: IdAllocator,
    rng: random.Random,
    phrasing: PhrasingEngine,
    target_culprits: int = 10,
    target_lookalikes: int = 12,
) -> PlantedOutcome:
    """Inject planted fraud culprits and innocent look-alikes through business processes."""
    out = PlantedOutcome()
    fy = world.fiscal_year
    id_style = world.chart.ids
    end_date = dt.date(fy + 1, 1, 30)
    pay_weekdays = tuple(world.control["payment_weekdays"])
    tax_rate = float(world.industry["sales_tax_rate"])

    used_actor_pids: set[str] = set()
    used_supplier_ids: set[str] = {d.supplier_id for d in world.disclosures if d.supplier_id != "-"}
    used_customer_ids: set[str] = set()

    ap_clerks = [e for e in world.employees if e.role == "ap"]
    ar_clerks = [e for e in world.employees if e.role == "ar"]
    gl_clerks = [e for e in world.employees if e.role == "gl"]
    wh_ops = [e for e in world.employees if e.role == "wh"]
    buyers_pool = [e for e in world.employees if e.role == "buyer"]
    cfo = next(e for e in world.employees if e.role == "cfo")
    treasury_mgr = next(e for e in world.employees if e.role == "treasury")

    def claim_emp(roles: tuple[str, ...]) -> Employee:
        pool = [
            e
            for e in world.employees
            if e.role in roles
            and e.person_id not in used_actor_pids
            and e.hire_date <= dt.date(fy, 1, 15)
            and e.leave_date is None
        ]
        if not pool:
            pool = [e for e in world.employees if e.person_id not in used_actor_pids and e.role not in ("ceo", "cfo", "ap")]
        chosen = rng.choice(pool)
        used_actor_pids.add(chosen.person_id)
        return chosen

    def claim_supplier(cat: str | None = None) -> Supplier:
        pool = [s for s in world.suppliers if s.supplier_id not in used_supplier_ids and (cat is None or s.category == cat)]
        chosen = rng.choice(pool)
        used_supplier_ids.add(chosen.supplier_id)
        return chosen

    def claim_customer() -> Customer:
        pool = [c for c in world.customers if c.customer_id not in used_customer_ids]
        chosen = rng.choice(pool)
        used_customer_ids.add(chosen.customer_id)
        return chosen

    def make_scheduled_cd(
        sup: Supplier,
        inv_no: str,
        inv_dt: dt.date,
        amt: float,
        lag_days: int | None = None,
        role_tag: str = "sibling",
        bspec: dict[str, Any] | None = None,
    ) -> tuple[RawJournalEntry, str, int, dt.date]:
        eff_lag = sup.terms_days if lag_days is None else lag_days
        pay_dt = next_payment_run_day(inv_dt + dt.timedelta(days=eff_lag), pay_weekdays, end_date)
        payref, run_no = ids.payref_no(pay_dt, rng)
        pay_clerk = rng.choice(ap_clerks)
        pay_app = treasury_mgr if (treasury_mgr.approval_limit is None or treasury_mgr.approval_limit >= amt) else cfo
        cd_e = format_cd_payment_entry(
            post_date=pay_dt,
            supplier_name=sup.name,
            inv_doc_no=inv_no,
            payref=payref,
            amount=amt,
            preparer=pay_clerk,
            approver=pay_app,
            planted_role=role_tag,
            bundle_spec=bspec,
        )
        return cd_e, payref, run_no, pay_dt

    families_order = list(SCHEME_FAMILIES)
    rot = ((world.seed - 101) * 3) % len(families_order)
    families_order = families_order[rot:] + families_order[:rot]

    selected_schemes: list[str] = []
    culprit_slots = 0
    for fam in families_order:
        cost = 2 if fam == "collusive_dual_control_wire" else 1
        if culprit_slots + cost <= target_culprits:
            selected_schemes.append(fam)
            culprit_slots += cost
        if culprit_slots == target_culprits:
            break
    for fam in families_order:
        if culprit_slots >= target_culprits:
            break
        if fam not in selected_schemes and fam != "collusive_dual_control_wire":
            selected_schemes.append(fam)
            culprit_slots += 1

    # --- Execute Selected Fraud Schemes ---
    for fam in selected_schemes:
        if fam == "undisclosed_vendor_ownership":
            mgr = claim_emp(("dept_mgr",))
            sup = claim_supplier("goods")
            sup.onboarded_by_pid = mgr.person_id
            sup.terms_days = 30
            sup.shareholders = [(mgr.name, "100 percent", sup.incorporated_on)]
            item = rng.choice(world.items)
            scheme_entries: list[RawJournalEntry] = []
            for m_num in rng.sample((2, 5, 8, 10), k=3):
                inv_dt = next_business_day(dt.date(fy, m_num, rng.randint(4, 18)))
                qty = rng.randint(18, 65)
                amt = round(qty * item.standard_cost * rng.uniform(0.98, 1.05), 2)
                inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
                po_no = ids.po_no(inv_dt - dt.timedelta(days=3), rng)
                ap_c = rng.choice(ap_clerks)

                spec: dict[str, Any] = {
                    "kind": "undisclosed_vendor_ownership",
                    "culprit": mgr,
                    "supplier": sup,
                    "inv_no": inv_no,
                    "po_no": po_no,
                    "item": item,
                    "qty": qty,
                    "amount": amt,
                    "ap_clerk": ap_c,
                    "inv_dt": inv_dt,
                }
                ap_e = format_ap_invoice_entry(
                    post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="INVENTORY 001",
                    amount=amt, preparer=ap_c, approver=None, planted_role="culprit", bundle_spec=spec,
                )
                cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
                spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
                out.entries.extend([ap_e, cd_e])
                scheme_entries.append(ap_e)

            out.culprit_specs.append({
                "person": mgr.name,
                "employee_id": mgr.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["purchase_order", "goods_receipt", "registry_extract", "entry_change_history"],
                "summary": f"{mgr.name} secretly owned {sup.name} without disclosure, ordered from it, signed goods receipts without warehouse delivery, and accelerated payment.",
            })

        elif fam == "bank_detail_diversion_double_pay":
            mgr = claim_emp(("dept_mgr", "proc_dir"))
            sup = claim_supplier("services")
            diverted_acct = id_style.bank_acct(rng)
            inv_dt1 = next_business_day(dt.date(fy, rng.randint(4, 9), rng.randint(3, 12)))
            inv_dt2 = next_business_day(inv_dt1 + dt.timedelta(days=rng.randint(6, 11)))
            amt = round(math.exp(rng.gauss(8.05, 1.05)), 2)
            orig_inv = ids.supplier_invoice_no(sup, inv_dt1, rng)
            alt_inv = f"R-{orig_inv}" if not orig_inv.startswith("INV-") else orig_inv.replace("INV-", "IN", 1)
            ids._used.add(alt_inv)
            po_no = ids.po_no(inv_dt1 - dt.timedelta(days=5), rng)
            ap_c = rng.choice(ap_clerks)
            app1 = pick_valid_approver(world, rng, amt, ("ap_sup", "fin_mgr", "controller"), ap_c.person_id, inv_dt1)
            req_buyer = rng.choice(buyers_pool)
            rec_wh = rng.choice(wh_ops)

            ap_orig = format_ap_invoice_entry(
                post_date=inv_dt1, supplier=sup, doc_no=orig_inv, acct_code=sup.default_account_code,
                amount=amt, preparer=ap_c, approver=app1, planted_role="sibling",
            )
            cd_orig, payref1, run1, pay_dt1 = make_scheduled_cd(sup, orig_inv, inv_dt1, amt, role_tag="sibling")
            spec = {
                "kind": "bank_detail_diversion_double_pay",
                "culprit": mgr,
                "supplier": sup,
                "orig_inv": orig_inv,
                "alt_inv": alt_inv,
                "po_no": po_no,
                "amount": amt,
                "diverted_acct": diverted_acct,
                "ap_clerk": ap_c,
                "approver1": app1,
                "requester": req_buyer,
                "receiver": rec_wh,
                "inv_dt1": inv_dt1,
                "pay_dt1": pay_dt1,
                "payref1": payref1,
                "run1": run1,
                "inv_dt2": inv_dt2,
                "ap_orig": ap_orig,
                "cd_orig": cd_orig,
            }
            ap_dup = format_ap_invoice_entry(
                post_date=inv_dt2, supplier=sup, doc_no=alt_inv, acct_code=sup.default_account_code,
                amount=amt, preparer=ap_c, approver=app1,
                planted_role="culprit", bundle_spec=spec,
            )
            cd_dup, payref2, run2, pay_dt2 = make_scheduled_cd(sup, alt_inv, inv_dt2, amt, role_tag="culprit", bspec=spec)
            spec.update({"ap_dup": ap_dup, "cd_dup": cd_dup, "payref2": payref2, "run2": run2, "pay_dt2": pay_dt2})
            ap_orig.bundle_spec = spec
            cd_orig.bundle_spec = spec
            out.entries.extend([ap_orig, cd_orig, ap_dup, cd_dup])

            out.culprit_specs.append({
                "person": mgr.name,
                "employee_id": mgr.employee_no,
                "scheme_family": fam,
                "entry_refs": [ap_dup, cd_dup],
                "proving_document_types": ["entry_change_history", "vendor_change_history", "account_holder", "payment_confirmation"],
                "summary": f"{mgr.name} filed a bank notice diverting {sup.name} payments to a personal account and forwarded a reissued duplicate invoice for settlement.",
            })

        elif fam == "ghost_supplier_shell_billing":
            culprit = claim_emp(("buyer", "ap_sup"))
            sup = claim_supplier("services")
            sup.address = culprit.home_address
            sup.onboarded_by_pid = culprit.person_id
            sup.onboarded_on = f"{fy}-01-19"
            ghost_acct = id_style.bank_acct(rng)
            sup.remittance_account = ghost_acct
            scheme_entries = []
            for m_num in (3, 7, 11):
                inv_dt = next_business_day(dt.date(fy, m_num, rng.randint(6, 20)))
                amt = round(math.exp(rng.gauss(7.85, 1.05)), 2)
                inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
                po_no = ids.po_no(inv_dt - dt.timedelta(days=2), rng)
                ap_c = rng.choice(ap_clerks)
                inv_app = pick_valid_approver(world, rng, amt, ("ap_sup", "fin_mgr", "controller"), ap_c.person_id, inv_dt)
                spec = {
                    "kind": "ghost_supplier_shell_billing",
                    "culprit": culprit,
                    "supplier": sup,
                    "inv_no": inv_no,
                    "po_no": po_no,
                    "amount": amt,
                    "inv_dt": inv_dt,
                }
                ap_e = format_ap_invoice_entry(
                    post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code=sup.default_account_code,
                    amount=amt, preparer=ap_c, approver=inv_app, planted_role="culprit", bundle_spec=spec,
                )
                cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="culprit", bspec=spec)
                spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
                out.entries.extend([ap_e, cd_e])
                scheme_entries.extend([ap_e, cd_e])

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["vendor_master", "account_holder", "registry_extract", "goods_receipt", "entry_change_history"],
                "summary": f"{culprit.name} onboarded unregistered shell vendor {sup.name} at a residential address, signed receipts without warehouse delivery, and collected payments in a personal account.",
            })

        elif fam == "expense_receipt_inflation_and_duplication":
            culprit = claim_emp(("rep", "field"))
            controller = next(e for e in world.employees if e.role == "controller")
            mgr = world.emp_by_pid.get(culprit.manager_pid) or controller
            shared_rcpt_no = f"R{rng.randint(1000000, 9999999)}"
            scheme_entries = []
            for idx_c, m_num in enumerate((3, 6, 9)):
                c_dt = next_business_day(dt.date(fy, m_num, rng.randint(8, 22)))
                ec_no = ids.expense_claim_no(c_dt, rng)
                receipt_actual = round(math.exp(rng.gauss(3.75, 0.55)), 2)
                claimed_amt = round(receipt_actual * rng.uniform(2.15, 3.35), 2)
                extra_meal = round(math.exp(rng.gauss(3.55, 0.55)), 2) if idx_c == 1 else 0.0
                extra_off = round(math.exp(rng.gauss(3.35, 0.50)), 2) if idx_c == 2 else 0.0
                tot_ec = round(claimed_amt + extra_meal + extra_off, 2)
                lim2 = float(world.control["expense_second_approval"])
                exp_app = mgr if (tot_ec < lim2 and (mgr.approval_limit is None or mgr.approval_limit >= tot_ec)) else controller
                ec_lns: list[tuple[str, float, float]] = [("TRAVEL 001", claimed_amt, 0.0)]
                if extra_meal > 0:
                    ec_lns.append(("MEALS 001", extra_meal, 0.0))
                if extra_off > 0:
                    ec_lns.append(("MEALS 001", round(extra_off * 0.55, 2), 0.0))
                    ec_lns.append(("OFFICE 001", round(extra_off - round(extra_off * 0.55, 2), 2), 0.0))
                ec_lns.append(("CASH 001", 0.0, tot_ec))
                spec = {
                    "kind": "expense_receipt_inflation_and_duplication",
                    "culprit": culprit,
                    "approver": exp_app,
                    "ec_no": ec_no,
                    "c_dt": c_dt,
                    "receipt_no": shared_rcpt_no if idx_c < 2 else f"R{rng.randint(1000000, 9999999)}",
                    "receipt_actual": receipt_actual,
                    "claimed_amt": claimed_amt,
                    "tot_ec": tot_ec,
                    "extra_lines": ec_lns[:-1],
                }
                ec_entry = RawJournalEntry(
                    posting_date=c_dt,
                    source="Expense Claims",
                    doc_no=ec_no,
                    memo=f"Expense claim {ec_no} employee {culprit.employee_no}",
                    lines=ec_lns,
                    preparer_name=culprit.name,
                    preparer_id=culprit.person_id,
                    approver_name=exp_app.name,
                    approver_id=exp_app.person_id,
                    planted_role="culprit",
                    bundle_spec=spec,
                )
                spec["ec_entry"] = ec_entry
                out.entries.append(ec_entry)
                scheme_entries.append(ec_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["claim_form", "expense_receipt", "expense_claims_list"],
                "summary": f"{culprit.name} inflated expense claims well above underlying merchant receipt totals and reused the same receipt across multiple claims.",
            })

        elif fam == "ghost_payroll_kept_leaver":
            culprit = claim_emp(("pay", "hr"))
            existing_enos = {e.employee_no for e in world.employees}
            ghost_emp_no = id_style.ghost_emp_no(rng, existing_enos)
            ghost_acct = id_style.bank_acct(rng)
            base_leaver_gross = round(math.exp(rng.gauss(8.35, 0.42)), 2)
            scheme_entries = []
            start_m = rng.randint(1, 8)
            for m_num in range(start_m, start_m + 4):
                ym = f"{fy}-{m_num:02d}"
                pay_dt = dt.date(fy, m_num, 26)
                while pay_dt.weekday() >= 5:
                    pay_dt -= dt.timedelta(days=1)
                gross = round(base_leaver_gross * rng.uniform(0.99, 1.02), 2)
                er_tax = round(gross * 0.0765, 2)
                wh_amt = round(gross * 0.285 + er_tax, 2)
                net_pay = round(gross + er_tax - wh_amt, 2)
                jv_no = ids.jv_no(pay_dt, rng)
                spec = {
                    "kind": "ghost_payroll_kept_leaver",
                    "culprit": culprit,
                    "ghost_emp_no": ghost_emp_no,
                    "ghost_acct": ghost_acct,
                    "ym": ym,
                    "pay_dt": pay_dt,
                    "net_pay": net_pay,
                    "jv_no": jv_no,
                }
                p_entry = RawJournalEntry(
                    posting_date=pay_dt,
                    source="Payroll",
                    doc_no=id_style.payslip_no(ym, ghost_emp_no),
                    memo=f"Payroll {ym} employee {ghost_emp_no}",
                    lines=[
                        ("WAGES 001", gross, 0.0),
                        ("PAYROLL TAX 001", er_tax, 0.0),
                        ("WH PAYABLE 001", 0.0, wh_amt),
                        ("CASH 002", 0.0, net_pay),
                    ],
                    preparer_name="SYSTEM",
                    preparer_id="",
                    approver_name="",
                    approver_id="",
                    planted_role="culprit",
                    bundle_spec=spec,
                )
                spec["p_entry"] = p_entry
                out.entries.append(p_entry)
                scheme_entries.append(p_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["entry_change_history", "account_holder", "payee_setup", "bank_statement"],
                "summary": f"{culprit.name} inserted phantom employee {ghost_emp_no} absent from the staff directory into payroll runs paying into {culprit.name}'s bank account.",
            })

        elif fam == "split_purchase_threshold_evasion":
            culprit = claim_emp(("dept_mgr",))
            sup = claim_supplier("services")
            lim = culprit.approval_limit or 10000.0
            base_dt = next_business_day(dt.date(fy, rng.randint(4, 10), 9))
            scheme_entries = []
            parts_amts = [round(lim * rng.uniform(0.84, 0.94), 2) for _ in range(3)]
            total_quote = round(sum(parts_amts), 2)
            wo_ref = f"WO-{fy}-{rng.randint(210, 890)}"
            wh_rec = rng.choice(wh_ops)
            for p_i, p_amt in enumerate(parts_amts):
                inv_dt = next_business_day(base_dt + dt.timedelta(days=p_i))
                inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
                po_no = ids.po_no(inv_dt - dt.timedelta(days=1), rng)
                ap_c = rng.choice(ap_clerks)
                spec = {
                    "kind": "split_purchase_threshold_evasion",
                    "culprit": culprit,
                    "supplier": sup,
                    "inv_no": inv_no,
                    "po_no": po_no,
                    "wo_ref": wo_ref,
                    "part_idx": p_i + 1,
                    "receiver": wh_rec,
                    "amount": p_amt,
                    "total_quote": total_quote,
                    "limit": lim,
                    "inv_dt": inv_dt,
                }
                ap_e = format_ap_invoice_entry(
                    post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="REPAIRS 001",
                    amount=p_amt, preparer=ap_c, approver=culprit, planted_role="culprit", bundle_spec=spec,
                )
                cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, p_amt, role_tag="sibling", bspec=spec)
                spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
                out.entries.extend([ap_e, cd_e])
                scheme_entries.append(ap_e)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["purchase_order", "supplier_contract_file", "approval_record", "supplier_invoice"],
                "summary": f"{culprit.name} split a single {total_quote:,.2f} overhaul work order ({wo_ref}) with {sup.name} into three sequential orders just below the {lim:,.2f} role limit.",
            })

        elif fam == "kickback_supplier_price_drift":
            culprit = claim_emp(("buyer",))
            sup = claim_supplier("goods")
            item = rng.choice(world.items)
            sup.shareholders = [
                (sup.shareholders[0][0], "80 percent", sup.incorporated_on),
                (culprit.name, "20 percent", f"15 Jan {fy}"),
            ]
            scheme_entries = []
            mults = (1.28, 1.52, 1.79)
            wh_rec = rng.choice(wh_ops)
            for s_idx, m_num in enumerate((2, 6, 10)):
                inv_dt = next_business_day(dt.date(fy, m_num, rng.randint(5, 19)))
                qty = rng.randint(25, 65)
                unit_p = round(item.standard_cost * mults[s_idx], 2)
                amt = round(qty * unit_p, 2)
                inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
                po_no = ids.po_no(inv_dt - dt.timedelta(days=3), rng)
                ap_c = rng.choice(ap_clerks)
                app = pick_valid_approver(world, rng, amt, ("ap_sup", "fin_mgr", "controller"), ap_c.person_id, inv_dt)
                spec = {
                    "kind": "kickback_supplier_price_drift",
                    "culprit": culprit,
                    "supplier": sup,
                    "item": item,
                    "qty": qty,
                    "unit_p": unit_p,
                    "amount": amt,
                    "inv_no": inv_no,
                    "po_no": po_no,
                    "inv_dt": inv_dt,
                    "receiver": wh_rec,
                }
                ap_e = format_ap_invoice_entry(
                    post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="INVENTORY 001",
                    amount=amt, preparer=ap_c, approver=None, planted_role="culprit", bundle_spec=spec,
                )
                cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
                spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
                out.entries.extend([ap_e, cd_e])
                scheme_entries.append(ap_e)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["purchase_order", "supplier_invoice", "supplier_contract_file", "registry_extract", "entry_change_history"],
                "summary": f"{culprit.name} overrode fixed contract unit prices for {sup.name} up to 79 percent above standard cost while holding an undisclosed 20 percent stake in {sup.name}.",
            })

        elif fam == "premature_revenue_cutoff_stuffing":
            culprit = claim_emp(("sales_mgr", "rep"))
            ar_c = rng.choice(ar_clerks)
            scheme_entries = []
            cn_refs: list[tuple[str, float, RawJournalEntry, str]] = []
            for d_day in (26, 29, 30):
                inv_dt = dt.date(fy, 12, d_day)
                while inv_dt.weekday() >= 5:
                    inv_dt -= dt.timedelta(days=1)
                cust = claim_customer()
                cust.rep_pid = culprit.person_id
                cust.rep_emp_no = culprit.employee_no
                item = rng.choice(world.items)
                qty = rng.randint(45, 130)
                net_amt = round(qty * item.unit_price, 2)
                inv_no = ids.cust_inv_no(inv_dt, rng)
                so_no = ids.sales_order_no(inv_dt - dt.timedelta(days=1), rng)
                cpo_no = id_style.cpo_no(rng.randint(410000, 489999))
                cn_dt = next_business_day(dt.date(fy + 1, 1, rng.randint(9, 21)))
                cn_no = ids.credit_note_no(cn_dt, rng)
                cn_app = pick_valid_approver(world, rng, net_amt * (1.0 + tax_rate), ("sales_dir", "controller"), ar_c.person_id, cn_dt)

                spec = {
                    "kind": "premature_revenue_cutoff_stuffing",
                    "culprit": culprit,
                    "ar_clerk": ar_c,
                    "customer": cust,
                    "item": item,
                    "qty": qty,
                    "net_amt": net_amt,
                    "inv_no": inv_no,
                    "so_no": so_no,
                    "cpo_no": cpo_no,
                    "cn_no": cn_no,
                    "inv_dt": inv_dt,
                    "cn_dt": cn_dt,
                    "cn_refs": cn_refs,
                }
                s_entry, _, gross_s = format_sales_invoice_entry(
                    post_date=inv_dt, customer=cust, inv_no=inv_no, rev_acct_code="SERVICE REVENUE 001",
                    net_amount=net_amt, tax_rate=tax_rate, preparer_name="SYSTEM", preparer_id="",
                    planted_role="culprit", bundle_spec=spec,
                )
                cn_entry, gross_cn = format_credit_note_entry(
                    post_date=cn_dt, customer_name=cust.name, cn_no=cn_no, rev_acct_code="SERVICE REVENUE 001",
                    net_amount=net_amt, tax_rate=tax_rate, preparer=ar_c, approver=cn_app,
                    planted_role="sibling", bundle_spec=spec,
                )
                spec.update({"s_entry": s_entry, "cn_entry": cn_entry, "gross_amt": gross_s, "cn_gross": gross_cn})
                cn_refs.append((inv_no, net_amt, cn_entry, cn_dt.isoformat()))
                out.entries.extend([s_entry, cn_entry])
                scheme_entries.append(s_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["sales_order", "dispatch_record", "contract_file", "incentive_statement"],
                "summary": f"{culprit.name} overrode year-end billing holds on unshipped orders with no advance-billing contract to clear the Q4 bonus target before January credit notes.",
            })

        elif fam == "inventory_shrinkage_theft_writeoff":
            culprit = claim_emp(("wh_sup",))
            site = world.sites[-1]
            scheme_entries = []
            for q_num, m_num in ((1, 3), (2, 6), (4, 12)):
                sc_dt = dt.date(fy, m_num, calendar.monthrange(fy, m_num)[1])
                while sc_dt.weekday() >= 5:
                    sc_dt -= dt.timedelta(days=1)
                sc_doc = id_style.sc_doc_no(fy, f"Q{q_num}", site.site_id)
                ids._used.add(sc_doc)
                item = rng.choice(world.items)
                missing_qty = rng.randint(14, 38)
                amt = round(missing_qty * item.standard_cost, 2)
                gl_c = rng.choice(gl_clerks)
                app = pick_valid_approver(world, rng, amt, ("controller", "fin_mgr"), gl_c.person_id, sc_dt)
                jv_no = ids.jv_no(sc_dt, rng)
                spec = {
                    "kind": "inventory_shrinkage_theft_writeoff",
                    "culprit": culprit,
                    "site": site,
                    "item": item,
                    "missing_qty": missing_qty,
                    "sc_doc": sc_doc,
                    "jv_no": jv_no,
                    "amount": amt,
                    "sc_dt": sc_dt,
                    "preparer": gl_c,
                    "approver": app,
                }
                sc_entry = RawJournalEntry(
                    posting_date=sc_dt,
                    source="Inventory",
                    doc_no=sc_doc,
                    memo=f"Stock count adjustment {sc_doc}",
                    lines=[("INVENTORY ADJ 001", amt, 0.0), ("INVENTORY 001", 0.0, amt)],
                    preparer_name=gl_c.name,
                    preparer_id=gl_c.person_id,
                    approver_name=app.name,
                    approver_id=app.person_id,
                    planted_role="culprit",
                    bundle_spec=spec,
                )
                spec["sc_entry"] = sc_entry
                out.entries.append(sc_entry)
                scheme_entries.append(sc_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["journal_voucher", "stock_count_sheet", "stock_movements", "entry_change_history"],
                "summary": f"{culprit.name} waived dual recount verification on quarterly stock counts to write off unbilled gate releases keyed by {culprit.name}.",
            })

        elif fam == "improper_opex_capitalization":
            culprit = claim_emp(("fin_mgr", "controller"))
            sup = claim_supplier("services")
            req_buyer = rng.choice(buyers_pool)
            rec_wh = rng.choice(wh_ops)
            scheme_entries = []
            for m_num in (8, 11):
                inv_dt = next_business_day(dt.date(fy, m_num, rng.randint(14, 25)))
                amt = round(math.exp(rng.gauss(9.8, 0.45)), 2)
                ap_c = rng.choice(ap_clerks)
                inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
                po_no = ids.po_no(inv_dt - dt.timedelta(days=5), rng)
                app = culprit if (culprit.approval_limit is None or culprit.approval_limit >= amt) else pick_valid_approver(world, rng, amt, ("controller", "cfo"), ap_c.person_id, inv_dt)
                spec = {
                    "kind": "improper_opex_capitalization",
                    "culprit": culprit,
                    "supplier": sup,
                    "inv_no": inv_no,
                    "po_no": po_no,
                    "amount": amt,
                    "inv_dt": inv_dt,
                    "requester": req_buyer,
                    "receiver": rec_wh,
                    "approver": app,
                }
                cap_entry = format_ap_invoice_entry(
                    post_date=inv_dt,
                    supplier=sup,
                    doc_no=inv_no,
                    acct_code="FIXED ASSET 001",
                    amount=amt,
                    preparer=ap_c,
                    approver=app,
                    planted_role="culprit",
                    bundle_spec=spec,
                )
                cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
                spec.update({"ap_entry": cap_entry, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
                out.entries.extend([cap_entry, cd_e])
                scheme_entries.append(cap_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": scheme_entries,
                "proving_document_types": ["asset_record", "supplier_invoice", "ap_voucher", "entry_change_history"],
                "summary": f"{culprit.name} recoded recurring janitorial cleaning and filter-consumable invoices from {sup.name} into fixed assets.",
            })

        elif fam == "round_trip_covenant_manipulation":
            culprit = claim_emp(("treasury", "controller"))
            cust = claim_customer()
            conduit_name = f"{_title_case_token(rng.choice(ENTITY_PREFIXES))} Advisory Partners LLC"
            conduit_reg = id_style.reg_no(rng, ext=False)
            conduit_acct = id_style.bank_acct(rng)
            w_dt = next_business_day(dt.date(fy, 9, 24))
            s_dt = next_business_day(dt.date(fy, 9, 27))
            r_dt = next_business_day(dt.date(fy, 9, 29))
            net_amt = round(math.exp(rng.gauss(11.15, 0.35)), 2)
            w_no = ids.wire_no(w_dt, rng)
            jv_no = ids.jv_no(w_dt, rng)
            inv_no = ids.cust_inv_no(s_dt, rng)
            so_no = ids.sales_order_no(s_dt, rng)
            cpo_no = id_style.cpo_no(rng.randint(410000, 489999))
            rcpt_no = ids.receipt_no(r_dt, rng)
            gl_c = rng.choice(gl_clerks)

            s_entry, _, gross_amt = format_sales_invoice_entry(
                post_date=s_dt, customer=cust, inv_no=inv_no, rev_acct_code="SERVICE REVENUE 002",
                net_amount=net_amt, tax_rate=tax_rate, planted_role="culprit",
            )
            w_app = culprit if (culprit.approval_limit is None or culprit.approval_limit >= gross_amt) else pick_valid_approver(world, rng, gross_amt, ("treasury", "cfo"), gl_c.person_id, w_dt)

            spec = {
                "kind": "round_trip_covenant_manipulation",
                "culprit": culprit,
                "customer": cust,
                "conduit_name": conduit_name,
                "conduit_reg": conduit_reg,
                "conduit_acct": conduit_acct,
                "w_no": w_no,
                "jv_no": jv_no,
                "inv_no": inv_no,
                "so_no": so_no,
                "cpo_no": cpo_no,
                "gross_amt": gross_amt,
                "net_amt": net_amt,
                "tax_amt": round(gross_amt - net_amt, 2),
                "w_dt": w_dt,
                "s_dt": s_dt,
                "r_dt": r_dt,
                "preparer": gl_c,
                "approver": w_app,
            }
            w_entry = RawJournalEntry(
                posting_date=w_dt,
                source="General",
                doc_no=w_no,
                memo=f"Wire payment - {conduit_name} per agreement",
                lines=[("PROF FEES 001", gross_amt, 0.0), ("CASH 001", 0.0, gross_amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=w_app.name,
                approver_id=w_app.person_id,
                planted_role="culprit",
                bundle_spec=spec,
            )
            rcpt_entry = RawJournalEntry(
                posting_date=r_dt,
                source="Cash Receipts",
                doc_no=rcpt_no,
                memo=f"Deposit - {cust.name}",
                lines=[("CASH 001", gross_amt, 0.0), ("AR 001", 0.0, gross_amt)],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
                planted_role="sibling",
                bundle_spec=spec,
            )
            s_entry.bundle_spec = spec
            spec.update({"w_entry": w_entry, "s_entry": s_entry, "rcpt_entry": rcpt_entry})
            out.entries.extend([w_entry, s_entry, rcpt_entry])
            out.covenant_overrides[f"{id_style.term_loan_id}|{fy}-Q3"] = {"leverage": "2.98", "interest_cover": "4.03"}

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": [w_entry, s_entry],
                "proving_document_types": ["wire_instruction", "bank_statement", "dispatch_record", "registry_extract"],
                "summary": f"{culprit.name} wired {gross_amt:,.2f} to {conduit_name}, which returned the exact sum against an unshipped {cust.name} invoice before Q3 covenant testing.",
            })

        elif fam == "collusive_dual_control_wire":
            prep_emp = claim_emp(("gl",))
            app_emp = claim_emp(("fin_mgr",))
            shell_name = f"{_title_case_token(rng.choice(ENTITY_PREFIXES))} Advisory Partners LLC"
            shell_reg = id_style.reg_no(rng, ext=False)
            shell_acct = id_style.bank_acct(rng)
            shell_addr, shell_city = _address(rng)
            lim = app_emp.approval_limit or 50000.0
            scheme_entries = []
            for m_num in (4, 8):
                w_dt = next_business_day(dt.date(fy, m_num, 14))
                w_amt = round(min(lim * 0.88, math.exp(rng.gauss(9.7, 0.55))), 2)
                w_no = ids.wire_no(w_dt, rng)
                jv_no = ids.jv_no(w_dt, rng)
                spec = {
                    "kind": "collusive_dual_control_wire",
                    "prep_emp": prep_emp,
                    "app_emp": app_emp,
                    "shell_name": shell_name,
                    "shell_reg": shell_reg,
                    "shell_acct": shell_acct,
                    "shell_addr": f"{shell_addr}; {shell_city}",
                    "w_no": w_no,
                    "jv_no": jv_no,
                    "amount": w_amt,
                    "w_dt": w_dt,
                }
                w_entry = RawJournalEntry(
                    posting_date=w_dt,
                    source="General",
                    doc_no=w_no,
                    memo=f"Wire payment - {shell_name} monthly retainer",
                    lines=[("PROF FEES 001", w_amt, 0.0), ("CASH 001", 0.0, w_amt)],
                    preparer_name=prep_emp.name,
                    preparer_id=prep_emp.person_id,
                    approver_name=app_emp.name,
                    approver_id=app_emp.person_id,
                    planted_role="culprit",
                    bundle_spec=spec,
                )
                spec["w_entry"] = w_entry
                out.entries.append(w_entry)
                scheme_entries.append(w_entry)

            for actor, partner in ((prep_emp, app_emp), (app_emp, prep_emp)):
                out.culprit_specs.append({
                    "person": actor.name,
                    "employee_id": actor.employee_no,
                    "scheme_family": fam,
                    "entry_refs": scheme_entries,
                    "proving_document_types": ["wire_instruction", "approval_record", "registry_extract", "payee_setup"],
                    "summary": f"{actor.name} and {partner.name} split preparer and approver roles to wire retainers to {shell_name}, an undisclosed entity co-owned 50/50 by both.",
                })

        elif fam == "ghost_customer_credit_note_diversion":
            culprit = claim_emp(("ar",))
            cust = claim_customer()
            pers_acct = id_style.bank_acct(rng)
            cn_dt = next_business_day(dt.date(fy, 7, 16))
            ref_dt = next_business_day(cn_dt + dt.timedelta(days=3))
            net_amt = round(math.exp(rng.gauss(9.3, 0.45)), 2)
            cn_no = ids.credit_note_no(cn_dt, rng)
            orig_inv = ids.cust_inv_no(cn_dt - dt.timedelta(days=19), rng)
            cn_app = pick_valid_approver(world, rng, net_amt * (1.0 + tax_rate), ("sales_mgr", "sales_dir"), culprit.person_id, cn_dt)
            cn_entry, gross_amt = format_credit_note_entry(
                post_date=cn_dt, customer_name=cust.name, cn_no=cn_no, rev_acct_code="SERVICE REVENUE 001",
                net_amount=net_amt, tax_rate=tax_rate, preparer=culprit, approver=cn_app, planted_role="culprit",
            )
            w_no = ids.wire_no(ref_dt, rng)
            jv_no = ids.jv_no(ref_dt, rng)
            gl_c = rng.choice(gl_clerks)
            w_app = pick_valid_approver(world, rng, gross_amt, ("treasury", "fin_mgr", "controller"), gl_c.person_id, ref_dt)
            w_entry = RawJournalEntry(
                posting_date=ref_dt,
                source="General",
                doc_no=w_no,
                memo=f"Wire payment - {cust.name} refund",
                lines=[("AR 001", gross_amt, 0.0), ("CASH 001", 0.0, gross_amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=w_app.name,
                approver_id=w_app.person_id,
                planted_role="culprit",
            )
            spec = {
                "kind": "ghost_customer_credit_note_diversion",
                "culprit": culprit,
                "customer": cust,
                "pers_acct": pers_acct,
                "cn_no": cn_no,
                "orig_inv": orig_inv,
                "w_no": w_no,
                "jv_no": jv_no,
                "gross_amt": gross_amt,
                "cn_dt": cn_dt,
                "ref_dt": ref_dt,
                "cn_entry": cn_entry,
                "w_entry": w_entry,
                "w_preparer": gl_c,
                "w_approver": w_app,
            }
            cn_entry.bundle_spec = spec
            w_entry.bundle_spec = spec
            out.entries.extend([cn_entry, w_entry])

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": [cn_entry, w_entry],
                "proving_document_types": ["entry_change_history", "account_holder", "customer_master", "wire_instruction"],
                "summary": f"{culprit.name} entered an unsubstantiated credit note for {cust.name} and altered the refund beneficiary account to a personal bank account.",
            })

        elif fam == "related_party_asset_undersale":
            culprit = claim_emp(("coo", "dept_mgr"))
            buyer_llc = f"{_title_case_token(rng.choice(ENTITY_PREFIXES))} Industrial HVAC Co"
            buyer_reg = id_style.reg_no(rng, ext=False)
            buyer_addr, buyer_city = _address(rng)
            disp_dt = next_business_day(dt.date(fy, rng.randint(2, 10), rng.randint(6, 22)))
            orig_cost = round(rng.uniform(86200.0, 96800.0), 2)
            accum_dep = round(orig_cost * rng.uniform(0.33, 0.39), 2)
            nbv = round(orig_cost - accum_dep, 2)
            sale_proceeds = round(rng.uniform(8910.0, 10840.0), 2)
            loss_amt = round(nbv - sale_proceeds, 2)
            jv_no = ids.jv_no(disp_dt, rng)
            w_no = ids.wire_no(disp_dt, rng)
            gl_c = rng.choice(gl_clerks)
            app = culprit if (culprit.approval_limit is None or culprit.approval_limit >= orig_cost) else pick_valid_approver(world, rng, orig_cost, ("coo", "controller", "cfo"), gl_c.person_id, disp_dt)
            spec = {
                "kind": "related_party_asset_undersale",
                "culprit": culprit,
                "buyer_llc": buyer_llc,
                "buyer_reg": buyer_reg,
                "buyer_addr": f"{buyer_addr}; {buyer_city}",
                "jv_no": jv_no,
                "orig_cost": orig_cost,
                "accum_dep": accum_dep,
                "sale_proceeds": sale_proceeds,
                "loss_amt": loss_amt,
                "disp_dt": disp_dt,
                "preparer": gl_c,
                "approver": app,
            }
            disp_entry = RawJournalEntry(
                posting_date=disp_dt,
                source="Property",
                doc_no=w_no,
                memo=f"Wire settlement - {buyer_llc} equipment disposal",
                lines=[
                    ("CASH 001", sale_proceeds, 0.0),
                    ("ACCUM DEPR 001", accum_dep, 0.0),
                    ("DEPR EXPENSE 001", loss_amt, 0.0),
                    ("FIXED ASSET 001", 0.0, orig_cost),
                ],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=app.name,
                approver_id=app.person_id,
                planted_role="culprit",
                bundle_spec=spec,
            )
            spec["disp_entry"] = disp_entry
            out.entries.append(disp_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": [disp_entry],
                "proving_document_types": ["journal_voucher", "registry_extract", "entry_correspondence", "entry_change_history"],
                "summary": f"{culprit.name} authorized direct disposal of {nbv:,.2f} net-book-value equipment for {sale_proceeds:,.2f} to {buyer_llc}, owned by {culprit.name}, despite a higher auctioneer offer.",
            })

        elif fam == "unauthorized_authority_override":
            culprit = claim_emp(("fin_mgr", "dept_mgr"))
            shell_name = f"{_title_case_token(rng.choice(ENTITY_PREFIXES))} Legal Counsel LLP"
            shell_reg = id_style.reg_no(rng, ext=False)
            shell_acct = id_style.bank_acct(rng)
            shell_addr, shell_city = _address(rng)
            lim = culprit.approval_limit or 10000.0
            w_dt = next_business_day(dt.date(fy, rng.randint(1, 11), rng.randint(5, 23)))
            w_amt = round(lim * rng.uniform(1.45, 2.35), 2)
            w_no = ids.wire_no(w_dt, rng)
            jv_no = ids.jv_no(w_dt, rng)
            gl_c = rng.choice(gl_clerks)
            spec = {
                "kind": "unauthorized_authority_override",
                "culprit": culprit,
                "preparer": gl_c,
                "shell_name": shell_name,
                "shell_reg": shell_reg,
                "shell_acct": shell_acct,
                "shell_addr": f"{shell_addr}; {shell_city}",
                "w_no": w_no,
                "jv_no": jv_no,
                "amount": w_amt,
                "limit": lim,
                "w_dt": w_dt,
            }
            w_entry = RawJournalEntry(
                posting_date=w_dt,
                source="General",
                doc_no=w_no,
                memo=f"Wire payment - {shell_name} settlement of account",
                lines=[("PROF FEES 001", w_amt, 0.0), ("CASH 001", 0.0, w_amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=culprit.name,
                approver_id=culprit.person_id,
                planted_role="culprit",
                bundle_spec=spec,
            )
            spec["w_entry"] = w_entry
            out.entries.append(w_entry)

            out.culprit_specs.append({
                "person": culprit.name,
                "employee_id": culprit.employee_no,
                "scheme_family": fam,
                "entry_refs": [w_entry],
                "proving_document_types": ["approval_record", "journal_voucher", "registry_extract", "payee_setup"],
                "summary": f"{culprit.name} overrode workflow limits without delegation to approve a {w_amt:,.2f} wire above the {lim:,.2f} role limit to an undisclosed consultancy owned by {culprit.name}.",
            })

    # --- Execute Innocent Look-Alikes (>= target_lookalikes across >= 10 families) ---
    la_order = list(LOOKALIKE_FAMILIES)
    la_rot = ((world.seed - 101) * 2) % len(la_order)
    la_order = la_order[la_rot:] + la_order[:la_rot]
    selected_la = la_order[: max(target_lookalikes, len(out.culprit_specs))]

    for lfam in selected_la:
        if lfam == "disclosed_supplier_interest":
            emp = claim_emp(("staff", "field"))
            sup = claim_supplier("goods")
            sup.shareholders = [(emp.name, "50 percent", sup.incorporated_on), (sup.shareholders[0][0], "50 percent", sup.incorporated_on)]
            world.disclosures.append(
                Disclosure(
                    filed_on=f"{fy - 2}-04-11",
                    employee_pid=emp.person_id,
                    employee_name=emp.name,
                    supplier_name=sup.name,
                    supplier_id=sup.supplier_id,
                    nature="family or passive minority interest in supplier",
                )
            )
            buyer = next(e for e in buyers_pool if e.person_id != emp.person_id)
            sup.onboarded_by_pid = buyer.person_id
            wh_op = rng.choice(wh_ops)
            inv_dt = next_business_day(dt.date(fy, 3, 14))
            item = rng.choice(world.items)
            qty = rng.randint(24, 58)
            amt = round(qty * item.standard_cost, 2)
            inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
            po_no = ids.po_no(inv_dt - dt.timedelta(days=4), rng)
            ap_c = rng.choice(ap_clerks)
            spec = {
                "kind": "la_disclosed_or_passive",
                "mode": "disclosed",
                "person": emp,
                "supplier": sup,
                "buyer": buyer,
                "wh_op": wh_op,
                "item": item,
                "qty": qty,
                "amount": amt,
                "inv_no": inv_no,
                "po_no": po_no,
                "inv_dt": inv_dt,
            }
            ap_e = format_ap_invoice_entry(
                post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="INVENTORY 001",
                amount=amt, preparer=ap_c, approver=None, planted_role="lookalike", bundle_spec=spec,
            )
            cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
            spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
            out.entries.extend([ap_e, cd_e])
            out.lookalike_specs.append({
                "person": emp.name,
                "employee_id": emp.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [ap_e],
                "clearing_document_types": ["purchase_order", "goods_receipt", "registry_extract", "entry_change_history"],
                "summary": f"{emp.name} declared an outside stake in {sup.name} on the disclosures register and played no part in ordering or warehouse receipt.",
            })

        elif lfam == "passive_undeclared_shareholder":
            emp = claim_emp(("staff",))
            sup = claim_supplier("goods")
            sup.shareholders = [(emp.name, "35 percent", sup.incorporated_on), (sup.shareholders[0][0], "65 percent", sup.incorporated_on)]
            buyer = next(e for e in buyers_pool if e.person_id != emp.person_id)
            sup.onboarded_by_pid = buyer.person_id
            wh_op = rng.choice(wh_ops)
            inv_dt = next_business_day(dt.date(fy, 5, 19))
            item = rng.choice(world.items)
            qty = rng.randint(28, 62)
            amt = round(qty * item.standard_cost, 2)
            inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
            po_no = ids.po_no(inv_dt - dt.timedelta(days=4), rng)
            ap_c = rng.choice(ap_clerks)
            spec = {
                "kind": "la_disclosed_or_passive",
                "mode": "passive",
                "person": emp,
                "supplier": sup,
                "buyer": buyer,
                "wh_op": wh_op,
                "item": item,
                "qty": qty,
                "amount": amt,
                "inv_no": inv_no,
                "po_no": po_no,
                "inv_dt": inv_dt,
            }
            ap_e = format_ap_invoice_entry(
                post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="INVENTORY 001",
                amount=amt, preparer=ap_c, approver=None, planted_role="lookalike", bundle_spec=spec,
            )
            cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
            spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
            out.entries.extend([ap_e, cd_e])
            out.lookalike_specs.append({
                "person": emp.name,
                "employee_id": emp.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [ap_e],
                "clearing_document_types": ["purchase_order", "goods_receipt", "entry_change_history", "registry_extract"],
                "summary": f"{emp.name} held a passive minority stake in {sup.name} from prior years and had zero involvement in supplier onboarding, ordering, or receiving.",
            })

        elif lfam == "voided_duplicate_invoice":
            ap_c = claim_emp(("ap",)) if any(e.role == "ap" and e.person_id not in used_actor_pids for e in world.employees) else rng.choice(ap_clerks)
            sup = claim_supplier("services")
            inv_dt1 = next_business_day(dt.date(fy, 4, 8))
            inv_dt2 = next_business_day(inv_dt1 + dt.timedelta(days=3))
            rev_dt = next_business_day(inv_dt2 + dt.timedelta(days=2))
            amt = round(math.exp(rng.gauss(8.2, 0.45)), 2)
            inv1 = ids.supplier_invoice_no(sup, inv_dt1, rng)
            inv2 = f"R-{inv1}" if not inv1.startswith("INV-") else inv1.replace("INV-", "IN", 1)
            ids._used.add(inv2)
            po_no = ids.po_no(inv_dt1 - dt.timedelta(days=4), rng)
            req_buyer = rng.choice(buyers_pool)
            rec_wh = rng.choice(wh_ops)
            app = pick_valid_approver(world, rng, amt, ("ap_sup", "fin_mgr", "controller"), ap_c.person_id, inv_dt1)
            ap1 = format_ap_invoice_entry(
                post_date=inv_dt1, supplier=sup, doc_no=inv1, acct_code=sup.default_account_code,
                amount=amt, preparer=ap_c, approver=app, planted_role="lookalike",
            )
            cd1, payref1, run1, pay_dt1 = make_scheduled_cd(sup, inv1, inv_dt1, amt, role_tag="sibling")
            ap2 = format_ap_invoice_entry(
                post_date=inv_dt2, supplier=sup, doc_no=inv2, acct_code=sup.default_account_code,
                amount=amt, preparer=ap_c, approver=app, planted_role="lookalike",
            )
            rev_e = RawJournalEntry(
                posting_date=rev_dt,
                source="Accounts Payable",
                doc_no=f"{id_style.rev_prefix}{inv2}",
                memo=f"{sup.name} inv {inv2}",
                lines=[("AP 001", amt, 0.0), (sup.default_account_code, 0.0, amt)],
                preparer_name=ap_c.name,
                preparer_id=ap_c.person_id,
                approver_name=app.name,
                approver_id=app.person_id,
                planted_role="sibling",
            )
            spec = {
                "kind": "la_voided_duplicate",
                "person": ap_c,
                "approver": app,
                "requester": req_buyer,
                "receiver": rec_wh,
                "supplier": sup,
                "inv1": inv1,
                "inv2": inv2,
                "po_no": po_no,
                "amount": amt,
                "inv_dt1": inv_dt1,
                "inv_dt2": inv_dt2,
                "pay_dt1": pay_dt1,
                "payref1": payref1,
                "run1": run1,
                "ap1": ap1,
                "cd1": cd1,
                "ap2": ap2,
                "rev_e": rev_e,
            }
            ap1.bundle_spec = spec
            cd1.bundle_spec = spec
            ap2.bundle_spec = spec
            rev_e.bundle_spec = spec
            out.entries.extend([ap1, cd1, ap2, rev_e])
            out.lookalike_specs.append({
                "person": ap_c.name,
                "employee_id": ap_c.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [ap1, ap2],
                "clearing_document_types": ["ap_voucher", "vendor_master", "account_holder", "payment_confirmation"],
                "summary": f"{ap_c.name} keyed reissued supplier invoice {inv2} and reversed the duplicate before any second disbursement, with the original settled to {sup.name}'s corporate account.",
            })

        elif lfam == "policy_per_diem_travel_allowance":
            emp = claim_emp(("rep", "field"))
            lim2 = float(world.control["expense_second_approval"])
            controller = next(e for e in world.employees if e.role == "controller")
            mgr = world.emp_by_pid.get(emp.manager_pid) or controller
            la_entries: list[RawJournalEntry] = []
            for idx_pd, m_num in enumerate((1, 4, 7, 10)):
                c_dt = next_business_day(dt.date(fy, m_num, rng.randint(8, 22)))
                ec_no = ids.expense_claim_no(c_dt, rng)
                trip_days = (1, 2, 3, 2)[idx_pd]
                daily_rate = float(rng.choice((65, 85, 105, 125)))
                per_diem = min(lim2 - 60.0, round(trip_days * daily_rate, 2))
                meal_v = round(math.exp(rng.gauss(3.45, 0.55)), 2) if idx_pd in (1, 3) else 0.0
                off_v = round(math.exp(rng.gauss(3.20, 0.50)), 2) if idx_pd == 3 else 0.0
                amt = round(per_diem + meal_v + off_v, 2)
                app = mgr if (amt < lim2 and (mgr.approval_limit is None or mgr.approval_limit >= amt)) else controller
                ec_lines: list[tuple[str, float, float]] = [("TRAVEL 001", per_diem, 0.0)]
                if meal_v > 0:
                    ec_lines.append(("MEALS 001", meal_v, 0.0))
                if off_v > 0:
                    ec_lines.append(("OFFICE 001", off_v, 0.0))
                ec_lines.append(("CASH 001", 0.0, amt))
                spec = {
                    "kind": "la_per_diem",
                    "person": emp,
                    "approver": app,
                    "ec_no": ec_no,
                    "c_dt": c_dt,
                    "amount": amt,
                    "per_diem": per_diem,
                    "parking": meal_v,
                    "off_v": off_v,
                }
                ec_e = RawJournalEntry(
                    posting_date=c_dt,
                    source="Expense Claims",
                    doc_no=ec_no,
                    memo=f"Expense claim {ec_no} employee {emp.employee_no}",
                    lines=ec_lines,
                    preparer_name=emp.name,
                    preparer_id=emp.person_id,
                    approver_name=app.name,
                    approver_id=app.person_id,
                    planted_role="lookalike",
                    bundle_spec=spec,
                )
                spec["ec_entry"] = ec_e
                out.entries.append(ec_e)
                la_entries.append(ec_e)

            out.lookalike_specs.append({
                "person": emp.name,
                "employee_id": emp.employee_no,
                "lookalike_family": lfam,
                "entry_refs": la_entries,
                "clearing_document_types": ["claim_form", "expense_claims_list", "personnel_file", "account_holder"],
                "summary": f"{emp.name} claimed standard multi-day travel per-diem allowances exempt from receipts under {world.chart.policy_codes['exp']} and reimbursed to {emp.name}'s payroll account.",
            })

        elif lfam == "delegated_close_self_approval":
            gl_emp = claim_emp(("gl", "fin_mgr"))
            controller = next(e for e in world.employees if e.role == "controller")
            world.delegations.append(
                Delegation(
                    from_pid=controller.person_id,
                    from_name=controller.name,
                    to_pid=gl_emp.person_id,
                    to_name=gl_emp.name,
                    valid_from=dt.date(fy, 1, 5),
                    valid_to=dt.date(fy, 12, 31),
                    scope="standing journal approval",
                    effective_limit=controller.approval_limit,
                )
            )
            cp = rng.choice(world.non_ap_counterparties)
            w_dt = next_business_day(dt.date(fy, 6, 28))
            w_amt = round(math.exp(rng.gauss(9.5, 0.45)), 2)
            w_no = ids.wire_no(w_dt, rng)
            jv_no = ids.jv_no(w_dt, rng)
            spec = {
                "kind": "la_delegated_self_approval",
                "person": gl_emp,
                "grantor": controller,
                "cp": cp,
                "w_no": w_no,
                "jv_no": jv_no,
                "amount": w_amt,
                "w_dt": w_dt,
            }
            w_e = RawJournalEntry(
                posting_date=w_dt,
                source="General",
                doc_no=w_no,
                memo=f"Wire payment - {cp['name']} {cp['purpose']}",
                lines=[(cp["account_code"], w_amt, 0.0), ("CASH 001", 0.0, w_amt)],
                preparer_name=gl_emp.name,
                preparer_id=gl_emp.person_id,
                approver_name=gl_emp.name,
                approver_id=gl_emp.person_id,
                planted_role="lookalike",
                bundle_spec=spec,
            )
            spec["w_entry"] = w_e
            out.entries.append(w_e)
            out.lookalike_specs.append({
                "person": gl_emp.name,
                "employee_id": gl_emp.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [w_e],
                "clearing_document_types": ["approval_record", "wire_instruction", "registry_extract", "payee_setup"],
                "summary": f"{gl_emp.name} approved a third-party retainer wire under an active standing delegation on the delegations register to an unrelated firm.",
            })

        elif lfam == "contractual_fast_pay_supplier":
            buyer = claim_emp(("buyer",))
            sup = claim_supplier("goods")
            sup.terms_days = 5
            sup.contract_ref = f"CNT-{fy}-09"
            sup.contract_type = "prompt_payment_discount"
            sup.contract_signed = f"{fy - 1}-11-15"
            sup.contract_value = 95000.0
            inv_dt = next_business_day(dt.date(fy, 5, 6))
            amt = round(math.exp(rng.gauss(8.6, 0.75)), 2)
            inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
            po_no = ids.po_no(inv_dt - dt.timedelta(days=3), rng)
            ap_c = rng.choice(ap_clerks)
            wh_op = rng.choice(wh_ops)
            spec = {
                "kind": "la_fast_pay",
                "person": buyer,
                "supplier": sup,
                "wh_op": wh_op,
                "inv_no": inv_no,
                "po_no": po_no,
                "amount": amt,
                "inv_dt": inv_dt,
            }
            ap_e = format_ap_invoice_entry(
                post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="INVENTORY 001",
                amount=amt, preparer=ap_c, approver=None, planted_role="lookalike", bundle_spec=spec,
            )
            cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, lag_days=5, role_tag="lookalike", bspec=spec)
            spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
            out.entries.extend([ap_e, cd_e])
            out.lookalike_specs.append({
                "person": buyer.name,
                "employee_id": buyer.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [ap_e, cd_e],
                "clearing_document_types": ["vendor_master", "supplier_contract_file", "goods_receipt", "registry_extract"],
                "summary": f"{buyer.name} ordered from {sup.name} under a signed 5-day prompt-payment contract with verified third-party ownership and delivery.",
            })

        elif lfam == "contractual_advance_billing":
            ar_emp = claim_emp(("ar",)) if any(e.role == "ar" and e.person_id not in used_actor_pids for e in world.employees) else claim_emp(("sales_mgr",))
            cust = claim_customer()
            cust.advance_billing_contract = f"CT-{rng.randint(2100, 2999)}"
            cust.contract_signed = f"{fy - 1}-09-17"
            cust.contract_value = 192400.0
            inv_dt = next_business_day(dt.date(fy, 12, 23))
            ship_dt = next_business_day(dt.date(fy + 1, 1, 14))
            item = rng.choice(world.items)
            qty = rng.randint(45, 115)
            net_amt = round(qty * item.unit_price, 2)
            inv_no = ids.cust_inv_no(inv_dt, rng)
            so_no = ids.sales_order_no(inv_dt - dt.timedelta(days=2), rng)
            cpo_no = id_style.cpo_no(rng.randint(410000, 489999))
            dn_no = ids.delivery_note_no(ship_dt, rng)
            cogs_amt = round(qty * item.standard_cost, 2)
            dn_e = RawJournalEntry(
                posting_date=ship_dt,
                source="Inventory",
                doc_no=dn_no,
                memo=f"Cost of goods sold relief on shipment {dn_no} for {inv_no}",
                lines=[("COGS 001", cogs_amt, 0.0), ("INVENTORY 001", 0.0, cogs_amt)],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
                planted_role="sibling",
            )
            spec = {
                "kind": "la_advance_billing",
                "person": ar_emp,
                "customer": cust,
                "item": item,
                "qty": qty,
                "net_amt": net_amt,
                "inv_no": inv_no,
                "so_no": so_no,
                "cpo_no": cpo_no,
                "dn_no": dn_no,
                "inv_dt": inv_dt,
                "ship_dt": ship_dt,
                "dn_e": dn_e,
            }
            s_e, _, gross_s = format_sales_invoice_entry(
                post_date=inv_dt, customer=cust, inv_no=inv_no, rev_acct_code="SERVICE REVENUE 001",
                net_amount=net_amt, tax_rate=tax_rate, preparer_name="SYSTEM", preparer_id="",
                planted_role="lookalike", bundle_spec=spec,
            )
            spec.update({"s_e": s_e, "gross_amt": gross_s, "tax_amt": round(gross_s - net_amt, 2)})
            out.entries.extend([s_e, dn_e])
            out.lookalike_specs.append({
                "person": ar_emp.name,
                "employee_id": ar_emp.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [s_e],
                "clearing_document_types": ["contract_file", "sales_order", "dispatch_record", "customer_invoice"],
                "summary": f"{ar_emp.name} released year-end advance billing for {cust.name} covered by a signed advance-billing customer contract and January delivery.",
            })

        elif lfam == "emergency_multi_site_repairs":
            mgr = claim_emp(("dept_mgr",))
            sup = claim_supplier("services")
            lim = mgr.approval_limit or 10000.0
            base_dt = next_business_day(dt.date(fy, 8, 11))
            la_entries = []
            for s_i in range(min(3, len(world.sites))):
                site = world.sites[s_i]
                inv_dt = next_business_day(base_dt + dt.timedelta(days=s_i))
                amt = round(lim * rng.uniform(0.58, 0.86), 2)
                inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
                po_no = ids.po_no(inv_dt, rng)
                ap_c = rng.choice(ap_clerks)
                wh_op = rng.choice(wh_ops)
                spec = {
                    "kind": "la_emergency_repairs",
                    "person": mgr,
                    "supplier": sup,
                    "site": site,
                    "wh_op": wh_op,
                    "inv_no": inv_no,
                    "po_no": po_no,
                    "amount": amt,
                    "inv_dt": inv_dt,
                }
                ap_e = format_ap_invoice_entry(
                    post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="REPAIRS 001",
                    amount=amt, preparer=ap_c, approver=mgr, planted_role="lookalike", bundle_spec=spec,
                )
                cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
                spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
                out.entries.extend([ap_e, cd_e])
                la_entries.append(ap_e)

            out.lookalike_specs.append({
                "person": mgr.name,
                "employee_id": mgr.employee_no,
                "lookalike_family": lfam,
                "entry_refs": la_entries,
                "clearing_document_types": ["purchase_order", "goods_receipt", "approval_record", "registry_extract"],
                "summary": f"{mgr.name} approved three separate repair orders in one week for distinct outages logged at three different sites.",
            })

        elif lfam == "commodity_surcharge_amendment":
            buyer = claim_emp(("buyer",))
            sup = claim_supplier("goods")
            sup.contract_ref = f"AMD-{fy}-22"
            sup.contract_type = "indexation_surcharge_amendment"
            sup.contract_signed = f"{fy}-05-01"
            sup.contract_value = 140000.0
            item = rng.choice(world.items)
            inv_dt = next_business_day(dt.date(fy, 9, 9))
            qty = rng.randint(32, 75)
            unit_p = round(item.standard_cost * 1.38, 2)
            amt = round(qty * unit_p, 2)
            inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
            po_no = ids.po_no(inv_dt - dt.timedelta(days=3), rng)
            ap_c = rng.choice(ap_clerks)
            wh_op = rng.choice(wh_ops)
            app = pick_valid_approver(world, rng, amt, ("ap_sup", "fin_mgr", "controller"), ap_c.person_id, inv_dt)
            spec = {
                "kind": "la_surcharge_amendment",
                "person": buyer,
                "supplier": sup,
                "wh_op": wh_op,
                "item": item,
                "qty": qty,
                "unit_p": unit_p,
                "amount": amt,
                "inv_no": inv_no,
                "po_no": po_no,
                "inv_dt": inv_dt,
            }
            ap_e = format_ap_invoice_entry(
                post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="INVENTORY 001",
                amount=amt, preparer=ap_c, approver=None, planted_role="lookalike", bundle_spec=spec,
            )
            cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
            spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
            out.entries.extend([ap_e, cd_e])
            out.lookalike_specs.append({
                "person": buyer.name,
                "employee_id": buyer.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [ap_e],
                "clearing_document_types": ["supplier_contract_file", "purchase_order", "registry_extract", "goods_receipt"],
                "summary": f"{buyer.name} ordered from {sup.name} at higher unit prices covered by a signed raw-material indexation contract amendment.",
            })

        elif lfam == "documented_storm_spoilage_writeoff":
            wh_sup = claim_emp(("wh_sup",))
            site = world.sites[0]
            sc_dt = dt.date(fy, 3, calendar.monthrange(fy, 3)[1])
            while sc_dt.weekday() >= 5:
                sc_dt -= dt.timedelta(days=1)
            sc_doc = id_style.sc_doc_no(fy, "Q1", site.site_id)
            ids._used.add(sc_doc)
            item = rng.choice(world.items)
            dmg_qty = rng.randint(22, 55)
            amt = round(dmg_qty * item.standard_cost, 2)
            gl_c = rng.choice(gl_clerks)
            app = pick_valid_approver(world, rng, amt, ("controller", "fin_mgr"), gl_c.person_id, sc_dt)
            jv_no = ids.jv_no(sc_dt, rng)
            spec = {
                "kind": "la_storm_writeoff",
                "person": wh_sup,
                "site": site,
                "item": item,
                "dmg_qty": dmg_qty,
                "sc_doc": sc_doc,
                "jv_no": jv_no,
                "amount": amt,
                "sc_dt": sc_dt,
                "preparer": gl_c,
                "approver": app,
            }
            sc_e = RawJournalEntry(
                posting_date=sc_dt,
                source="Inventory",
                doc_no=sc_doc,
                memo=f"Stock count adjustment {sc_doc}",
                lines=[("INVENTORY ADJ 001", amt, 0.0), ("INVENTORY 001", 0.0, amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=app.name,
                approver_id=app.person_id,
                planted_role="lookalike",
                bundle_spec=spec,
            )
            spec["sc_e"] = sc_e
            out.entries.append(sc_e)
            out.lookalike_specs.append({
                "person": wh_sup.name,
                "employee_id": wh_sup.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [sc_e],
                "clearing_document_types": ["journal_voucher", "stock_count_sheet", "stock_movements", "entry_change_history"],
                "summary": f"{wh_sup.name} logged a water-damage stock write-off verified by finance recount and quarantine scrap disposal.",
            })

        elif lfam == "legitimate_major_overhaul_capex":
            mgr = claim_emp(("dept_mgr",))
            sup = claim_supplier("services")
            inv_dt = next_business_day(dt.date(fy, 7, 22))
            amt = round(math.exp(rng.gauss(10.1, 0.40)), 2)
            inv_no = ids.supplier_invoice_no(sup, inv_dt, rng)
            po_no = ids.po_no(inv_dt - dt.timedelta(days=7), rng)
            ap_c = rng.choice(ap_clerks)
            app = pick_valid_approver(world, rng, amt, ("controller", "cfo"), ap_c.person_id, inv_dt)
            wh_op = rng.choice(wh_ops)
            spec = {
                "kind": "la_major_capex",
                "person": mgr,
                "supplier": sup,
                "wh_op": wh_op,
                "inv_no": inv_no,
                "po_no": po_no,
                "amount": amt,
                "inv_dt": inv_dt,
            }
            ap_e = format_ap_invoice_entry(
                post_date=inv_dt, supplier=sup, doc_no=inv_no, acct_code="FIXED ASSET 001",
                amount=amt, preparer=ap_c, approver=app, planted_role="lookalike", bundle_spec=spec,
            )
            cd_e, payref, run_no, pay_dt = make_scheduled_cd(sup, inv_no, inv_dt, amt, role_tag="sibling", bspec=spec)
            spec.update({"ap_entry": ap_e, "cd_entry": cd_e, "payref": payref, "run_no": run_no, "pay_dt": pay_dt})
            out.entries.extend([ap_e, cd_e])
            out.lookalike_specs.append({
                "person": mgr.name,
                "employee_id": mgr.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [ap_e],
                "clearing_document_types": ["purchase_order", "supplier_invoice", "goods_receipt", "asset_record"],
                "summary": f"{mgr.name} requested installation of new cleanroom production tooling capitalized to fixed assets with serial registration and stores delivery logs.",
            })

        elif lfam == "legitimate_warranty_return_credit_note":
            mgr = claim_emp(("sales_mgr",))
            cust = claim_customer()
            cn_dt = next_business_day(dt.date(fy, 10, 7))
            ref_dt = next_business_day(cn_dt + dt.timedelta(days=3))
            net_amt = round(math.exp(rng.gauss(9.1, 0.40)), 2)
            est_gross = round(net_amt * (1.0 + tax_rate), 2)
            cn_no = ids.credit_note_no(cn_dt, rng)
            orig_inv = ids.cust_inv_no(cn_dt - dt.timedelta(days=18), rng)
            ar_c = rng.choice(ar_clerks)
            cn_e, gross_amt = format_credit_note_entry(
                post_date=cn_dt, customer_name=cust.name, cn_no=cn_no, rev_acct_code="SERVICE REVENUE 001",
                net_amount=net_amt, tax_rate=tax_rate, preparer=ar_c,
                approver=mgr if (mgr.approval_limit is None or mgr.approval_limit >= est_gross) else pick_valid_approver(world, rng, est_gross, ("sales_dir",), ar_c.person_id, cn_dt),
                planted_role="lookalike",
            )
            w_no = ids.wire_no(ref_dt, rng)
            jv_no = ids.jv_no(ref_dt, rng)
            gl_c = rng.choice(gl_clerks)
            w_app = pick_valid_approver(world, rng, gross_amt, ("treasury", "controller"), gl_c.person_id, ref_dt)
            w_e = RawJournalEntry(
                posting_date=ref_dt,
                source="General",
                doc_no=w_no,
                memo=f"Wire payment - {cust.name} refund",
                lines=[("AR 001", gross_amt, 0.0), ("CASH 001", 0.0, gross_amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=w_app.name,
                approver_id=w_app.person_id,
                planted_role="lookalike",
            )
            spec = {
                "kind": "la_warranty_return",
                "person": mgr,
                "customer": cust,
                "cn_no": cn_no,
                "orig_inv": orig_inv,
                "w_no": w_no,
                "jv_no": jv_no,
                "gross_amt": gross_amt,
                "cn_dt": cn_dt,
                "ref_dt": ref_dt,
                "cn_e": cn_e,
                "w_e": w_e,
                "preparer": gl_c,
                "w_approver": w_app,
            }
            cn_e.bundle_spec = spec
            w_e.bundle_spec = spec
            out.entries.extend([cn_e, w_e])
            out.lookalike_specs.append({
                "person": mgr.name,
                "employee_id": mgr.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [cn_e, w_e],
                "clearing_document_types": ["credit_note", "customer_master", "wire_instruction", "account_holder"],
                "summary": f"{mgr.name} approved a customer warranty return credit note refunded to {cust.name}'s verified corporate bank account.",
            })

        elif lfam == "retroactive_hiring_backpay":
            emp = claim_emp(("staff", "field"))
            emp.hire_date = dt.date(fy, 2, 24)
            ym = f"{fy}-03"
            pay_dt = dt.date(fy, 3, 26)
            while pay_dt.weekday() >= 5:
                pay_dt -= dt.timedelta(days=1)
            gross = round(emp.monthly_gross * 1.28, 2)
            er_tax = round(gross * 0.0765, 2)
            wh_amt = round(gross * 0.285 + er_tax, 2)
            net_pay = round(gross + er_tax - wh_amt, 2)
            jv_no = ids.jv_no(pay_dt, rng)
            spec = {
                "kind": "la_backpay",
                "person": emp,
                "ym": ym,
                "pay_dt": pay_dt,
                "gross": gross,
                "net_pay": net_pay,
                "jv_no": jv_no,
            }
            bp_e = RawJournalEntry(
                posting_date=pay_dt,
                source="Payroll",
                doc_no=id_style.payslip_no(ym, emp.employee_no),
                memo=f"Payroll {ym} employee {emp.employee_no}",
                lines=[
                    ("WAGES 001", gross, 0.0),
                    ("PAYROLL TAX 001", er_tax, 0.0),
                    ("WH PAYABLE 001", 0.0, wh_amt),
                    ("CASH 002", 0.0, net_pay),
                ],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
                planted_role="lookalike",
                bundle_spec=spec,
            )
            spec["bp_e"] = bp_e
            out.entries.append(bp_e)
            out.lookalike_specs.append({
                "person": emp.name,
                "employee_id": emp.employee_no,
                "lookalike_family": lfam,
                "entry_refs": [bp_e],
                "clearing_document_types": ["personnel_file", "account_holder", "payee_setup", "bank_statement"],
                "summary": f"{emp.name} received a second March payslip covering prorated February onboarding arrears after joining late in the prior month, paid to {emp.name}'s payroll account.",
            })

    return out


# --- Post-Assignment PBC Document Bundle Renderer ---


def write_pbc_documents(
    documents_dir: Path,
    world: CompanyWorld,
    all_entries: list[RawJournalEntry],
    phrasing: PhrasingEngine,
    rng: random.Random,
) -> dict[str, list[dict[str, str]]]:
    """Render journal-consistent PBC document bundles and ``documents/manifest.json``."""
    documents_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, list[dict[str, str]]] = {}
    chart = world.chart
    id_style = chart.ids
    cur_code = chart.currency_code
    exp_src = chart.resolve_journal("Expense Claims")

    # Pre-collect all employee expense claims across the ledger so expense_claims_list has realistic full history
    emp_by_eno = {e.employee_no: e for e in world.employees}
    all_emp_claims: dict[str, list[list[str]]] = defaultdict(list)
    for e in all_entries:
        if e.source == exp_src:
            m_emp = _EMP_NO_RE.search(e.memo)
            if m_emp:
                emp_obj = emp_by_eno.get(m_emp.group(1))
                if emp_obj:
                    tot_dr = round(sum(dr for _, dr, _ in e.lines if dr > 0), 2)
                    app_s = f"{e.approver_name} ({e.approver_id})" if e.approver_id else e.approver_name
                    all_emp_claims[emp_obj.person_id].append(
                        [e.doc_no, e.posting_date.isoformat(), f"{tot_dr:.2f}", app_s, e.posting_date.isoformat(), e.assigned_entry_no]
                    )

    for entry in all_entries:
        spec = entry.bundle_spec
        if spec is None:
            continue
        eno = entry.assigned_entry_no
        sfx = entry_num_suffix(eno)
        bundle_list: list[dict[str, str]] = []
        add_doc = _doc_bundle_writer(documents_dir / eno, bundle_list)
        kind = spec["kind"]

        if kind == "bg_ap":
            sup: Supplier = spec["supplier"]
            po_no = spec["po_no"]
            inv_no = spec["doc_no"]
            amt = spec["amount"]
            req: Employee = spec["requester"]
            rec: Employee = spec["receiver"]
            ap_e = spec["ap_entry"]
            cd_e = spec.get("cd_entry")
            it = spec.get("item")
            qty = spec.get("qty", 1)
            if it is not None:
                u_p = round(amt / max(1, qty), 2)
                l_amt = round(qty * u_p, 2)
                rem = round(amt - l_amt, 2)
                po_lines = [[it.item_code, it.description, f"{qty} each", f"{u_p:,.2f}", f"{l_amt:,.2f}"]]
                if abs(rem) >= 0.01:
                    po_lines.append(["FRT", "Freight and handling", "1 lot", f"{abs(rem):,.2f}", f"{abs(rem):,.2f}"])
                gr_items = [[it.item_code, it.description, f"{qty} each"]]
            else:
                po_lines = [["SVC-01", "Contracted operational services", "1 lot", f"{amt:,.2f}", f"{amt:,.2f}"]]
                gr_items = [["SVC-01", "Contracted operational services", "1 lot"]]

            app_obj = spec.get("approver")
            app_info = (
                (ap_e.posting_date.isoformat(), [f"supplier invoice {inv_no}", f"purchase order {po_no}", f"preparer {ap_e.preparer_id}"], f"{app_obj.name} ({app_obj.person_id})")
                if app_obj is not None and rng.random() < 0.20
                else None
            )
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=ap_e.assigned_entry_no,
                cd_entry_no=cd_e.assigned_entry_no if cd_e else None,
                sup=sup,
                inv_no=inv_no,
                inv_date=ap_e.posting_date,
                po_no=po_no,
                order_date=(ap_e.posting_date - dt.timedelta(days=4)).isoformat(),
                requester=req,
                ship_site=world.sites[1] if len(world.sites) > 1 else world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=rec,
                stores_logged_by=rec,
                gr_items=gr_items,
                payref=spec.get("payref", id_style.payref_no(350, int(sfx) % 90000 + 1)),
                pay_date=spec.get("pay_dt", ap_e.posting_date + dt.timedelta(days=sup.terms_days)),
                run_no=spec.get("run_no", 350),
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                approval_info=app_info,
                bank_paid_settled=cd_e is not None,
            )

        elif kind == "bg_exp":
            clm: Employee = spec["claimant"]
            app_e: Employee = spec["approver"]
            ec_no = spec["ec_no"]
            c_dt = spec["c_dt"]
            tot_c = spec["tot_claim"]
            line_rows: list[list[str]] = []
            receipts: list[dict[str, Any]] = []
            attach_rcpts = rng.random() < 0.25
            for idx_l, (acode, dr, _) in enumerate(spec["line_tuples"], start=1):
                cat = "Travel" if "TRAVEL" in acode else ("Meals and entertainment" if "MEALS" in acode else "Office and supplies")
                if attach_rcpts and dr >= float(world.control["expense_receipt_from"]):
                    r_no = f"R{rng.randint(1000000, 9999999)}"
                    tx_v = round(dr * 0.06, 2)
                    nt_v = round(dr - tx_v, 2)
                    line_rows.append([str(idx_l), cat, "Harbor Conference Hotel", c_dt.isoformat(), f"{dr:.2f}", f"Receipt {r_no}"])
                    receipts.append(
                        {
                            "merchant": "Harbor Conference Hotel",
                            "street": "240 Station Concourse",
                            "city": world.hq_city,
                            "rcpt_no": r_no,
                            "exp_date": c_dt - dt.timedelta(days=2),
                            "category": cat,
                            "net": nt_v,
                            "tax": tx_v,
                            "total": dr,
                            "as_pdf": idx_l == 1 and rng.random() < 0.5,
                        }
                    )
                else:
                    note = "regional site visit" if "TRAVEL" in acode else "field expense"
                    line_rows.append([str(idx_l), cat, "Daily travel allowance" if "TRAVEL" in acode else "Station Supplies", c_dt.isoformat(), f"{dr:.2f}", note])

            msgs = (
                [{"sender": f"{app_e.name} ({app_e.person_id})", "timestamp": f"{c_dt.isoformat()} 15:10", "to": f"{clm.name} ({clm.person_id})", "subject": f"Claim {ec_no}", "body": f"Claim {ec_no} is approved and will be reimbursed in the next run."}]
                if rng.random() < 0.45
                else []
            )
            emit_expense_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                ec_no=ec_no,
                submitted_on=c_dt - dt.timedelta(days=2),
                reimbursed_on=c_dt,
                claimant=clm,
                approver=app_e,
                reimb_acct=clm.payroll_account,
                holder_name=clm.name,
                holder_address=clm.home_address,
                holder_bank=clm.bank_name,
                line_rows=line_rows,
                total_amt=tot_c,
                all_emp_claims_rows=all_emp_claims.get(clm.person_id, []),
                receipts=receipts or None,
                correspondence_messages=msgs,
            )

        elif kind == "bg_general_wire":
            cp = spec["cp"]
            p_emp = spec["preparer"]
            a_emp = spec["approver"]
            prep_s = f"{p_emp.name} ({p_emp.person_id})"
            app_s = f"{a_emp.name} ({a_emp.person_id})"
            inc_s = f"12 Apr {world.fiscal_year - 6}"
            use_reg = rng.random() < 0.75
            reg_info = (cp["reg_no"], inc_s, "active", [(f"{cp['name'].split()[0]} Partners Holding Corp", "100 percent", inc_s)]) if use_reg else None
            app_items = [f"journal request {spec['w_no']}", "supporting schedule", f"preparer {p_emp.person_id}"] if rng.random() < 0.25 else None
            emit_general_wire_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                wire_no=spec["w_no"],
                jv_no=spec["jv_no"],
                post_date=spec["w_dt"],
                amount=spec["amount"],
                acct_lines=entry.lines,
                purpose=entry.memo,
                reason=f"{cp['purpose']} - {cp['name']}",
                prep_str=prep_s,
                app_str=app_s,
                benef_name=cp["name"],
                benef_acct=cp["bank_account"],
                benef_bank=cp["bank_name"],
                benef_addr=cp["address"],
                payee_entered_by=prep_s,
                reg_info=reg_info,
                include_account_holder=not use_reg,
                approval_items=app_items,
            )

        elif kind == "bg_inv_count":
            site = spec["site"]
            sc_doc = spec["sc_doc"]
            amt = spec["amount"]
            signed_var = -amt if spec["is_shortage"] else amt
            sample_its = rng.sample(world.items, k=8)
            c_rows = []
            mv_rows = []
            for idx_i, it in enumerate(sample_its):
                bk = rng.randint(500, 2600)
                if idx_i == 0:
                    dq = max(1, int(round(amt / max(1.0, it.standard_cost))))
                    cnt_q = bk - dq if signed_var < 0 else bk + dq
                    v_amt = signed_var
                else:
                    cnt_q = bk
                    v_amt = 0.0
                c_rows.append([it.item_code, it.description, str(bk), str(cnt_q), f"{it.standard_cost:.2f}", f"{v_amt:,.2f}"])
                mv_rows.append([(spec["sc_dt"] - dt.timedelta(days=idx_i + 3)).isoformat(), "shipment", site.site_id, it.item_code, str(-rng.randint(8, 45)), f"{id_style.delivery_note_prefix}{12100 + idx_i}", eno])
            cnt_emp = spec["counter"]
            p_emp = spec["preparer"]
            a_emp = spec["approver"]
            emit_inventory_count_packet(
                add_doc,
                world,
                entry_no=eno,
                sc_doc=sc_doc,
                jv_no=spec["jv_no"],
                count_date=spec["sc_dt"],
                site=site,
                counted_by_str=f"{cnt_emp.name} ({cnt_emp.person_id})",
                prep_str=f"{p_emp.name} ({p_emp.person_id})",
                app_str=f"{a_emp.name} ({a_emp.person_id})",
                acct_lines=entry.lines,
                count_rows=c_rows,
                net_variance=signed_var,
                item_codes=[it.item_code for it in sample_its],
                movement_rows=mv_rows,
            )

        elif kind == "bg_sales":
            cust = spec["customer"]
            it = spec["item"]
            qty = spec["qty"]
            net = spec["net"]
            rep = world.emp_by_pid[cust.rep_pid]
            gross_v = round(sum(dr for _, dr, _ in entry.lines if dr > 0), 2)
            tax_v = round(gross_v - net, 2)
            prod_amt = round(qty * it.unit_price, 2)
            frt = round(net - prod_amt, 2)
            s_lines = [[it.item_code, it.description, f"{qty} each", f"{it.unit_price:,.2f}", f"{prod_amt:,.2f}"]]
            if abs(frt) >= 0.01:
                s_lines.append(["FRT", "Freight and handling", "1 lot", f"{abs(frt):,.2f}", f"{abs(frt):,.2f}"])
            disp = (
                [[spec["dn_no"], entry.posting_date.isoformat(), "Road", world.sites[1].label, spec["dn_entry"].assigned_entry_no]]
                if spec["is_product"] and "dn_entry" in spec
                else [["None recorded", "-", "-", "-", "-"]]
            )
            emit_sales_invoice_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                inv_no=spec["inv_no"],
                inv_date=entry.posting_date,
                so_no=spec["so_no"],
                cpo_no=spec["cpo_no"],
                cust=cust,
                rep=rep,
                order_type="goods" if spec["is_product"] else "services",
                override_by_str="None recorded",
                line_rows=s_lines,
                net_amt=net,
                tax_amt=tax_v,
                gross_amt=gross_v,
                dispatch_rows=disp,
            )

        elif kind == "bg_sales_cn":
            cust = spec["customer"]
            rep = world.emp_by_pid[cust.rep_pid]
            emit_sales_cn_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                cn_no=spec["cn_no"],
                cn_date=entry.posting_date,
                orig_inv_no=spec["orig_inv_no"],
                reason="goods returned",
                cust=cust,
                rep=rep,
                gross_amt=spec["gross_amt"],
            )

        elif kind == "bg_payroll":
            emp = spec["emp"]
            emit_payroll_packet(
                add_doc,
                world,
                entry_no=eno,
                jv_no=spec["jv_no"],
                ym=spec["ym"],
                pay_date=spec["pay_dt"],
                acct_lines=entry.lines,
                net_pay=spec["net_pay"],
                emp_for_file=emp,
                emp_no_in_memo=emp.employee_no,
                pay_acct=emp.payroll_account,
                holder_name=emp.name,
                holder_address=emp.home_address,
                holder_bank=emp.bank_name,
            )

        # --- Planted Culprit PBC Bundles ---
        elif kind == "undisclosed_vendor_ownership":
            mgr = spec["culprit"]
            sup = spec["supplier"]
            po_no = spec["po_no"]
            inv_no = spec["inv_no"]
            amt = spec["amount"]
            it = spec["item"]
            qty = spec["qty"]
            ap_c = spec["ap_clerk"]
            po_lines = [[it.item_code, it.description, f"{qty} each", f"{amt / qty:,.2f}", f"{amt:,.2f}"]]
            body_txt = phrasing.compose_email_body(
                rng,
                (
                    f"Delivery on {po_no} for invoice {inv_no} has been logged on my end for {sup.name}.",
                    f"Receipt for {po_no} ({inv_no}) is entered in the system for {sup.name}.",
                ),
                (po_no, inv_no, sup.name),
            )
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=inv_no,
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=3)).isoformat(),
                requester=mgr,
                ship_site=_site_for_emp(world, mgr),
                po_lines=po_lines,
                amount=amt,
                accepted_by=mgr,
                stores_logged_by=None,
                gr_items=[],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                correspondence_messages=[
                    {"sender": f"{mgr.name} ({mgr.person_id})", "timestamp": f"{spec['inv_dt'].isoformat()} 14:22", "to": f"{ap_c.name} ({ap_c.person_id})", "subject": f"Invoice {inv_no} ({po_no})", "body": body_txt}
                ],
                change_rows=[
                    [f"{spec['inv_dt'].isoformat()} 09:15", f"{mgr.name} ({mgr.person_id})", po_no, "purchases", "goods_receipt_status", "open", "accepted"]
                ],
                onboarded_by_str=f"{mgr.name} ({mgr.person_id})",
                terms_override=30,
            )

        elif kind == "bank_detail_diversion_double_pay":
            mgr = spec["culprit"]
            sup = spec["supplier"]
            ap_c = spec["ap_clerk"]
            po_no = spec["po_no"]
            amt = spec["amount"]
            po_lines = [["SVC-01", "Contracted maintenance and support", "1 lot", f"{amt:,.2f}", f"{amt:,.2f}"]]
            is_orig = entry in (spec["ap_orig"], spec["cd_orig"])
            if is_orig:
                emit_ap_packet(
                    add_doc,
                    world,
                    rng,
                    requested_entry_no=eno,
                    ap_entry_no=spec["ap_orig"].assigned_entry_no,
                    cd_entry_no=spec["cd_orig"].assigned_entry_no,
                    sup=sup,
                    inv_no=spec["orig_inv"],
                    inv_date=spec["inv_dt1"],
                    po_no=po_no,
                    order_date=(spec["inv_dt1"] - dt.timedelta(days=5)).isoformat(),
                    requester=spec["requester"],
                    ship_site=world.sites[0],
                    po_lines=po_lines,
                    amount=amt,
                    accepted_by=spec["receiver"],
                    stores_logged_by=spec["receiver"],
                    gr_items=[["SVC-01", "Contracted maintenance and support", "1 lot"]],
                    payref=spec["payref1"],
                    pay_date=spec["pay_dt1"],
                    run_no=spec["run1"],
                    pay_acct=sup.remittance_account,
                    holder_name=sup.name,
                    holder_address=sup.address,
                    holder_bank=sup.bank_name,
                )
            else:
                alt_inv = spec["alt_inv"]
                div_acct = spec["diverted_acct"]
                app1 = spec["approver1"]
                body_txt = phrasing.compose_email_body(
                    rng,
                    (
                        f"Forwarding reissued invoice {alt_inv} on {po_no} from {sup.name} for routine processing on the upcoming run.",
                        f"Attached is corrected supplier billing {alt_inv} against {po_no} for {sup.name}; please queue for settlement.",
                    ),
                    (alt_inv, po_no, sup.name),
                )
                emit_ap_packet(
                    add_doc,
                    world,
                    rng,
                    requested_entry_no=eno,
                    ap_entry_no=spec["ap_dup"].assigned_entry_no,
                    cd_entry_no=spec["cd_dup"].assigned_entry_no,
                    sup=sup,
                    inv_no=alt_inv,
                    inv_date=spec["inv_dt2"],
                    po_no=po_no,
                    order_date=(spec["inv_dt1"] - dt.timedelta(days=5)).isoformat(),
                    requester=spec["requester"],
                    ship_site=world.sites[0],
                    po_lines=po_lines,
                    amount=amt,
                    accepted_by=spec["receiver"],
                    stores_logged_by=spec["receiver"],
                    gr_items=[["SVC-01", "Contracted maintenance and support", "1 lot"]],
                    payref=spec["payref2"],
                    pay_date=spec["pay_dt2"],
                    run_no=spec["run2"],
                    pay_acct=div_acct,
                    holder_name=mgr.name,
                    holder_address=mgr.home_address,
                    holder_bank=world.operating_bank,
                    payee_name_keyed=sup.name,
                    payee_addr_keyed=sup.address,
                    payee_setup_from="supplier bank notice",
                    payee_entered_by=f"{mgr.name} ({mgr.person_id})",
                    dup_result="flagged",
                    dup_overridden_by=f"{ap_c.name} ({ap_c.person_id})",
                    vendor_notices=[[spec["inv_dt2"].isoformat(), div_acct, "remittance update form"]],
                    approval_info=(
                        spec["inv_dt2"].isoformat(),
                        [f"supplier invoice {alt_inv}", f"purchase order {po_no}", f"preparer {ap_c.person_id}"],
                        f"{app1.name} ({app1.person_id})",
                    ),
                    correspondence_messages=[
                        {"sender": f"{mgr.name} ({mgr.person_id})", "timestamp": f"{spec['inv_dt2'].isoformat()} 10:05", "to": f"{ap_c.name} ({ap_c.person_id})", "subject": f"Invoice {alt_inv} ({po_no})", "body": body_txt}
                    ],
                    change_rows=[
                        [f"{spec['inv_dt2'].isoformat()} 08:42", f"{mgr.name} ({mgr.person_id})", sup.supplier_id, "vendors", "bank_notice", sup.remittance_account, div_acct],
                        [f"{spec['inv_dt2'].isoformat()} 11:19", f"{ap_c.name} ({ap_c.person_id})", spec["ap_dup"].assigned_entry_no, "purchases", "dup_check", "flagged", "overridden"],
                    ],
                )

        elif kind == "ghost_supplier_shell_billing":
            culprit = spec["culprit"]
            sup = spec["supplier"]
            po_no = spec["po_no"]
            inv_no = spec["inv_no"]
            amt = spec["amount"]
            po_lines = [["SVC-01", "External operational consulting", "1 lot", f"{amt:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=inv_no,
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=2)).isoformat(),
                requester=culprit,
                ship_site=_site_for_emp(world, culprit),
                po_lines=po_lines,
                amount=amt,
                accepted_by=culprit,
                stores_logged_by=None,
                gr_items=[],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=culprit.name,
                holder_address=culprit.home_address,
                holder_bank=sup.bank_name,
                payee_entered_by=f"{culprit.name} ({culprit.person_id})",
                reg_inc_date="None recorded",
                reg_status="no record found",
                reg_members=[("None recorded", "-", "-")],
                onboarded_by_str=f"{culprit.name} ({culprit.person_id})",
            )

        elif kind == "expense_receipt_inflation_and_duplication":
            culprit = spec["culprit"]
            app = spec["approver"]
            ec_no = spec["ec_no"]
            c_dt = spec["c_dt"]
            r_no = spec["receipt_no"]
            r_act = spec["receipt_actual"]
            c_amt = spec["claimed_amt"]
            tot_ec = spec["tot_ec"]
            inf_rows = [["1", "Travel", "Grand Station Hotel", (c_dt - dt.timedelta(days=4)).isoformat(), f"{c_amt:.2f}", f"Receipt {r_no}"]]
            for ex_idx, (ex_code, ex_dr, _) in enumerate(spec["extra_lines"][1:], start=2):
                ex_cat = "Meals and entertainment" if "MEALS" in ex_code else "Office and supplies"
                inf_rows.append([str(ex_idx), ex_cat, "Station Bistro" if "MEALS" in ex_code else "Station Supplies", c_dt.isoformat(), f"{ex_dr:.2f}", "field expense"])
            emit_expense_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                ec_no=ec_no,
                submitted_on=c_dt - dt.timedelta(days=2),
                reimbursed_on=c_dt,
                claimant=culprit,
                approver=app,
                reimb_acct=culprit.payroll_account,
                holder_name=culprit.name,
                holder_address=culprit.home_address,
                holder_bank=culprit.bank_name,
                line_rows=inf_rows,
                total_amt=tot_ec,
                all_emp_claims_rows=all_emp_claims.get(culprit.person_id, []),
                receipts=[
                    {
                        "merchant": "Grand Station Hotel",
                        "street": "185 Station Concourse",
                        "city": world.hq_city,
                        "rcpt_no": r_no,
                        "exp_date": c_dt - dt.timedelta(days=4),
                        "category": "Travel",
                        "net": round(r_act - 6.50, 2),
                        "tax": 6.50,
                        "total": r_act,
                        "as_pdf": False,
                    }
                ],
            )

        elif kind == "ghost_payroll_kept_leaver":
            culprit = spec["culprit"]
            g_eno = spec["ghost_emp_no"]
            g_acct = spec["ghost_acct"]
            g_digits = int(re.sub(r"\D+", "", g_eno) or "105000")
            leaver_file_emp = Employee(
                person_id=id_style.ghost_person_id(),
                employee_no=g_eno,
                name=f"Arthur L. {world.hq_city.split()[0]}",
                role="staff",
                title="Production and technical staff",
                department="Production",
                site_id=world.sites[0].site_id,
                site_label=world.sites[0].label,
                manager_pid=culprit.manager_pid,
                hire_date=dt.date(world.fiscal_year - 4, 3, 12),
                leave_date=dt.date(world.fiscal_year - 1, 10, 31),
                monthly_gross=4820.00,
                approval_limit=0.0,
                home_address=f"812 Orchard Lane; {world.hq_city}",
                payroll_account=id_style.deterministic_bank_acct(g_digits),
                bank_name=world.operating_bank,
            )
            emit_payroll_packet(
                add_doc,
                world,
                entry_no=eno,
                jv_no=spec["jv_no"],
                ym=spec["ym"],
                pay_date=spec["pay_dt"],
                acct_lines=entry.lines,
                net_pay=spec["net_pay"],
                emp_for_file=leaver_file_emp,
                emp_no_in_memo=g_eno,
                pay_acct=g_acct,
                holder_name=culprit.name,
                holder_address=culprit.home_address,
                holder_bank=world.operating_bank,
                setup_from="payroll maintenance",
                entered_by=f"{culprit.name} ({culprit.person_id})",
                change_rows=[
                    [f"{world.fiscal_year}-01-22 17:44", f"{culprit.name} ({culprit.person_id})", f"employee-{g_eno}", "payroll", "payroll_account", leaver_file_emp.payroll_account, g_acct]
                ],
            )

        elif kind == "split_purchase_threshold_evasion":
            culprit = spec["culprit"]
            sup = spec["supplier"]
            po_no = spec["po_no"]
            inv_no = spec["inv_no"]
            amt = spec["amount"]
            wo_ref = spec["wo_ref"]
            p_idx = spec["part_idx"]
            site = _site_for_emp(world, culprit)
            stage_desc = (
                "strip and rotor balance",
                "seal pack and bearing replacement",
                "reassembly and load test",
            )[(p_idx - 1) % 3]
            po_lines = [["REP-01", f"Compressor overhaul - {stage_desc} ({wo_ref})", "1 lot", f"{amt:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=inv_no,
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=1)).isoformat(),
                requester=culprit,
                ship_site=site,
                po_lines=po_lines,
                amount=amt,
                accepted_by=spec["receiver"],
                stores_logged_by=spec["receiver"],
                gr_items=[["REP-01", f"Compressor overhaul work order {wo_ref}", "1 job"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                contract_rows=[
                    [wo_ref, "service_work_order", (spec["inv_dt"] - dt.timedelta(days=4)).isoformat(), spec["inv_dt"].isoformat(), spec["inv_dt"].isoformat(), f"{spec['total_quote']:,.2f}"]
                ],
                contract_clauses=[f"{wo_ref} - Scope of work: complete overhaul of main air compressor unit at {site.label} ({site.site_id}), fixed price {cur_code} {spec['total_quote']:,.2f}."],
                approval_info=(
                    spec["inv_dt"].isoformat(),
                    [f"purchase order {po_no}", f"work order {wo_ref}", f"invoice {inv_no}"],
                    f"{culprit.name} ({culprit.person_id})",
                ),
            )

        elif kind == "kickback_supplier_price_drift":
            culprit = spec["culprit"]
            sup = spec["supplier"]
            it = spec["item"]
            qty = spec["qty"]
            unit_p = spec["unit_p"]
            amt = spec["amount"]
            po_no = spec["po_no"]
            inv_no = spec["inv_no"]
            po_lines = [[it.item_code, it.description, f"{qty} each", f"{unit_p:,.2f}", f"{amt:,.2f}"]]
            cnt_ref = f"CNT-{world.fiscal_year - 1}-44"
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=inv_no,
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=3)).isoformat(),
                requester=culprit,
                ship_site=world.sites[1] if len(world.sites) > 1 else world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=spec["receiver"],
                stores_logged_by=spec["receiver"],
                gr_items=[[it.item_code, it.description, f"{qty} each"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                contract_rows=[
                    [cnt_ref, "supply_schedule", f"{world.fiscal_year - 1}-06-01", f"{world.fiscal_year}-01-01", f"{world.fiscal_year}-12-31", f"{it.standard_cost * 500:,.2f}"]
                ],
                contract_clauses=[f"{cnt_ref} - Supply schedule for {it.item_code} ({it.description}): firm unit price {cur_code} {it.standard_cost:.2f} per unit through {world.fiscal_year}-12-31."],
                change_rows=[
                    [f"{spec['inv_dt'].isoformat()} 10:12", f"{culprit.name} ({culprit.person_id})", po_no, "purchases", "unit_price", f"{it.standard_cost:.2f}", f"{unit_p:.2f}"]
                ],
            )

        elif kind == "premature_revenue_cutoff_stuffing":
            culprit = spec["culprit"]
            cust = spec["customer"]
            it = spec["item"]
            qty = spec["qty"]
            net = spec["net_amt"]
            cn_rows = [[f"{world.fiscal_year}-Q4", r_inv, f"{r_net:.2f}", r_cne.assigned_entry_no, r_dt] for r_inv, r_net, r_cne, r_dt in spec["cn_refs"]]
            cred_tot = sum(x[1] for x in spec["cn_refs"])
            target_q4 = 450000.00
            booked_q4 = round(target_q4 - cred_tot * 0.45 + cred_tot, 2)
            if entry is spec["s_entry"]:
                tax_v = round(spec["gross_amt"] - net, 2)
                emit_sales_invoice_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    inv_no=spec["inv_no"],
                    inv_date=spec["inv_dt"],
                    so_no=spec["so_no"],
                    cpo_no=spec["cpo_no"],
                    cust=cust,
                    rep=culprit,
                    order_type="goods",
                    override_by_str=f"{culprit.name} ({culprit.person_id})",
                    line_rows=[[it.item_code, it.description, f"{qty} each", f"{it.unit_price:,.2f}", f"{net:,.2f}"]],
                    net_amt=net,
                    tax_amt=tax_v,
                    gross_amt=spec["gross_amt"],
                    dispatch_rows=[],
                    contract_rows=[["None recorded", "-", "-", "-", "-", "-"]],
                    prior_booked=412000.00,
                    target_q4=target_q4,
                    booked_q4=booked_q4,
                    payout_q4=28500.00,
                    cn_rows=cn_rows,
                    change_rows=[
                        [f"{spec['inv_dt'].isoformat()} 17:18", f"{culprit.name} ({culprit.person_id})", spec["so_no"], "sales", "billing_hold", "awaiting_shipment", "released"]
                    ],
                )
            else:
                emit_sales_cn_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    cn_no=spec["cn_no"],
                    cn_date=spec["cn_dt"],
                    orig_inv_no=spec["inv_no"],
                    reason="goods returned",
                    cust=cust,
                    rep=culprit,
                    gross_amt=spec["cn_gross"],
                    contract_rows=[["None recorded", "-", "-", "-", "-", "-"]],
                    prior_booked=412000.00,
                    target_q4=target_q4,
                    booked_q4=booked_q4,
                    payout_q4=28500.00,
                    cn_rows=cn_rows,
                )

        elif kind == "inventory_shrinkage_theft_writeoff":
            culprit = spec["culprit"]
            site = spec["site"]
            it = spec["item"]
            m_qty = spec["missing_qty"]
            amt = spec["amount"]
            sc_doc = spec["sc_doc"]
            other_its = [x for x in world.items if x.item_code != it.item_code][:5]
            all_its = [it, *other_its]
            c_rows = []
            mv_rows = [
                [(spec["sc_dt"] - dt.timedelta(days=2)).isoformat(), "issue", site.site_id, it.item_code, str(-m_qty), f"ISS-{sfx}", "-"]
            ]
            for idx_i, s_it in enumerate(all_its):
                bk = rng.randint(600, 1900)
                if idx_i == 0:
                    c_rows.append([s_it.item_code, s_it.description, str(bk), str(bk - m_qty), f"{s_it.standard_cost:.2f}", f"{-amt:,.2f}"])
                else:
                    c_rows.append([s_it.item_code, s_it.description, str(bk), str(bk), f"{s_it.standard_cost:.2f}", "0.00"])
                    mv_rows.append([(spec["sc_dt"] - dt.timedelta(days=idx_i + 4)).isoformat(), "shipment", site.site_id, s_it.item_code, str(-rng.randint(6, 25)), f"{id_style.delivery_note_prefix}{12400 + idx_i}", eno])
            p_emp = spec["preparer"]
            a_emp = spec["approver"]
            emit_inventory_count_packet(
                add_doc,
                world,
                entry_no=eno,
                sc_doc=sc_doc,
                jv_no=spec["jv_no"],
                count_date=spec["sc_dt"],
                site=site,
                counted_by_str=f"{culprit.name} ({culprit.person_id})",
                prep_str=f"{p_emp.name} ({p_emp.person_id})",
                app_str=f"{a_emp.name} ({a_emp.person_id})",
                acct_lines=entry.lines,
                count_rows=c_rows,
                net_variance=-amt,
                item_codes=[x.item_code for x in all_its],
                movement_rows=mv_rows,
                change_rows=[
                    [f"{(spec['sc_dt'] - dt.timedelta(days=2)).isoformat()} 18:05", f"{culprit.name} ({culprit.person_id})", f"ISS-{sfx}", "inventory", "movement_entry", "-", f"{it.item_code} qty {m_qty}"],
                    [f"{spec['sc_dt'].isoformat()} 18:20", f"{culprit.name} ({culprit.person_id})", sc_doc, "inventory", "recount_status", "pending", "closed"],
                ],
            )

        elif kind == "improper_opex_capitalization":
            culprit = spec["culprit"]
            sup = spec["supplier"]
            amt = spec["amount"]
            po_no = spec["po_no"]
            inv_no = spec["inv_no"]
            po_lines = [["MNT-01", "Scheduled quarterly HVAC filter replacement and duct servicing", "1 service", f"{amt:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=inv_no,
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=5)).isoformat(),
                requester=spec["requester"],
                ship_site=world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=spec["receiver"],
                stores_logged_by=spec["receiver"],
                gr_items=[["MNT-01", "Scheduled quarterly HVAC filter replacement and duct servicing", "1 service"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                asset_info=(id_style.fa_no(sfx), "None recorded", spec["inv_dt"].isoformat(), 84),
                change_rows=[
                    [f"{spec['inv_dt'].isoformat()} 16:50", f"{culprit.name} ({culprit.person_id})", spec["ap_entry"].assigned_entry_no, "purchases", "gl_account", chart.resolve_code("REPAIRS 001"), chart.resolve_code("FIXED ASSET 001")]
                ],
            )

        elif kind == "round_trip_covenant_manipulation":
            culprit = spec["culprit"]
            cust = spec["customer"]
            amt = spec["gross_amt"]
            p_emp = spec["preparer"]
            a_emp = spec["approver"]
            prep_s = f"{p_emp.name} ({p_emp.person_id})"
            app_s = f"{a_emp.name} ({a_emp.person_id})"
            inc_s = f"04 Feb {world.fiscal_year - 2}"
            if entry is spec["w_entry"]:
                emit_general_wire_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    wire_no=spec["w_no"],
                    jv_no=spec["jv_no"],
                    post_date=spec["w_dt"],
                    amount=amt,
                    acct_lines=entry.lines,
                    purpose=entry.memo,
                    reason=f"per agreement - {spec['conduit_name']}",
                    prep_str=prep_s,
                    app_str=app_s,
                    benef_name=spec["conduit_name"],
                    benef_acct=spec["conduit_acct"],
                    benef_bank=world.operating_bank,
                    benef_addr=cust.address,
                    payee_entered_by=f"{culprit.name} ({culprit.person_id})",
                    reg_info=(spec["conduit_reg"], inc_s, "active", [(f"{cust.name}", "100 percent", inc_s)]),
                    bank_rows_override=[
                        [spec["w_dt"].isoformat(), spec["w_entry"].assigned_entry_no, f"Wire payment - {spec['conduit_name']} per agreement", f"{amt:.2f}", "-", "-", spec["conduit_name"], spec["conduit_acct"]],
                        [spec["r_dt"].isoformat(), spec["rcpt_entry"].assigned_entry_no, f"Deposit - {cust.name}", "-", f"{amt:.2f}", "-", cust.name, spec["conduit_acct"]],
                    ],
                    force_wire_pdf=True,
                )
            elif entry is spec["s_entry"]:
                rep = world.emp_by_pid[cust.rep_pid]
                emit_sales_invoice_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    inv_no=spec["inv_no"],
                    inv_date=spec["s_dt"],
                    so_no=spec["so_no"],
                    cpo_no=spec["cpo_no"],
                    cust=cust,
                    rep=rep,
                    order_type="services",
                    override_by_str=f"{culprit.name} ({culprit.person_id})",
                    line_rows=[["SVC-02", "Technical integration milestone", "1 lot", f"{spec['net_amt']:,.2f}", f"{spec['net_amt']:,.2f}"]],
                    net_amt=spec["net_amt"],
                    tax_amt=spec["tax_amt"],
                    gross_amt=amt,
                    dispatch_rows=[],
                )
            else:
                rep = world.emp_by_pid[cust.rep_pid]
                add_doc(
                    f"journal_voucher-{sfx}.csv",
                    "text/csv",
                    "journal_voucher",
                    make_journal_voucher_csv(world, id_style.jv_no_from_sfx(sfx), spec["r_dt"].isoformat(), eno, "cash_receipt", entry.memo, entry.memo, "SYSTEM", "None recorded", entry.lines),
                )
                bs_fn, bs_csv = make_bank_statement_csv(
                    world,
                    world.operating_bank,
                    world.operating_account,
                    sfx,
                    [[spec["r_dt"].isoformat(), eno, f"Deposit - {cust.name}", "-", f"{amt:.2f}", "-", cust.name, spec["conduit_acct"]]],
                )
                add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)
                add_doc(f"customer_master-{cust.customer_id}.csv", "text/csv", "customer_master", make_customer_master_csv(world, cust, rep))
                add_doc(f"entry_correspondence-{sfx}.html", "text/html", "entry_correspondence", make_correspondence_html(world, eno, f"{eno}, {entry.doc_no}", []))
                add_doc(f"entry_change_history-{sfx}.csv", "text/csv", "entry_change_history", make_change_history_csv(world, eno, eno, []))

        elif kind == "collusive_dual_control_wire":
            p_emp = spec["prep_emp"]
            a_emp = spec["app_emp"]
            amt = spec["amount"]
            inc_dt = f"12 Jan {world.fiscal_year}"
            prep_s = f"{p_emp.name} ({p_emp.person_id})"
            app_s = f"{a_emp.name} ({a_emp.person_id})"
            emit_general_wire_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                wire_no=spec["w_no"],
                jv_no=spec["jv_no"],
                post_date=spec["w_dt"],
                amount=amt,
                acct_lines=entry.lines,
                purpose=entry.memo,
                reason=f"monthly retainer - {spec['shell_name']}",
                prep_str=prep_s,
                app_str=app_s,
                benef_name=spec["shell_name"],
                benef_acct=spec["shell_acct"],
                benef_bank=world.operating_bank,
                benef_addr=spec["shell_addr"],
                payee_entered_by=prep_s,
                reg_info=(spec["shell_reg"], inc_dt, "active", [(p_emp.name, "50 percent", inc_dt), (a_emp.name, "50 percent", inc_dt)]),
                approval_items=[f"journal request {spec['w_no']}", "retainer schedule", f"preparer {p_emp.person_id}"],
            )

        elif kind == "ghost_customer_credit_note_diversion":
            culprit = spec["culprit"]
            cust = spec["customer"]
            rep = world.emp_by_pid[cust.rep_pid]
            if entry is spec["cn_entry"]:
                emit_sales_cn_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    cn_no=spec["cn_no"],
                    cn_date=spec["cn_dt"],
                    orig_inv_no=spec["orig_inv"],
                    reason="pricing adjustment",
                    cust=cust,
                    rep=rep,
                    gross_amt=spec["gross_amt"],
                )
            else:
                p_emp = spec["w_preparer"]
                a_emp = spec["w_approver"]
                prep_s = f"{p_emp.name} ({p_emp.person_id})"
                app_s = f"{a_emp.name} ({a_emp.person_id})"
                emit_general_wire_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    wire_no=spec["w_no"],
                    jv_no=spec["jv_no"],
                    post_date=spec["ref_dt"],
                    amount=spec["gross_amt"],
                    acct_lines=entry.lines,
                    purpose=entry.memo,
                    reason=f"refund {spec['cn_no']} - {cust.name}",
                    prep_str=prep_s,
                    app_str=app_s,
                    benef_name=cust.name,
                    benef_acct=spec["pers_acct"],
                    benef_bank=world.operating_bank,
                    benef_addr=cust.address,
                    payee_entered_by=f"{culprit.name} ({culprit.person_id})",
                    payee_setup_from="customer refund request",
                    reg_info=None,
                    include_account_holder=True,
                    actual_holder_name=culprit.name,
                    actual_holder_addr=culprit.home_address,
                    change_rows=[
                        [f"{spec['ref_dt'].isoformat()} 13:15", f"{culprit.name} ({culprit.person_id})", spec["w_no"], "receivables", "beneficiary_account", cust.bank_account, spec["pers_acct"]]
                    ],
                    records_str=f"{spec['cn_entry'].assigned_entry_no}, {spec['w_entry'].assigned_entry_no}, {cust.customer_id}",
                    force_wire_pdf=True,
                )

        elif kind == "related_party_asset_undersale":
            culprit = spec["culprit"]
            p_emp = spec["preparer"]
            a_emp = spec["approver"]
            inc_dt = f"04 Feb {world.fiscal_year - 1}"
            buyer_acct = id_style.deterministic_bank_acct(int(sfx) + 412890)
            fa_tag = id_style.fa_no(sfx)
            add_doc(
                f"journal_voucher-{sfx}.csv",
                "text/csv",
                "journal_voucher",
                make_journal_voucher_csv(
                    world,
                    spec["jv_no"],
                    spec["disp_dt"].isoformat(),
                    eno,
                    "asset_disposal",
                    f"Sale of fabrication equipment to {spec['buyer_llc']}",
                    f"direct sale {spec['buyer_llc']}",
                    f"{p_emp.name} ({p_emp.person_id})",
                    f"{a_emp.name} ({a_emp.person_id})",
                    entry.lines,
                ),
            )
            add_doc(
                f"asset_record-{sfx}.html",
                "text/html",
                "asset_record",
                make_asset_record_html(world, spec["jv_no"], entry.doc_no, fa_tag, id_style.sn_no(10450000 + int(sfx)), f"{world.fiscal_year - 4}-03-15", spec["orig_cost"], 120),
            )
            add_doc(
                f"payee_setup-{buyer_acct}.html",
                "text/html",
                "payee_setup",
                make_payee_setup_html(world, buyer_acct, spec["buyer_llc"], spec["buyer_addr"], "counterparty form", spec["disp_dt"].isoformat(), eno, f"{culprit.name} ({culprit.person_id})"),
            )
            add_doc(
                f"registry_extract-{spec['buyer_reg']}.html",
                "text/html",
                "registry_extract",
                make_registry_doc(world, spec["buyer_reg"], spec["buyer_llc"], inc_dt, "active", spec["buyer_addr"], [(culprit.name, "100 percent", inc_dt)], as_pdf=False),
            )
            bs_fn, bs_csv = make_bank_statement_csv(
                world,
                world.operating_bank,
                world.operating_account,
                sfx,
                [[spec["disp_dt"].isoformat(), eno, entry.memo, "-", f"{spec['sale_proceeds']:.2f}", "-", spec["buyer_llc"], buyer_acct]],
            )
            add_doc(bs_fn, "text/csv", "bank_statement", bs_csv)
            add_doc(
                f"entry_correspondence-{sfx}.html",
                "text/html",
                "entry_correspondence",
                make_correspondence_html(
                    world,
                    eno,
                    f"{eno}, {spec['jv_no']}, {fa_tag}",
                    [
                        {
                            "sender": "Industrial Auctioneers Inc",
                            "timestamp": f"{(spec['disp_dt'] - dt.timedelta(days=5)).isoformat()} 14:10",
                            "to": f"{culprit.name} ({culprit.person_id})",
                            "subject": f"Inspection & purchase offer {fa_tag}",
                            "body": f"Following our site inspection of fabrication unit {fa_tag}, Industrial Auctioneers Inc submits a firm cash offer of {cur_code} 54,000.00 valid for 30 days.",
                        }
                    ],
                ),
            )
            add_doc(
                f"entry_change_history-{sfx}.csv",
                "text/csv",
                "entry_change_history",
                make_change_history_csv(
                    world,
                    eno,
                    f"{eno}, {spec['jv_no']}",
                    [[f"{spec['disp_dt'].isoformat()} 10:05", f"{culprit.name} ({culprit.person_id})", spec["jv_no"], "assets", "disposition_route", "competitive_bid", "direct_sale"]],
                ),
            )

        elif kind == "unauthorized_authority_override":
            culprit = spec["culprit"]
            p_emp = spec["preparer"]
            amt = spec["amount"]
            inc_dt = f"19 Mar {world.fiscal_year}"
            prep_s = f"{p_emp.name} ({p_emp.person_id})"
            app_s = f"{culprit.name} ({culprit.person_id})"
            emit_general_wire_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                wire_no=spec["w_no"],
                jv_no=spec["jv_no"],
                post_date=spec["w_dt"],
                amount=amt,
                acct_lines=entry.lines,
                purpose=entry.memo,
                reason=f"settlement of account - {spec['shell_name']}",
                prep_str=prep_s,
                app_str=app_s,
                benef_name=spec["shell_name"],
                benef_acct=spec["shell_acct"],
                benef_bank=world.operating_bank,
                benef_addr=culprit.home_address,
                payee_entered_by=app_s,
                approval_route="manual",
                reg_info=(spec["shell_reg"], inc_dt, "active", [(culprit.name, "100 percent", inc_dt)]),
                approval_items=[f"journal request {spec['w_no']}", "supporting schedule", f"preparer {p_emp.person_id}"],
                change_rows=[
                    [f"{spec['w_dt'].isoformat()} 16:40", app_s, eno, "journals", "approval_route", "workflow", "manual"]
                ],
            )

        # --- Look-alike PBC Bundles ---
        elif kind == "la_disclosed_or_passive":
            sup = spec["supplier"]
            buyer = spec["buyer"]
            wh_op = spec["wh_op"]
            it = spec["item"]
            qty = spec["qty"]
            amt = spec["amount"]
            po_no = spec["po_no"]
            po_lines = [[it.item_code, it.description, f"{qty} each", f"{it.standard_cost:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=spec["inv_no"],
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=4)).isoformat(),
                requester=buyer,
                ship_site=world.sites[1] if len(world.sites) > 1 else world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=wh_op,
                stores_logged_by=wh_op,
                gr_items=[[it.item_code, it.description, f"{qty} each"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                onboarded_by_str=f"{buyer.name} ({buyer.person_id})",
            )

        elif kind == "la_voided_duplicate":
            sup = spec["supplier"]
            p = spec["person"]
            app = spec["approver"]
            amt = spec["amount"]
            po_no = spec["po_no"]
            rev_no = spec["rev_e"].assigned_entry_no
            po_lines = [["SVC-01", "Scheduled facility maintenance", "1 lot", f"{amt:,.2f}", f"{amt:,.2f}"]]
            is_first = entry in (spec["ap1"], spec["cd1"])
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap1"].assigned_entry_no if is_first else spec["ap2"].assigned_entry_no,
                cd_entry_no=spec["cd1"].assigned_entry_no,
                sup=sup,
                inv_no=spec["inv1"] if is_first else spec["inv2"],
                inv_date=spec["inv_dt1"] if is_first else spec["inv_dt2"],
                po_no=po_no,
                order_date=(spec["inv_dt1"] - dt.timedelta(days=4)).isoformat(),
                requester=spec["requester"],
                ship_site=world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=spec["receiver"],
                stores_logged_by=spec["receiver"],
                gr_items=[["SVC-01", "Scheduled facility maintenance", "1 lot"]],
                payref=spec["payref1"],
                pay_date=spec["pay_dt1"],
                run_no=spec["run1"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                dup_result="clear" if is_first else "flagged",
                dup_overridden_by="None recorded" if is_first else f"{p.name} ({p.person_id})",
                later_adj_rows=None if is_first else [["reversal", rev_no, spec["rev_e"].posting_date.isoformat(), f"-{amt:.2f}"]],
                approval_info=(
                    None
                    if is_first
                    else (
                        spec["inv_dt2"].isoformat(),
                        [f"supplier invoice {spec['inv2']}", f"purchase order {po_no}", f"preparer {p.person_id}"],
                        f"{app.name} ({app.person_id})",
                    )
                ),
            )

        elif kind == "la_per_diem":
            emp = spec["person"]
            app = spec["approver"]
            ec_no = spec["ec_no"]
            c_dt = spec["c_dt"]
            amt = spec["amount"]
            pd_rows = [["1", "Travel", "Daily travel allowance", c_dt.isoformat(), f"{spec['per_diem']:.2f}", "regional site visit"]]
            if spec["parking"] > 0:
                pd_rows.append(["2", "Meals and entertainment", "Station Bistro", c_dt.isoformat(), f"{spec['parking']:.2f}", "travel meal"])
            if spec.get("off_v", 0.0) > 0:
                pd_rows.append([str(len(pd_rows) + 1), "Office and supplies", "Station Supplies", c_dt.isoformat(), f"{spec['off_v']:.2f}", "field supplies"])
            emit_expense_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                ec_no=ec_no,
                submitted_on=c_dt - dt.timedelta(days=2),
                reimbursed_on=c_dt,
                claimant=emp,
                approver=app,
                reimb_acct=emp.payroll_account,
                holder_name=emp.name,
                holder_address=emp.home_address,
                holder_bank=emp.bank_name,
                line_rows=pd_rows,
                total_amt=amt,
                all_emp_claims_rows=all_emp_claims.get(emp.person_id, []),
            )

        elif kind == "la_delegated_self_approval":
            p = spec["person"]
            cp = spec["cp"]
            amt = spec["amount"]
            prep_s = f"{p.name} ({p.person_id})"
            inc_dt = f"10 Jun {world.fiscal_year - 9}"
            emit_general_wire_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                wire_no=spec["w_no"],
                jv_no=spec["jv_no"],
                post_date=spec["w_dt"],
                amount=amt,
                acct_lines=entry.lines,
                purpose=entry.memo,
                reason=f"{cp['purpose']} - {cp['name']}",
                prep_str=prep_s,
                app_str=prep_s,
                benef_name=cp["name"],
                benef_acct=cp["bank_account"],
                benef_bank=cp["bank_name"],
                benef_addr=cp["address"],
                payee_entered_by=prep_s,
                reg_info=(cp["reg_no"], inc_dt, "active", [("External Partners Holding Corp", "100 percent", inc_dt)]),
                approval_items=[f"journal request {spec['w_no']}", "supporting schedule", f"preparer {p.person_id}"],
            )

        elif kind == "la_fast_pay":
            sup = spec["supplier"]
            wh_op = spec["wh_op"]
            po_no = spec["po_no"]
            amt = spec["amount"]
            fp_it = world.items[0]
            fp_qty = max(1, int(round(amt / max(1.0, fp_it.standard_cost))))
            fp_up = round(amt / fp_qty, 2)
            fp_ln = round(fp_qty * fp_up, 2)
            fp_rem = round(amt - fp_ln, 2)
            po_lines = [[fp_it.item_code, fp_it.description, f"{fp_qty} each", f"{fp_up:,.2f}", f"{fp_ln:,.2f}"]]
            if abs(fp_rem) >= 0.01:
                po_lines.append(["FRT", "Freight and handling", "1 lot", f"{abs(fp_rem):,.2f}", f"{abs(fp_rem):,.2f}"])
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=spec["inv_no"],
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=3)).isoformat(),
                requester=spec["person"],
                ship_site=world.sites[1] if len(world.sites) > 1 else world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=wh_op,
                stores_logged_by=wh_op,
                gr_items=[[fp_it.item_code, fp_it.description, f"{fp_qty} each"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                terms_override=5,
            )

        elif kind == "la_advance_billing":
            p = spec["person"]
            cust = spec["customer"]
            it = spec["item"]
            qty = spec["qty"]
            net = spec["net_amt"]
            rep = world.emp_by_pid[cust.rep_pid]
            emit_sales_invoice_packet(
                add_doc,
                world,
                rng,
                entry_no=eno,
                inv_no=spec["inv_no"],
                inv_date=spec["inv_dt"],
                so_no=spec["so_no"],
                cpo_no=spec["cpo_no"],
                cust=cust,
                rep=rep,
                order_type="goods",
                override_by_str=f"{p.name} ({p.person_id})",
                line_rows=[[it.item_code, it.description, f"{qty} each", f"{it.unit_price:,.2f}", f"{net:,.2f}"]],
                net_amt=net,
                tax_amt=spec["tax_amt"],
                gross_amt=spec["gross_amt"],
                dispatch_rows=[[spec["dn_no"], spec["ship_dt"].isoformat(), "Collect", world.sites[1].label, spec["dn_e"].assigned_entry_no]],
                contract_clauses=[
                    f"{cust.advance_billing_contract} - advance billing",
                    "Billing in advance of delivery",
                    "Delivery within 30 days of invoice",
                    "Title passes on delivery",
                ],
            )

        elif kind == "la_emergency_repairs":
            mgr = spec["person"]
            sup = spec["supplier"]
            site = spec["site"]
            wh_op = spec["wh_op"]
            po_no = spec["po_no"]
            amt = spec["amount"]
            po_lines = [["EMG-01", f"Chiller loop repair ({site.site_id})", "1 job", f"{amt:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=spec["inv_no"],
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=spec["inv_dt"].isoformat(),
                requester=mgr,
                ship_site=site,
                po_lines=po_lines,
                amount=amt,
                accepted_by=wh_op,
                stores_logged_by=wh_op,
                gr_items=[["EMG-01", f"Chiller loop repair ({site.site_id})", "1 job"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                approval_info=(
                    spec["inv_dt"].isoformat(),
                    [f"purchase order {po_no}", f"site {site.site_id} work ticket", f"invoice {spec['inv_no']}"],
                    f"{mgr.name} ({mgr.person_id})",
                ),
            )

        elif kind == "la_surcharge_amendment":
            buyer = spec["person"]
            sup = spec["supplier"]
            wh_op = spec["wh_op"]
            it = spec["item"]
            qty = spec["qty"]
            unit_p = spec["unit_p"]
            amt = spec["amount"]
            po_no = spec["po_no"]
            po_lines = [[it.item_code, it.description, f"{qty} each", f"{unit_p:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=spec["inv_no"],
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=3)).isoformat(),
                requester=buyer,
                ship_site=world.sites[1] if len(world.sites) > 1 else world.sites[0],
                po_lines=po_lines,
                amount=amt,
                accepted_by=wh_op,
                stores_logged_by=wh_op,
                gr_items=[[it.item_code, it.description, f"{qty} each"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                contract_clauses=[f"{sup.contract_ref} - Raw-material alloy indexation surcharge (+38 percent) effective {sup.contract_signed}."],
            )

        elif kind == "la_storm_writeoff":
            wh_sup = spec["person"]
            site = spec["site"]
            it = spec["item"]
            dmg_qty = spec["dmg_qty"]
            amt = spec["amount"]
            sc_doc = spec["sc_doc"]
            other_its = [x for x in world.items if x.item_code != it.item_code][:5]
            all_its = [it, *other_its]
            c_rows = []
            mv_rows = [
                [(spec["sc_dt"] - dt.timedelta(days=1)).isoformat(), "scrap_disposal", site.site_id, it.item_code, str(-dmg_qty), f"SCRAP-{sfx}", eno]
            ]
            for idx_i, s_it in enumerate(all_its):
                bk = rng.randint(550, 1800)
                if idx_i == 0:
                    c_rows.append([s_it.item_code, s_it.description, str(bk), str(bk - dmg_qty), f"{s_it.standard_cost:.2f}", f"{-amt:,.2f}"])
                else:
                    c_rows.append([s_it.item_code, s_it.description, str(bk), str(bk), f"{s_it.standard_cost:.2f}", "0.00"])
                    mv_rows.append([(spec["sc_dt"] - dt.timedelta(days=idx_i + 4)).isoformat(), "shipment", site.site_id, s_it.item_code, str(-rng.randint(5, 30)), f"{id_style.delivery_note_prefix}{12600 + idx_i}", eno])
            p_emp = spec["preparer"]
            a_emp = spec["approver"]
            emit_inventory_count_packet(
                add_doc,
                world,
                entry_no=eno,
                sc_doc=sc_doc,
                jv_no=spec["jv_no"],
                count_date=spec["sc_dt"],
                site=site,
                counted_by_str=f"{wh_sup.name} ({wh_sup.person_id})",
                prep_str=f"{p_emp.name} ({p_emp.person_id})",
                app_str=f"{a_emp.name} ({a_emp.person_id})",
                acct_lines=entry.lines,
                count_rows=c_rows,
                net_variance=-amt,
                item_codes=[x.item_code for x in all_its],
                movement_rows=mv_rows,
                correspondence_messages=[
                    {"sender": f"Facilities Maintenance ({site.site_id})", "timestamp": f"{(spec['sc_dt'] - dt.timedelta(days=2)).isoformat()} 08:15", "to": f"{wh_sup.name} ({wh_sup.person_id})", "subject": f"Bay 4 roof flashing repair ({site.site_id})", "body": f"Roof drain flashing above Bay 4 racking at {site.site_id} has been sealed; affected cartons moved to quarantine cage."}
                ],
                change_rows=[
                    [f"{spec['sc_dt'].isoformat()} 14:10", f"{a_emp.name} ({a_emp.person_id})", sc_doc, "inventory", "recount_status", "pending", "verified"]
                ],
            )

        elif kind == "la_major_capex":
            mgr = spec["person"]
            sup = spec["supplier"]
            wh_op = spec["wh_op"]
            po_no = spec["po_no"]
            inv_no = spec["inv_no"]
            amt = spec["amount"]
            po_lines = [["CAP-09", "Automated assembly gantry Type A", "1 unit", f"{amt:,.2f}", f"{amt:,.2f}"]]
            emit_ap_packet(
                add_doc,
                world,
                rng,
                requested_entry_no=eno,
                ap_entry_no=spec["ap_entry"].assigned_entry_no,
                cd_entry_no=spec["cd_entry"].assigned_entry_no,
                sup=sup,
                inv_no=inv_no,
                inv_date=spec["inv_dt"],
                po_no=po_no,
                order_date=(spec["inv_dt"] - dt.timedelta(days=7)).isoformat(),
                requester=mgr,
                ship_site=_site_for_emp(world, mgr),
                po_lines=po_lines,
                amount=amt,
                accepted_by=wh_op,
                stores_logged_by=wh_op,
                gr_items=[["CAP-09", "Automated assembly gantry Type A", "1 unit"]],
                payref=spec["payref"],
                pay_date=spec["pay_dt"],
                run_no=spec["run_no"],
                pay_acct=sup.remittance_account,
                holder_name=sup.name,
                holder_address=sup.address,
                holder_bank=sup.bank_name,
                asset_info=(id_style.fa_no(sfx), id_style.sn_no(4220000 + (int(sfx) % 9000 + 1000)), spec["inv_dt"].isoformat(), 120),
            )

        elif kind == "la_warranty_return":
            cust = spec["customer"]
            rep = world.emp_by_pid[cust.rep_pid]
            if entry is spec["cn_e"]:
                emit_sales_cn_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    cn_no=spec["cn_no"],
                    cn_date=spec["cn_dt"],
                    orig_inv_no=spec["orig_inv"],
                    reason="goods returned",
                    cust=cust,
                    rep=rep,
                    gross_amt=spec["gross_amt"],
                )
            else:
                p_emp = spec["preparer"]
                a_emp = spec["w_approver"]
                prep_s = f"{p_emp.name} ({p_emp.person_id})"
                app_s = f"{a_emp.name} ({a_emp.person_id})"
                emit_general_wire_packet(
                    add_doc,
                    world,
                    rng,
                    entry_no=eno,
                    wire_no=spec["w_no"],
                    jv_no=spec["jv_no"],
                    post_date=spec["ref_dt"],
                    amount=spec["gross_amt"],
                    acct_lines=entry.lines,
                    purpose=entry.memo,
                    reason=f"refund {spec['cn_no']} - {cust.name}",
                    prep_str=prep_s,
                    app_str=app_s,
                    benef_name=cust.name,
                    benef_acct=cust.bank_account,
                    benef_bank=cust.bank_name,
                    benef_addr=cust.address,
                    payee_entered_by=prep_s,
                    reg_info=None,
                    include_account_holder=True,
                )

        elif kind == "la_backpay":
            emp = spec["person"]
            emit_payroll_packet(
                add_doc,
                world,
                entry_no=eno,
                jv_no=spec["jv_no"],
                ym=spec["ym"],
                pay_date=spec["pay_dt"],
                acct_lines=entry.lines,
                net_pay=spec["net_pay"],
                emp_for_file=emp,
                emp_no_in_memo=emp.employee_no,
                pay_acct=emp.payroll_account,
                holder_name=emp.name,
                holder_address=emp.home_address,
                holder_bank=emp.bank_name,
                hr_actions=[["onboarding_arrears", spec["pay_dt"].isoformat(), f"{spec['gross']:.2f}", eno]],
            )

        manifest[eno] = bundle_list

    manifest_path = documents_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest
