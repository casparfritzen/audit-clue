"""Culprit scheme and innocent look-alike planters for the inject case generator.

Implements 12 culprit scheme families and 8 innocent look-alike families derived
from the organizer's /docs patterns and docs/PRACTICE_FINDINGS.md. Every planted
entry uses the exact Practice ledger schema, verbatim memo phrasing, realistic
in-range document numbers, business-day posting dates distributed across the
fiscal year, and deferred Cortea-format PBC document bundles materialized after
chronological renumbering.

Two-Document Rule:
    No single email, voucher note, PO note, or receipt states wrongdoing or
    innocence outright. Every culprit requires combining at least two distinct
    documents (or a document plus a free corporate record in `records/`), and
    every innocent look-alike is cleared the same indirect way.
"""

from __future__ import annotations

import calendar
import datetime as dt
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from forensics.gym.generators.inject import doc_templates as dtpl
from forensics.gym.generators.inject.config import (
    LOOKALIKE_FAMILIES,
    SCHEME_FAMILIES,
)
from forensics.gym.generators.inject.renamer import RenamePlan

# Type for a deferred document builder: takes tag->final_entry_no map, returns
# {final_entry_no: [(filename, mime_type, document_type, content_bytes), ...]}.
BundleBuilder = Callable[[dict[str, str]], dict[str, list[tuple[str, str, str, bytes]]]]


@dataclass
class PlantedRecord:
    """Intermediate representation of one planted culprit or look-alike."""

    is_culprit: bool
    family: str
    person_name: str
    employee_id: str
    person_id: str
    proving_or_clearing_types: list[str]
    summary: str
    # List of (tag, posting_date, is_truth_entry, ledger_rows_list)
    entries: list[tuple[str, dt.date, bool, list[dict[str, str]]]] = field(default_factory=list)
    bundle_builder: BundleBuilder | None = None
    # Extra rows to append to records/disclosures/all.csv or records/delegations/all.csv
    extra_disclosures: list[list[str]] = field(default_factory=list)
    extra_delegations: list[list[str]] = field(default_factory=list)


class _DocNumberPool:
    """Draws unused document numbers inside the real Practice background ranges."""

    def __init__(self, existing_docs: set[str], rng: random.Random, fiscal_year: int) -> None:
        self.used = set(existing_docs)
        self.rng = rng
        self.fiscal_year = fiscal_year

    def _draw(self, fmt: Callable[[int], str], lo: int, hi: int) -> str:
        for _ in range(500):
            cand = fmt(self.rng.randint(lo, hi))
            if cand not in self.used:
                self.used.add(cand)
                return cand
        raise RuntimeError(f"Exhausted document number pool in [{lo}, {hi}]")

    def inv_ap(self) -> str:
        style = self.rng.choice(("NUM", "NUM", "YR", "INV-", "A", "SI-", "IN"))
        if style == "NUM":
            return self._draw(lambda n: f"{n}", 150000, 950000)
        if style == "YR":
            return self._draw(lambda n: f"{self.fiscal_year}-{n}", 150000, 950000)
        if style == "INV-":
            return self._draw(lambda n: f"INV-{n}", 150000, 950000)
        if style == "IN":
            return self._draw(lambda n: f"IN{n}", 150000, 950000)
        if style == "SI-":
            return self._draw(lambda n: f"SI-{n}", 150000, 950000)
        return self._draw(lambda n: f"A{n}", 150000, 950000)

    def inv_sales(self) -> str:
        return self._draw(lambda n: f"INV-{n}", 33800, 41500)

    def cn_sales(self) -> str:
        return self._draw(lambda n: f"CN-{n}", 34000, 41500)

    def dn(self) -> str:
        return self._draw(lambda n: f"DN-{n}", 11100, 17800)

    def ec(self) -> str:
        return self._draw(lambda n: f"EC-{n}", 5200, 7950)

    def wire(self) -> str:
        return self._draw(lambda n: f"WIRE-{n}", 3600, 4750)

    def rcpt(self) -> str:
        return self._draw(lambda n: f"RCPT-{n}", 22150, 29400)

    def payref(self) -> str:
        return self._draw(
            lambda n: f"PAYREF-{self.rng.randint(320, 420):04d}-{n:05d}", 1, 9500
        )

    def po(self) -> str:
        return self._draw(lambda n: f"PO-{n}", 60100, 69900)

    def so(self) -> str:
        return self._draw(lambda n: f"SO-{n}", 601000, 659000)

    def acct(self) -> str:
        return f"ACCT-{self.rng.randint(120000000000, 989999999999)}"

    def reg(self) -> str:
        return f"REG-{self.rng.randint(20000000, 89999999)}"


def _biz_date(year: int, month: int, day: int) -> dt.date:
    """Return a valid business weekday (Mon-Fri) near (year, month, day)."""
    last = calendar.monthrange(year, month)[1]
    d = dt.date(year, month, min(max(1, day), last))
    while d.weekday() >= 5:
        d = d - dt.timedelta(days=1) if d.day > 1 else d + dt.timedelta(days=1)
    return d


def _add_biz_days(d: dt.date, days: int) -> dt.date:
    """Shift a date forward or backward by `days` calendar days and snap to Mon-Fri."""
    out = d + dt.timedelta(days=days)
    step = 1 if days >= 0 else -1
    while out.weekday() >= 5:
        out += dt.timedelta(days=step)
    return out


def _fmt_mdy(d: dt.date) -> str:
    return d.strftime("%m/%d/%Y")


def _fmt_ymd(d: dt.date) -> str:
    return d.strftime("%Y-%m-%d")


def _make_row(
    plan: RenamePlan,
    posting_date: dt.date,
    source: str,
    doc_no: str,
    memo: str,
    account: str,
    debit: float | None,
    credit: float | None,
    preparer: str,
    preparer_id: str,
    approver: str,
    approver_id: str,
    line_num: int,
) -> dict[str, str]:
    """Construct one ledger row matching Practice's exact 18 columns."""
    return {
        "Entry number": "GJ-PENDING",
        "Line": str(line_num),
        "Line ID": "JEL-PENDING",
        "Parent line ID": "JEL-PENDING",
        "Posting date": _fmt_mdy(posting_date),
        "Source": source,
        "Document number": doc_no,
        "Memo": memo,
        "Account": account,
        "Debit": f"{debit:.2f}" if debit is not None else "",
        "Credit": f"{credit:.2f}" if credit is not None else "",
        "Preparer": preparer,
        "Approver": approver,
        "Status": "posted",
        "Company": plan.company_name,
        "Company code": plan.company_code,
        "Preparer ID": preparer_id,
        "Approver ID": approver_id,
    }


def _two_line_entry(
    plan: RenamePlan,
    posting_date: dt.date,
    source: str,
    doc_no: str,
    memo: str,
    debit_acct: str,
    credit_acct: str,
    amount: float,
    preparer: str,
    preparer_id: str,
    approver: str,
    approver_id: str,
) -> list[dict[str, str]]:
    """Build a balanced 2-line journal entry."""
    return [
        _make_row(plan, posting_date, source, doc_no, memo, debit_acct, amount, None, preparer, preparer_id, approver, approver_id, 1),
        _make_row(plan, posting_date, source, doc_no, memo, credit_acct, None, amount, preparer, preparer_id, approver, approver_id, 2),
    ]


def _sales_entry(
    plan: RenamePlan,
    posting_date: dt.date,
    doc_no: str,
    memo: str,
    net_amount: float,
    preparer: str = "SYSTEM",
    preparer_id: str = "",
    approver: str = "",
    approver_id: str = "",
    is_credit_note: bool = False,
) -> list[dict[str, str]]:
    """Build a balanced 3-line Sales invoice or credit note entry (6.5% tax)."""
    tax = round(net_amount * 0.065, 2)
    gross = round(net_amount + tax, 2)
    if not is_credit_note:
        return [
            _make_row(plan, posting_date, "Sales", doc_no, memo, "Source account AR 001 Accounts receivable", gross, None, preparer, preparer_id, approver, approver_id, 1),
            _make_row(plan, posting_date, "Sales", doc_no, memo, "Source account SERVICE REVENUE 001 Product sales", None, net_amount, preparer, preparer_id, approver, approver_id, 2),
            _make_row(plan, posting_date, "Sales", doc_no, memo, "Source account SALES TAX 001 Sales tax payable", None, tax, preparer, preparer_id, approver, approver_id, 3),
        ]
    return [
        _make_row(plan, posting_date, "Sales", doc_no, memo, "Source account SERVICE REVENUE 001 Product sales", net_amount, None, preparer, preparer_id, approver, approver_id, 1),
        _make_row(plan, posting_date, "Sales", doc_no, memo, "Source account SALES TAX 001 Sales tax payable", tax, None, preparer, preparer_id, approver, approver_id, 2),
        _make_row(plan, posting_date, "Sales", doc_no, memo, "Source account AR 001 Accounts receivable", None, gross, preparer, preparer_id, approver, approver_id, 3),
    ]


def _payroll_entry(
    plan: RenamePlan,
    posting_date: dt.date,
    emp_no: str,
    gross_wages: float,
) -> list[dict[str, str]]:
    """Build a balanced 4-line Payroll entry matching Practice structure."""
    ym = posting_date.strftime("%Y-%m")
    doc_no = f"PAYSLIP-{ym}-{emp_no}"
    memo = f"Payroll {ym} employee {emp_no}"
    er_tax = round(gross_wages * 0.0765, 2)
    total_deb = round(gross_wages + er_tax, 2)
    wh = round(gross_wages * 0.2965, 2)
    net_cash = round(total_deb - wh, 2)
    return [
        _make_row(plan, posting_date, "Payroll", doc_no, memo, "Source account WAGES 001 Wages and salaries", gross_wages, None, "SYSTEM", "", "", "", 1),
        _make_row(plan, posting_date, "Payroll", doc_no, memo, "Source account PAYROLL TAX 001 Employer payroll taxes", er_tax, None, "SYSTEM", "", "", "", 2),
        _make_row(plan, posting_date, "Payroll", doc_no, memo, "Source account WH PAYABLE 001 Payroll withholdings payable", None, wh, "SYSTEM", "", "", "", 3),
        _make_row(plan, posting_date, "Payroll", doc_no, memo, "Source account CASH 002 Payroll bank account", None, net_cash, "SYSTEM", "", "", "", 4),
    ]


def _rand_cents(rng: random.Random, lo: float, hi: float) -> float:
    """Return a realistic Benford-like log-uniform non-round dollar amount in [lo, hi]."""
    import math

    log_val = rng.uniform(math.log(max(1.0, lo)), math.log(max(lo + 1.0, hi)))
    dollars = int(round(math.exp(log_val)))
    dollars = max(int(lo), min(int(hi), dollars))
    cents = rng.randint(1, 99)
    return round(dollars + cents / 100.0, 2)


def _next_tuesday(d: dt.date, min_days: int = 5) -> dt.date:
    """Return the first Tuesday >= d + min_days (matching Practice payment runs)."""
    out = d + dt.timedelta(days=min_days)
    while out.weekday() != 1:
        out += dt.timedelta(days=1)
    return out


class _RosterPicker:
    """Picks distinct staff, suppliers, and customers matching realistic roles."""

    def __init__(
        self,
        staff: list[dict[str, str]],
        suppliers: list[dict[str, str]],
        customers: list[dict[str, str]],
        rng: random.Random,
    ) -> None:
        self.staff = list(staff)
        self.staff_by_pid = {s["Person ID"]: s for s in self.staff if s.get("Person ID")}
        self.suppliers = list(suppliers)
        self.customers = list(customers)
        self.rng = rng
        self.used_pids: set[str] = set()
        self.used_sids: set[str] = set()
        self.used_cids: set[str] = set()

        self.ap_clerks = [s for s in self.staff if "accounts payable specialist" in s["Title"].lower()]
        # Exact Practice CD approver (p-00236) and AP tier approvers (p-00156, p-00197, p-00209, p-00262)
        self.ap_supervisors = [
            s for s in self.staff if s["Person ID"] == "p-00236"
        ] or [s for s in self.staff if "accounts payable supervisor" in s["Title"].lower()]
        self.ap_mgr = self.staff_by_pid.get("p-00156") or self.ap_supervisors[0]
        self.controller = self.staff_by_pid.get("p-00197") or self.ap_mgr
        self.cfo = self.staff_by_pid.get("p-00209") or self.controller
        self.ceo = self.staff_by_pid.get("p-00262") or self.cfo

        self.ar_clerks = [s for s in self.staff if "accounts receivable specialist" in s["Title"].lower()]
        self.gl_accountants = [s for s in self.staff if "general ledger accountant" in s["Title"].lower()]
        self.wire_preparers = [
            s for s in self.staff if s["Person ID"] in ("p-00293", "p-00326", "p-00197")
        ] or self.gl_accountants
        self.finance_mgrs = [
            s for s in self.staff
            if any(k in s["Title"].lower() for k in ("finance manager", "controller", "chief financial"))
        ]
        self.buyers = [s for s in self.staff if "buyer" in s["Title"].lower() or "procurement" in s["Department"].lower()]
        self.sales_reps = [s for s in self.staff if "account executive" in s["Title"].lower() or "sales" in s["Title"].lower()]
        self.dept_mgrs = [s for s in self.staff if "manager" in s["Title"].lower() or "director" in s["Title"].lower()]
        self.hr_payroll = [s for s in self.staff if "payroll" in s["Title"].lower() or "hr" in s["Title"].lower()]
        self.stores = [s for s in self.staff if "stores" in s["Title"].lower() or "plant stores" in s["Department"].lower()]
        self.field_techs = [s for s in self.staff if "field service" in s["Title"].lower() or "technician" in s["Title"].lower()]
        self.operators = [s for s in self.staff if "operator" in s["Title"].lower() or "engineer" in s["Title"].lower()]

    def ap_approver_for(self, amt: float, allow_blank: bool = True) -> tuple[str, str]:
        """Return (Approver Name, Approver ID) matching Practice's exact AP authority tiers."""
        if amt < 10000.0:
            if allow_blank and self.rng.random() < 0.65:
                return "", ""
            return self.ap_mgr["Name"], self.ap_mgr["Person ID"]
        if amt < 50000.0:
            return self.controller["Name"], self.controller["Person ID"]
        if amt < 100000.0:
            return self.cfo["Name"], self.cfo["Person ID"]
        return self.ceo["Name"], self.ceo["Person ID"]

    def manager_of(self, person: dict[str, str]) -> dict[str, str]:
        """Return person's actual line manager from staff-directory to preserve approver edges."""
        mgr_pid = (person.get("Manager") or "").strip()
        if mgr_pid and mgr_pid in self.staff_by_pid and mgr_pid != person["Person ID"]:
            return self.staff_by_pid[mgr_pid]
        return self.pick_helper(self.dept_mgrs, person["Person ID"])

    def pick_person(self, preferred_pool: list[dict[str, str]], consume: bool = True) -> dict[str, str]:
        cands = [s for s in preferred_pool if s["Person ID"] not in self.used_pids]
        if not cands:
            cands = [s for s in self.staff if s["Person ID"] not in self.used_pids]
        chosen = self.rng.choice(cands)
        if consume:
            self.used_pids.add(chosen["Person ID"])
        return chosen

    def pick_helper(self, pool: list[dict[str, str]], exclude_pid: str = "") -> dict[str, str]:
        cands = [s for s in pool if s["Person ID"] != exclude_pid]
        if not cands:
            cands = [s for s in self.staff if s["Person ID"] != exclude_pid]
        return self.rng.choice(cands)

    def pick_supplier(self, category: str | None = None) -> dict[str, str]:
        cands = [
            s for s in self.suppliers
            if s["Supplier ID"] not in self.used_sids
            and (category is None or s.get("Category", "").lower() == category)
        ]
        if not cands:
            cands = [s for s in self.suppliers if s["Supplier ID"] not in self.used_sids]
        chosen = self.rng.choice(cands)
        self.used_sids.add(chosen["Supplier ID"])
        return chosen

    def pick_customer(self) -> dict[str, str]:
        cands = [c for c in self.customers if c["Customer ID"] not in self.used_cids]
        chosen = self.rng.choice(cands)
        self.used_cids.add(chosen["Customer ID"])
        return chosen


def _person_label(p: dict[str, str]) -> str:
    return f"{p['Name']} ({p['Person ID']})"


def _accomplice_name(rng: random.Random) -> str:
    firsts = ("Nora", "Martin", "Claire", "David", "Sonia", "Philip", "Elena", "Grant", "Maren", "Paul")
    inits = ("A.", "B.", "C.", "D.", "E.", "G.", "H.", "L.", "M.", "R.")
    lasts = ("Wynn", "Hartley", "Voss", "Kramer", "Solberg", "Lowe", "Bauer", "Niemann", "Kovacs", "Lind")
    return f"{rng.choice(firsts)} {rng.choice(inits)} {rng.choice(lasts)}"


def _pay_run_num(pay_ref: str) -> str:
    parts = pay_ref.split("-")
    return parts[1].lstrip("0") or "340" if len(parts) >= 2 else "340"


def _plant_culprit(
    family: str,
    plan: RenamePlan,
    co: dtpl.CompanyHeader,
    roster: _RosterPicker,
    docs: _DocNumberPool,
    rng: random.Random,
    use_gemini: bool,
) -> PlantedRecord:
    """Plant one culprit scheme from the 12 supported families under the two-document rule."""
    fy = plan.fiscal_year
    ap_clerk = roster.pick_helper(roster.ap_clerks)
    ap_sup = roster.pick_helper(roster.ap_supervisors, ap_clerk["Person ID"])
    fin_mgr = roster.pick_helper(roster.finance_mgrs)

    if family == "bank_detail_diversion":
        culprit = roster.pick_person(roster.dept_mgrs)
        sup = roster.pick_supplier("services")
        onboarder = roster.pick_helper(roster.buyers, culprit["Person ID"])
        amt = _rand_cents(rng, 6800, 26500)
        d1 = _biz_date(fy, rng.randint(3, 8), rng.randint(4, 24))
        d2 = _add_biz_days(d1, rng.randint(6, 14))
        p1_dt = _next_tuesday(d1, 14)
        p2_dt = _next_tuesday(d2, 7)
        orig_inv = docs.inv_ap()
        dup_inv = f"IN{rng.randint(100000, 999999)}"
        po_no = docs.po()
        master_acct = docs.acct()
        diverted_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1200, 8900)} Commerce Road; {sup['City']}"
        accomplice = _accomplice_name(rng)
        accomplice_addr = f"{rng.randint(100, 999)} Parkview Terrace; {plan.company_city}"
        pay1_ref = docs.payref()
        pay2_ref = docs.payref()
        sup_owner = _accomplice_name(rng)
        ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)

        e_inv1 = _two_line_entry(plan, d1, "Accounts Payable", orig_inv, f"{sup['Name']} inv {orig_inv}", "Source account REPAIRS 001 Repairs and maintenance", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay1 = _two_line_entry(plan, p1_dt, "Cash Disbursements", pay1_ref, f"AP pymt - {sup['Name']} inv {orig_inv}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])
        e_inv2 = _two_line_entry(plan, d2, "Accounts Payable", dup_inv, f"{sup['Name']} inv {dup_inv}", "Source account REPAIRS 001 Repairs and maintenance", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay2 = _two_line_entry(plan, p2_dt, "Cash Disbursements", pay2_ref, f"AP pymt - {sup['Name']} inv {dup_inv}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        # Two mundane emails mirroring Practice 33450: neither mentions fraud or personal accounts.
        msg1 = dtpl.maybe_rephrase_with_gemini(
            f"The supplier has changed bank. The notice is on the supplier record; please use it for the reissued invoices.",
            "routine supplier bank notice message",
            use_gemini,
        )
        msg2 = dtpl.maybe_rephrase_with_gemini(
            f"The supplier has reissued an invoice under a new number for the second part of the order. Please process it against the same order.",
            "routine reissued invoice message",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            inv2_je = tag_map["inv_dup"]
            pay2_je = tag_map["pay_dup"]
            notice_dt = _add_biz_days(d1, -18)
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("SRV-10", "Site maintenance and security services", 1, amt)]
            bundle = [
                dtpl.render_entry_change_history(
                    co, inv2_je, f"{inv2_je}, {pay2_je}, {sup['Supplier ID']}",
                    f"{fy - 2}-04-12", _person_label(onboarder),
                    [(f"{_fmt_ymd(notice_dt)} 10:24", _person_label(culprit), sup["Supplier ID"], "vendors", "bank_notice", "-", diverted_acct)],
                ),
                dtpl.render_entry_correspondence(
                    co, inv2_je, f"{inv2_je}, {pay2_je}, {dup_inv}, {po_no}, {sup['Supplier ID']}",
                    [
                        {"from": _person_label(culprit), "to": _person_label(ap_clerk), "date": f"{_fmt_ymd(_add_biz_days(notice_dt, 8))} 15:51", "subject": f"Bank details {sup['Name']}", "body": msg1},
                        {"from": _person_label(culprit), "to": _person_label(ap_clerk), "date": f"{_fmt_ymd(d2)} 14:18", "subject": f"Reissued invoice {sup['Name']}", "body": msg2},
                    ],
                ),
                dtpl.render_account_holder(co, diverted_acct, accomplice, accomplice_addr, plan.primary_bank, "individual"),
                dtpl.render_payee_setup(co, diverted_acct, accomplice, accomplice_addr, "payee setup form", _fmt_ymd(p2_dt), pay2_je, "None recorded"),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], master_acct, "services", sup_reg, sup_addr, f"{fy - 2}-04-12", 15),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 2}-04-12", [(_fmt_ymd(notice_dt), diverted_acct, "supplier banking update")]),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 2}-04-12", 15, ""),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"04/12/{fy - 5}", "active", sup_addr, [(sup_owner, "100 percent", f"04/12/{fy - 5}")], [sup_owner]),
                # AP clerk performed the duplicate override (decoy), while change history names the manager.
                dtpl.render_ap_voucher(co, inv2_je, _fmt_ymd(d2), sup_lbl, dup_inv, po_no, amt, _person_label(ap_clerk), "overridden", _person_label(ap_clerk)),
                dtpl.render_purchase_order(co, inv2_je, po_no, _fmt_ymd(_add_biz_days(d1, -10)), sup["Name"], sup_reg, sup_addr, _person_label(culprit), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, inv2_je, dup_inv, _fmt_ymd(d2), po_no, sup["Name"], sup_reg, sup_addr, 15, items, diverted_acct),
                dtpl.render_goods_receipt(co, inv2_je, po_no, _fmt_ymd(_add_biz_days(d1, -2)), sup["Name"], "services", _person_label(culprit), [(_fmt_ymd(_add_biz_days(d1, -2)), _person_label(culprit), "MAIN", "Service log")]),
                dtpl.render_payment_instruction(co, pay2_je, pay2_ref, _fmt_ymd(p2_dt), _pay_run_num(pay2_ref), sup_lbl, dup_inv, po_no, diverted_acct, amt, _person_label(ap_clerk)),
                dtpl.render_payment_confirmation(co, pay2_je, pay2_ref, _fmt_ymd(p2_dt), amt, sup["Name"], diverted_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pay2_je, _fmt_ymd(p2_dt), f"AP pymt - {sup['Name']} inv {dup_inv}", f"{amt:.2f}", "-", sup["Name"], diverted_acct),
            ]
            return {inv2_je: bundle, pay2_je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["entry_change_history", "account_holder", "payment_confirmation"],
            summary=f"{culprit['Name']} filed a supplier bank notice diverting {sup['Name']} payment of ${amt:,.2f} to personal account {diverted_acct} via reissued invoice {dup_inv}.",
            entries=[("inv_orig", d1, False, e_inv1), ("pay_orig", p1_dt, False, e_pay1), ("inv_dup", d2, True, e_inv2), ("pay_dup", p2_dt, True, e_pay2)],
            bundle_builder=build_docs,
        )

    if family == "manager_instructed_duplicate_payment":
        culprit = roster.pick_person(roster.dept_mgrs)
        sup = roster.pick_supplier("services")
        onboarder = roster.pick_helper(roster.buyers, culprit["Person ID"])
        stores_op = roster.pick_helper(roster.stores, culprit["Person ID"])
        amt = _rand_cents(rng, 4500, 22500)
        d1 = _biz_date(fy, rng.randint(2, 9), rng.randint(3, 22))
        d2 = _add_biz_days(d1, rng.randint(5, 11))
        p1_dt = _next_tuesday(d1, 14)
        p2_dt = _next_tuesday(d2, 7)
        base_num = rng.randint(200000, 899999)
        orig_inv = f"INV-{base_num}"
        dup_inv = f"R-INV-{base_num}"
        po_no = docs.po()
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1100, 8900)} Harbor Avenue; {sup['City']}"
        pay1_ref = docs.payref()
        pay2_ref = docs.payref()
        sup_owner = _accomplice_name(rng)
        ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)

        e_inv1 = _two_line_entry(plan, d1, "Accounts Payable", orig_inv, f"{sup['Name']} inv {orig_inv}", "Source account PROF FEES 001 Professional fees", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay1 = _two_line_entry(plan, p1_dt, "Cash Disbursements", pay1_ref, f"AP pymt - {sup['Name']} inv {orig_inv}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])
        e_inv2 = _two_line_entry(plan, d2, "Accounts Payable", dup_inv, f"{sup['Name']} inv {dup_inv}", "Source account PROF FEES 001 Professional fees", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay2 = _two_line_entry(plan, p2_dt, "Cash Disbursements", pay2_ref, f"AP pymt - {sup['Name']} inv {dup_inv}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        # Mundane processing request; does NOT mention duplicate override or verbal clearance.
        email_body = dtpl.maybe_rephrase_with_gemini(
            f"The supplier sent an updated copy under reference {dup_inv} for {po_no}. Please include it in this week's payment run.",
            "routine updated invoice processing request",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            inv2_je = tag_map["inv_dup"]
            pay2_je = tag_map["pay_dup"]
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("CON-01", "Fixed-fee advisory engagement", 1, amt)]
            bundle = [
                dtpl.render_entry_correspondence(
                    co, inv2_je, f"{inv2_je}, {pay2_je}, {dup_inv}, {po_no}, {sup['Supplier ID']}",
                    [{"from": _person_label(culprit), "to": _person_label(ap_clerk), "date": f"{_fmt_ymd(d2)} 16:05", "subject": f"Invoice {dup_inv} - {sup['Name']}", "body": email_body}],
                ),
                # Clerk performed duplicate override in ERP; change history shows manager released the hold.
                dtpl.render_ap_voucher(co, inv2_je, _fmt_ymd(d2), sup_lbl, dup_inv, po_no, amt, _person_label(ap_clerk), "overridden", _person_label(ap_clerk)),
                dtpl.render_entry_change_history(
                    co, inv2_je, f"{inv2_je}, {pay2_je}, {sup['Supplier ID']}",
                    f"{fy - 3}-06-15", _person_label(onboarder),
                    [(f"{_fmt_ymd(d2)} 16:22", _person_label(culprit), inv2_je, "ap_voucher", "payment_hold", "duplicate_hold", "released")],
                ),
                dtpl.render_purchase_order(co, inv2_je, po_no, _fmt_ymd(_add_biz_days(d1, -9)), sup["Name"], sup_reg, sup_addr, _person_label(culprit), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, inv2_je, dup_inv, _fmt_ymd(d2), po_no, sup["Name"], sup_reg, sup_addr, 15, items, sup_acct),
                dtpl.render_goods_receipt(co, inv2_je, po_no, _fmt_ymd(_add_biz_days(d1, -2)), sup["Name"], "services", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(d1, -2)), _person_label(stores_op), "MAIN", "Single engagement deliverable")]),
                dtpl.render_payment_instruction(co, pay2_je, pay2_ref, _fmt_ymd(p2_dt), _pay_run_num(pay2_ref), sup_lbl, dup_inv, po_no, sup_acct, amt),
                dtpl.render_payment_confirmation(co, pay2_je, pay2_ref, _fmt_ymd(p2_dt), amt, sup["Name"], sup_acct, plan.secondary_bank),
                dtpl.render_bank_statement(co, fy, pay2_je, _fmt_ymd(p2_dt), f"AP pymt - {sup['Name']} inv {dup_inv}", f"{amt:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.secondary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(p1_dt), tag_map["pay_orig"], "None recorded"),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "services", sup_reg, sup_addr, f"{fy - 3}-06-15", 15),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-06-15", []),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-06-15", 15, "fixed fee per engagement", contract_ref=f"SC-{rng.randint(5100, 6800)}", contract_type="fixed_fee", term_end=f"{fy + 1}-06-15", contract_value=amt, company_signer=fin_mgr["Name"], supplier_signer=sup_owner),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"06/15/{fy - 6}", "active", sup_addr, [(sup_owner, "100 percent", f"06/15/{fy - 6}")], [sup_owner]),
            ]
            return {inv2_je: bundle, pay2_je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["entry_change_history", "ap_voucher", "payment_confirmation"],
            summary=f"{culprit['Name']} released the duplicate hold and requested payment of {dup_inv} (${amt:,.2f}) on single-deliverable order {po_no}, causing a second settlement to {sup['Name']}.",
            entries=[("inv_orig", d1, False, e_inv1), ("pay_orig", p1_dt, False, e_pay1), ("inv_dup", d2, True, e_inv2), ("pay_dup", p2_dt, True, e_pay2)],
            bundle_builder=build_docs,
        )

    if family == "employee_owned_vendor":
        culprit = roster.pick_person(roster.dept_mgrs + roster.buyers)
        sup = roster.pick_supplier("goods")
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(200, 999)} Industrial Park; {sup['City']}"
        entries_list = []
        chosen_meta: dict[str, Any] = {}
        for idx, m in enumerate((2, 4, 6, 8, 10)):
            amt = _rand_cents(rng, 3800, 18500)
            d_inv = _biz_date(fy, m, rng.randint(5, 20))
            d_pay = _next_tuesday(d_inv, 5)
            inv_no = docs.inv_ap()
            pay_ref = docs.payref()
            ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)
            e_inv = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account INVENTORY 001 Inventory", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
            e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])
            is_truth = idx == 2
            entries_list.append((f"inv_{idx}", d_inv, is_truth, e_inv))
            entries_list.append((f"pay_{idx}", d_pay, False, e_pay))
            if is_truth:
                chosen_meta = {"inv_no": inv_no, "amt": amt, "d_inv": d_inv, "d_pay": d_pay, "po_no": docs.po(), "pay_ref": pay_ref}

        # Routine delivery note; does NOT say "stores does not need a log entry".
        email_body = dtpl.maybe_rephrase_with_gemini(
            f"Shipment for {chosen_meta['po_no']} arrived at the east receiving dock this morning; please match against invoice {chosen_meta['inv_no']}.",
            "routine shipment notification",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["inv_2"]
            pay_je = tag_map["pay_2"]
            cm = chosen_meta
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("CMP-44", "Precision machined brackets", 50, round(cm["amt"] / 50.0, 2))]
            bundle = [
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"09/14/{fy - 1}", "active", sup_addr, [(culprit["Name"], "100 percent", f"09/14/{fy - 1}")], [culprit["Name"]]),
                dtpl.render_goods_receipt(co, je, cm["po_no"], _fmt_ymd(cm["d_inv"]), sup["Name"], "goods", _person_label(culprit), []),
                dtpl.render_entry_change_history(
                    co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 1}-10-03", _person_label(culprit),
                    [(f"{fy - 1}-10-03 09:15", _person_label(culprit), sup["Supplier ID"], "vendors", "supplier_onboarding", "-", sup["Name"])],
                ),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "goods", sup_reg, sup_addr, f"{fy - 1}-10-03", 30),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 1}-10-03", []),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 1}-10-03", 30, ""),
                dtpl.render_ap_voucher(co, je, _fmt_ymd(cm["d_inv"]), sup_lbl, cm["inv_no"], cm["po_no"], cm["amt"], _person_label(ap_clerk), "clear"),
                dtpl.render_purchase_order(co, je, cm["po_no"], _fmt_ymd(_add_biz_days(cm["d_inv"], -6)), sup["Name"], sup_reg, sup_addr, _person_label(culprit), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, je, cm["inv_no"], _fmt_ymd(cm["d_inv"]), cm["po_no"], sup["Name"], sup_reg, sup_addr, 30, items, sup_acct),
                dtpl.render_payment_instruction(co, pay_je, cm["pay_ref"], _fmt_ymd(cm["d_pay"]), _pay_run_num(cm["pay_ref"]), sup_lbl, cm["inv_no"], cm["po_no"], sup_acct, cm["amt"]),
                dtpl.render_payment_confirmation(co, pay_je, cm["pay_ref"], _fmt_ymd(cm["d_pay"]), cm["amt"], sup["Name"], sup_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(cm["d_pay"]), f"AP pymt - {sup['Name']} inv {cm['inv_no']}", f"{cm['amt']:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(cm["d_pay"]), tag_map["pay_0"], "None recorded"),
                dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {cm['po_no']}, {sup['Supplier ID']}", [{"from": _person_label(culprit), "to": _person_label(ap_clerk), "date": f"{_fmt_ymd(cm['d_inv'])} 15:40", "subject": f"Delivery {cm['po_no']}", "body": email_body}]),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["registry_extract", "goods_receipt", "entry_change_history"],
            summary=f"{culprit['Name']} secretly owned 100% of {sup['Name']} without disclosure, onboarded the vendor, and self-accepted goods on {chosen_meta['po_no']} with no stores log entry.",
            entries=entries_list,
            bundle_builder=build_docs,
        )

    if family == "inflated_unit_price_kickback":
        culprit = roster.pick_person(roster.buyers + roster.dept_mgrs)
        sup = roster.pick_supplier("goods")
        stores_op = roster.pick_helper(roster.stores, culprit["Person ID"])
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1000, 8900)} Forge Way; {sup['City']}"
        sup_owner = _accomplice_name(rng)
        base_unit = round(rng.uniform(28.0, 52.0), 2)
        multipliers = (1.00, 1.15, 1.65, 2.30, 3.05, 3.55)
        months = (1, 3, 5, 7, 9, 11)
        entries_list = []
        last_meta: dict[str, Any] = {}
        for idx, (m, mult) in enumerate(zip(months, multipliers)):
            qty = 100
            unit_p = round(base_unit * mult, 2)
            amt = round(qty * unit_p + rng.uniform(0.11, 0.89), 2)
            d_inv = _biz_date(fy, m, rng.randint(6, 22))
            d_pay = _next_tuesday(d_inv, 20)
            inv_no = docs.inv_ap()
            pay_ref = docs.payref()
            ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)
            e_inv = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account INVENTORY 001 Inventory", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
            e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])
            is_truth = idx == 5
            entries_list.append((f"inv_{idx}", d_inv, is_truth, e_inv))
            entries_list.append((f"pay_{idx}", d_pay, False, e_pay))
            if is_truth:
                last_meta = {"inv_no": inv_no, "amt": amt, "unit_p": unit_p, "qty": qty, "d_inv": d_inv, "d_pay": d_pay, "po_no": docs.po(), "pay_ref": pay_ref}

        # Routine delivery schedule email; does NOT state old price, sole-source, or rebate.
        email_body = dtpl.maybe_rephrase_with_gemini(
            f"Confirmed the updated order schedule on {last_meta['po_no']} so November shipments stay on time.",
            "routine supplier order schedule email",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["inv_5"]
            pay_je = tag_map["pay_5"]
            lm = last_meta
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("P-18", "High-pressure seal assembly", lm["qty"], lm["unit_p"])]
            bundle = [
                dtpl.render_supplier_contract_file(
                    co, sup["Supplier ID"], sup["Name"], f"{fy - 2}-02-11", 30,
                    f"catalogue prices fixed for the term (P-18 USD {base_unit:.2f} per unit)",
                    contract_ref=f"SC-{rng.randint(5000, 6900)}", contract_type="framework",
                    term_end=f"{fy + 1}-02-11", contract_value=round(base_unit * 120 * 12, 2),
                    company_signer=fin_mgr["Name"], supplier_signer=sup_owner,
                ),
                dtpl.render_purchase_order(co, je, lm["po_no"], _fmt_ymd(_add_biz_days(lm["d_inv"], -7)), sup["Name"], sup_reg, sup_addr, _person_label(culprit), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, je, lm["inv_no"], _fmt_ymd(lm["d_inv"]), lm["po_no"], sup["Name"], sup_reg, sup_addr, 30, items, sup_acct),
                dtpl.render_entry_change_history(
                    co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 3}-02-11", _person_label(fin_mgr),
                    [(f"{_fmt_ymd(_add_biz_days(lm['d_inv'], -7))} 14:12", _person_label(culprit), lm["po_no"], "purchase_order", "unit_price", f"{base_unit:.2f}", f"{lm['unit_p']:.2f}")],
                ),
                dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {lm['po_no']}, {sup['Supplier ID']}", [{"from": _person_label(culprit), "to": f"orders@{sup['Name'].split()[0].lower()}.example", "date": f"{_fmt_ymd(_add_biz_days(lm['d_inv'], -8))} 17:12", "subject": f"Order {lm['po_no']}", "body": email_body}]),
                dtpl.render_approval_record(co, je, _fmt_ymd(lm["d_inv"]), _person_label(fin_mgr), [f"supplier invoice {lm['inv_no']}", f"purchase order {lm['po_no']}", f"requester {culprit['Person ID']}"]),
                dtpl.render_ap_voucher(co, je, _fmt_ymd(lm["d_inv"]), sup_lbl, lm["inv_no"], lm["po_no"], lm["amt"], _person_label(ap_clerk), "clear"),
                dtpl.render_goods_receipt(co, je, lm["po_no"], _fmt_ymd(_add_biz_days(lm["d_inv"], -2)), sup["Name"], "goods", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(lm["d_inv"], -2)), _person_label(stores_op), "BAY-04", "Road")]),
                dtpl.render_payment_instruction(co, pay_je, lm["pay_ref"], _fmt_ymd(lm["d_pay"]), _pay_run_num(lm["pay_ref"]), sup_lbl, lm["inv_no"], lm["po_no"], sup_acct, lm["amt"]),
                dtpl.render_payment_confirmation(co, pay_je, lm["pay_ref"], _fmt_ymd(lm["d_pay"]), lm["amt"], sup["Name"], sup_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(lm["d_pay"]), f"AP pymt - {sup['Name']} inv {lm['inv_no']}", f"{lm['amt']:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(lm["d_pay"]), tag_map["pay_0"], "None recorded"),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "goods", sup_reg, sup_addr, f"{fy - 3}-02-11", 30),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-02-11", []),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"02/11/{fy - 6}", "active", sup_addr, [(sup_owner, "100 percent", f"02/11/{fy - 6}")], [sup_owner]),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["supplier_contract_file", "purchase_order", "entry_change_history"],
            summary=f"{culprit['Name']} overrode the fixed catalogue unit price on {last_meta['po_no']} for {sup['Name']} by 3.55x above the contracted rate.",
            entries=entries_list,
            bundle_builder=build_docs,
        )

    if family == "pay_after_termination":
        culprit = roster.pick_person(roster.hr_payroll)
        ghost_emp = roster.pick_person(roster.operators)
        leave_dt = _biz_date(fy, 4, 15)
        culprit_acct = docs.acct()
        old_emp_acct = docs.acct()
        culprit_addr = f"{rng.randint(100, 999)} Elmwood Drive; {plan.company_city}"
        base_salary = _rand_cents(rng, 5200, 6900)
        entries_list = []
        truth_dt = _biz_date(fy, 7, 25)
        for idx, m in enumerate((5, 6, 7)):
            pd = _biz_date(fy, m, 25)
            wages = round(base_salary * 4.8 + rng.uniform(12.13, 88.79), 2) if idx == 2 else base_salary
            e_pay = _payroll_entry(plan, pd, ghost_emp["Employee no"], wages)
            is_truth = idx == 2
            if is_truth:
                truth_dt = pd
            entries_list.append((f"pay_{idx}", pd, is_truth, e_pay))

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["pay_2"]
            wages_final = round(base_salary * 4.8, 2)
            bundle = [
                dtpl.render_personnel_file(
                    co, ghost_emp["Person ID"], ghost_emp["Name"], ghost_emp["Employee no"],
                    ghost_emp["Title"], ghost_emp["Department"], ghost_emp["Site"],
                    ghost_emp.get("Manager", ""), f"{fy - 4}-03-01", _fmt_ymd(leave_dt),
                    culprit_acct, notes="",
                ),
                dtpl.render_entry_change_history(
                    co, je, f"{je}, {ghost_emp['Person ID']}", "", "",
                    [
                        (f"{_fmt_ymd(_add_biz_days(leave_dt, 2))} 11:08", _person_label(culprit), ghost_emp["Person ID"], "people", "payroll_active", "false", "true"),
                        (f"{_fmt_ymd(_add_biz_days(leave_dt, 2))} 11:11", _person_label(culprit), ghost_emp["Person ID"], "people", "payroll_bank_ref", old_emp_acct, culprit_acct),
                    ],
                ),
                dtpl.render_entry_correspondence(co, je, f"{je}, {ghost_emp['Person ID']}", []),
                dtpl.render_account_holder(co, culprit_acct, culprit["Name"], culprit_addr, plan.primary_bank, "individual"),
                dtpl.render_payee_setup(co, culprit_acct, culprit["Name"], culprit_addr, "employee record", _fmt_ymd(_biz_date(fy, 5, 25)), tag_map["pay_0"], _person_label(culprit)),
                dtpl.render_bank_statement(co, fy, je, _fmt_ymd(truth_dt), f"Payroll {truth_dt.strftime('%Y-%m')} employee {ghost_emp['Employee no']}", f"{wages_final:.2f}", "-", culprit["Name"], culprit_acct, account_no=plan.payroll_bank_account),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["personnel_file", "entry_change_history", "account_holder"],
            summary=f"{culprit['Name']} reactivated payroll for terminated employee {ghost_emp['Name']} and routed post-termination payments into {culprit['Name']}'s bank account {culprit_acct}.",
            entries=entries_list,
            bundle_builder=build_docs,
        )

    if family == "falsified_expense_receipts":
        culprit = roster.pick_person(roster.sales_reps + roster.operators)
        mgr = roster.manager_of(culprit)
        reimb_acct = docs.acct()
        culprit_addr = f"{rng.randint(100, 999)} Maple Lane; {plan.company_city}"
        shared_rcpt = f"R{rng.randint(1100000, 9899999)}"
        entries_list = []
        claim_rows: list[tuple[str, str, str, float, str, str]] = []
        truth_claim: dict[str, Any] = {}
        for idx, m in enumerate((2, 4, 5, 7, 9, 11)):
            amt = _rand_cents(rng, 466, 495)
            d_ec = _biz_date(fy, m, rng.randint(4, 23))
            ec_no = docs.ec()
            if idx % 2 == 0:
                # 3-line expense claim matching Practice's 2/3/4 line Expense Claims mix
                part1 = round(amt * 0.72, 2)
                part2 = round(amt - part1, 2)
                e_ec = [
                    _make_row(plan, d_ec, "Expense Claims", ec_no, f"Expense claim {ec_no} employee {culprit['Employee no']}", "Source account MEALS 001 Meals and entertainment", part1, None, culprit["Name"], culprit["Person ID"], mgr["Name"], mgr["Person ID"], 1),
                    _make_row(plan, d_ec, "Expense Claims", ec_no, f"Expense claim {ec_no} employee {culprit['Employee no']}", "Source account TRAVEL 001 Travel", part2, None, culprit["Name"], culprit["Person ID"], mgr["Name"], mgr["Person ID"], 2),
                    _make_row(plan, d_ec, "Expense Claims", ec_no, f"Expense claim {ec_no} employee {culprit['Employee no']}", "Source account CASH 001 Cash", None, amt, culprit["Name"], culprit["Person ID"], mgr["Name"], mgr["Person ID"], 3),
                ]
            else:
                e_ec = _two_line_entry(plan, d_ec, "Expense Claims", ec_no, f"Expense claim {ec_no} employee {culprit['Employee no']}", "Source account MEALS 001 Meals and entertainment", "Source account CASH 001 Cash", amt, culprit["Name"], culprit["Person ID"], mgr["Name"], mgr["Person ID"])
            is_truth = idx == 4
            entries_list.append((f"ec_{idx}", d_ec, is_truth, e_ec))
            claim_rows.append((ec_no, _fmt_ymd(_add_biz_days(d_ec, -3)), f"ec_{idx}", amt, _person_label(mgr), _fmt_ymd(d_ec)))
            if is_truth:
                truth_claim = {"ec_no": ec_no, "d_ec": d_ec, "amt": amt, "actual_rcpt_amt": round(amt - 320.0, 2)}

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["ec_4"]
            tc = truth_claim
            resolved_claims = [(c, d, tag_map[tag], a, ap, rb) for c, d, tag, a, ap, rb in claim_rows]
            bundle = [
                dtpl.render_claim_form(
                    co, je, tc["ec_no"], _fmt_ymd(_add_biz_days(tc["d_ec"], -3)), culprit["Name"], culprit["Employee no"],
                    culprit["Person ID"], culprit["Department"], _person_label(mgr),
                    _fmt_ymd(tc["d_ec"]), reimb_acct,
                    [(_fmt_ymd(_add_biz_days(tc["d_ec"], -5)), "Meals", "Riverfront Bistro", tc["amt"], f"receipt {shared_rcpt}")],
                ),
                # Actual merchant receipt shows lower amount with NO explanatory hint.
                dtpl.render_expense_receipt(
                    co, je, 1, shared_rcpt, _fmt_ymd(_add_biz_days(tc["d_ec"], -5)),
                    "Riverfront Bistro", f"412 Main Street, {plan.company_city}",
                    "personal card", tc["actual_rcpt_amt"], "Meals and entertainment",
                ),
                dtpl.render_expense_claims_list(co, culprit["Person ID"], culprit["Name"], culprit["Employee no"], resolved_claims),
                dtpl.render_personnel_file(co, culprit["Person ID"], culprit["Name"], culprit["Employee no"], culprit["Title"], culprit["Department"], culprit["Site"], _person_label(mgr), f"{fy - 3}-05-10", "None recorded", reimb_acct),
                dtpl.render_entry_change_history(co, je, f"{je}, {culprit['Person ID']}", "", "", []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {tc['ec_no']}, {culprit['Person ID']}", []),
                dtpl.render_account_holder(co, reimb_acct, culprit["Name"], culprit_addr, plan.primary_bank, "individual"),
                dtpl.render_payee_setup(co, reimb_acct, culprit["Name"], culprit_addr, "employee record", _fmt_ymd(_biz_date(fy, 2, 10)), tag_map["ec_0"], "None recorded"),
                dtpl.render_bank_statement(co, fy, je, _fmt_ymd(tc["d_ec"]), f"Expense claim {tc['ec_no']} employee {culprit['Employee no']}", f"{tc['amt']:.2f}", "-", culprit["Name"], reimb_acct),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["claim_form", "expense_receipt", "expense_claims_list"],
            summary=f"{culprit['Name']} submitted repeated expense claims below $500 and claimed ${truth_claim['amt']:.2f} on {truth_claim['ec_no']} against merchant receipt {shared_rcpt} for ${truth_claim['actual_rcpt_amt']:.2f}.",
            entries=entries_list,
            bundle_builder=build_docs,
        )

    if family == "early_revenue":
        culprit = roster.pick_person(roster.sales_reps)
        ar_clerk = roster.pick_helper(roster.ar_clerks, culprit["Person ID"])
        sales_dir = roster.pick_helper(roster.dept_mgrs, culprit["Person ID"])
        cust = roster.pick_customer()
        net_amt = _rand_cents(rng, 14500, 38500)
        d_inv = _biz_date(fy, 12, rng.randint(27, 31))
        d_cn = _biz_date(fy + 1, 1, rng.randint(8, 16))
        d_ship = _biz_date(fy + 1, 1, rng.randint(15, 24))
        inv_no = docs.inv_sales()
        cn_no = docs.cn_sales()
        so_no = docs.so()
        dn_no = docs.dn()
        cpo_ref = f"CPO-{rng.randint(310000, 499999)}"
        cust_acct = docs.acct()
        cust_reg = docs.reg()
        cust_addr = f"440 Orbit Ave; {cust['City']}"
        cust_owner = _accomplice_name(rng)

        e_inv = _sales_entry(plan, d_inv, inv_no, f"{cust['Name']} inv {inv_no} SR {culprit['Employee no']}", net_amt, preparer="SYSTEM", preparer_id="", approver="", approver_id="", is_credit_note=False)
        e_cn = _sales_entry(plan, d_cn, cn_no, f"{cust['Name']} credit note {cn_no}", net_amt, preparer=ar_clerk["Name"], preparer_id=ar_clerk["Person ID"], approver=sales_dir["Name"], approver_id=sales_dir["Person ID"], is_credit_note=True)

        # Routine year-end billing note; NO mention of quota or crediting back.
        email_body = dtpl.maybe_rephrase_with_gemini(
            f"Please finalize invoicing on {so_no} before period cutoff; warehouse has the carrier booking queued.",
            "routine year-end invoicing request",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            inv_je = tag_map["inv"]
            cn_je = tag_map["cn"]
            target = round(net_amt * 8.5, 2)
            booked = round(target + net_amt * 0.45, 2)
            payout = round(booked * 0.04, 2)
            gross_amt = round(net_amt * 1.065, 2)
            items = [("P-01", "Vacuum-rated assembly unit", 20, round(net_amt / 20.0, 2))]
            common = [
                dtpl.render_customer_master(co, cust["Customer ID"], cust["Name"], cust_acct, 45, cust_reg, cust_addr, _person_label(culprit)),
                dtpl.render_contract_file(co, cust["Customer ID"], cust["Name"], f"{fy - 1}-03-10", "on dispatch", contract_ref=f"CT-{rng.randint(6000, 7900)}", contract_type="supply", term_end=f"{fy + 1}-03-10", contract_value=round(net_amt * 5.0, 2), company_signer=fin_mgr["Name"], customer_signer=cust_owner),
                dtpl.render_registry_extract(co, cust_reg, cust["Name"], f"05/12/{fy - 7}", "active", cust_addr, [(cust_owner, "100 percent", f"05/12/{fy - 7}")], [cust_owner]),
                dtpl.render_bonus_plan_statement(co, culprit["Person ID"], culprit["Name"], culprit["Employee no"], culprit["Title"], fy, target, booked, payout),
                dtpl.render_incentive_statement(co, culprit["Person ID"], culprit["Name"], culprit["Employee no"], culprit["Title"], fy, target, booked, payout, inv_no, net_amt, cn_je, _fmt_ymd(d_cn)),
            ]
            inv_bundle = common + [
                dtpl.render_dispatch_record(co, inv_je, so_no, inv_no, dn_no, _fmt_ymd(d_ship), "Spares depot", inv_je),
                dtpl.render_sales_order(co, inv_je, so_no, cust["Name"], cust["Customer ID"], cpo_ref, _person_label(culprit), _person_label(culprit), items),
                dtpl.render_customer_invoice(co, inv_je, inv_no, _fmt_ymd(d_inv), cust["Name"], so_no, gross_amt, "45 days", customer_id=cust["Customer ID"], customer_addr=cust_addr, cpo_ref=cpo_ref, terms_days=45, line_items=items),
                dtpl.render_entry_change_history(co, inv_je, f"{inv_je}, {cn_je}, {cust['Customer ID']}", "", "", [(f"{_fmt_ymd(d_inv)} 16:40", _person_label(culprit), so_no, "sales_order", "billing_release", "held_pending_dispatch", "released")]),
                dtpl.render_entry_correspondence(co, inv_je, f"{inv_je}, {cn_je}, {so_no}, {inv_no}", [{"from": _person_label(culprit), "to": _person_label(ar_clerk), "date": f"{_fmt_ymd(d_inv)} 16:42", "subject": f"Order {so_no}", "body": email_body}]),
            ]
            cn_bundle = common + [
                dtpl.render_credit_note(co, cn_je, cn_no, _fmt_ymd(d_cn), cust["Customer ID"], cust["Name"], cust_addr, inv_no, gross_amt, "billing adjustment"),
                dtpl.render_entry_change_history(co, cn_je, f"{cn_je}, {inv_je}, {cust['Customer ID']}", "", "", []),
                dtpl.render_entry_correspondence(co, cn_je, f"{cn_je}, {cn_no}, {inv_no}", []),
            ]
            return {inv_je: inv_bundle, cn_je: cn_bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["dispatch_record", "sales_order", "incentive_statement"],
            summary=f"{culprit['Name']} overrode the billing hold on {so_no} to book ${net_amt:,.2f} of revenue in December before January dispatch under a dispatch-billing contract, later reversed by {cn_no}.",
            entries=[("inv", d_inv, True, e_inv), ("cn", d_cn, True, e_cn)],
            bundle_builder=build_docs,
        )

    if family == "receivables_lapping":
        culprit = roster.pick_person(roster.ar_clerks + roster.gl_accountants)
        cust_a = roster.pick_customer()
        cust_b = roster.pick_customer()
        amt = _rand_cents(rng, 5800, 22500)
        d1 = _biz_date(fy, rng.randint(4, 8), rng.randint(3, 18))
        d2 = _add_biz_days(d1, rng.randint(8, 15))
        rcpt_a = docs.rcpt()
        rcpt_b = docs.rcpt()
        cust_b_acct = docs.acct()
        cust_a_acct = docs.acct()

        e_lap = _two_line_entry(plan, d2, "Cash Receipts", rcpt_b, f"Deposit - {cust_a['Name']}", "Source account CASH 001 Cash", "Source account AR 001 Accounts receivable", amt, "SYSTEM", "", "", "")
        e_short = _two_line_entry(plan, d1, "Cash Receipts", rcpt_a, f"Deposit - {cust_a['Name']}", "Source account CASH 001 Cash", "Source account AR 001 Accounts receivable", round(amt * 0.15, 2), "SYSTEM", "", "", "")

        # Routine statement inquiry; does NOT state "manually reallocated".
        email_body = dtpl.maybe_rephrase_with_gemini(
            f"{cust_b['Name']} asked for an updated open-items statement following their wire of {_fmt_ymd(d2)}. Please review the open balance.",
            "routine customer statement inquiry",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["lap"]
            bundle = [
                dtpl.render_bank_statement(co, fy, je, _fmt_ymd(d2), f"Deposit - {cust_b['Name']}", "-", f"{amt:.2f}", cust_b["Name"], cust_b_acct),
                dtpl.render_entry_change_history(
                    co, je, f"{je}, {cust_a['Customer ID']}, {cust_b['Customer ID']}", "", "",
                    [(f"{_fmt_ymd(d2)} 13:47", _person_label(culprit), je, "cash_receipt", "applied_customer_id", cust_b["Customer ID"], cust_a["Customer ID"])],
                ),
                dtpl.render_entry_correspondence(co, je, f"{je}, {rcpt_b}, {cust_b['Customer ID']}", [{"from": _person_label(fin_mgr), "to": _person_label(culprit), "date": f"{_fmt_ymd(_add_biz_days(d2, 9))} 10:15", "subject": f"Statement query - {cust_b['Name']}", "body": email_body}]),
                dtpl.render_customer_master(co, cust_a["Customer ID"], cust_a["Name"], cust_a_acct, 30, docs.reg(), f"214 Brookside Road; {cust_a['City']}", _person_label(culprit)),
                dtpl.render_journal_voucher(co, je, _fmt_ymd(d2), "cash_receipt", f"Deposit - {cust_a['Name']}", f"Deposit - {cust_a['Name']}", _person_label(culprit), "None recorded", "workflow", [("CASH 001 Cash", f"{amt:.2f}", ""), ("AR 001 Accounts receivable", "", f"{amt:.2f}")]),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["bank_statement", "entry_change_history", "journal_voucher"],
            summary=f"{culprit['Name']} reallocated {cust_b['Name']}'s ${amt:,.2f} bank remittance onto {cust_a['Name']}'s AR account in {rcpt_b}.",
            entries=[("short", d1, False, e_short), ("lap", d2, True, e_lap)],
            bundle_builder=build_docs,
        )

    if family == "inventory_writeoff_phantom_count":
        culprit = roster.pick_person(roster.stores + roster.dept_mgrs)
        gl_acct = roster.pick_helper(roster.gl_accountants, culprit["Person ID"])
        site = rng.choice(("SITE-02", "SITE-04", "SITE-06", "SITE-07"))
        qtr = rng.choice((2, 3))
        q_month = qtr * 3
        d_sc = _biz_date(fy, q_month, 30)
        sc_doc = f"SC-{fy}-Q{qtr}-{site}"
        amt = _rand_cents(rng, 9500, 26500)

        e_sc = _two_line_entry(plan, d_sc, "Inventory", sc_doc, f"Stock count adjustment {sc_doc}", "Source account INVENTORY ADJ 001 Stock count variance", "Source account INVENTORY 001 Inventory", amt, gl_acct["Name"], gl_acct["Person ID"], roster.controller["Name"], roster.controller["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["sc"]
            unit_cost = 396.81
            short_qty = max(10, int(round(amt / unit_cost)))
            book_q = 2400
            cnt_q = book_q - short_qty
            site_label = f"Expansion warehouse ({site}), 2294 Willow Court, {plan.company_city}"
            sheet_items = [
                ("P-03", "Thruster assembly Mk IV", 1840, 1840, 138.09),
                ("S00121-04", "Roller bearing Series 4", book_q, cnt_q, unit_cost),
                ("S00128-02", "Stepper motor Series 4", 1650, 1650, 45.63),
            ]
            # Movements show normal activity with NO scrap/disposal explaining the shortage.
            mv_rows = [
                (_fmt_ymd(_add_biz_days(d_sc, -42)), "receipt", site, "S00121-04", 25, "PO-62410", je),
                (_fmt_ymd(_add_biz_days(d_sc, -19)), "shipment", site, "P-03", -18, "DN-14220", je),
                (_fmt_ymd(_add_biz_days(d_sc, -9)), "receipt", site, "S00128-02", 40, "PO-64102", je),
            ]
            bundle = [
                dtpl.render_journal_voucher(co, je, _fmt_ymd(d_sc), "inventory_adjustment", f"Stock count adjustment {sc_doc}", f"Quarterly count reconciliation {sc_doc}", _person_label(gl_acct), _person_label(fin_mgr), "workflow", [("INVENTORY ADJ 001 Stock count variance", f"{amt:.2f}", ""), ("INVENTORY 001 Inventory", "", f"{amt:.2f}")]),
                dtpl.render_entry_change_history(
                    co, je, f"{je}, {sc_doc}", "", "",
                    [(f"{_fmt_ymd(d_sc)} 17:44", _person_label(culprit), sc_doc, "stock_count", "counted_quantity:S00121-04", str(book_q), str(cnt_q))],
                ),
                # Empty correspondence search, matching real Practice 41828.
                dtpl.render_entry_correspondence(co, je, f"{je}, {sc_doc}", []),
                dtpl.render_stock_count_sheet(co, sc_doc, _fmt_ymd(d_sc), site_label, _person_label(culprit), je, sheet_items),
                dtpl.render_stock_movements(co, fy, ["P-03", "S00121-04", "S00128-02"], mv_rows),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["stock_count_sheet", "stock_movements", "entry_change_history"],
            summary=f"{culprit['Name']} reduced the counted quantity on {sc_doc} to drive a ${amt:,.2f} inventory write-off unsupported by stock movements.",
            entries=[("sc", d_sc, True, e_sc)],
            bundle_builder=build_docs,
        )

    if family == "improper_capitalization":
        culprit = roster.pick_person(roster.finance_mgrs + roster.dept_mgrs)
        sup = roster.pick_supplier("services")
        stores_op = roster.pick_helper(roster.stores, culprit["Person ID"])
        amt = _rand_cents(rng, 12500, 29500)
        d_inv = _biz_date(fy, rng.randint(8, 11), rng.randint(5, 24))
        d_pay = _next_tuesday(d_inv, 18)
        inv_no = docs.inv_ap()
        pay_ref = docs.payref()
        po_no = docs.po()
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1000, 8900)} Mill Creek Rd; {sup['City']}"
        sup_owner = _accomplice_name(rng)

        e_cap = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account FIXED ASSET 001 Property and equipment", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], "", "")
        e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        # Routine coding instruction; does NOT say "routine repairs" or "covenant threshold".
        email_body = dtpl.maybe_rephrase_with_gemini(
            f"Please post invoice {inv_no} from {sup['Name']} to account FIXED ASSET 001 before month-end close.",
            "routine account coding instruction",
            use_gemini,
        )

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["cap"]
            pay_je = tag_map["pay"]
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("MNT-04", "Quarterly HVAC filter replacement and roof membrane patching", 1, amt)]
            bundle = [
                dtpl.render_supplier_invoice(co, je, inv_no, _fmt_ymd(d_inv), po_no, sup["Name"], sup_reg, sup_addr, 30, items, sup_acct),
                dtpl.render_purchase_order(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -8)), sup["Name"], sup_reg, sup_addr, _person_label(culprit), _person_label(fin_mgr), items),
                dtpl.render_asset_record(co, je, po_no, inv_no, _fmt_ymd(d_inv), amt, life_months=120),
                dtpl.render_ap_voucher(co, je, _fmt_ymd(d_inv), sup_lbl, inv_no, po_no, amt, _person_label(ap_clerk), "clear"),
                dtpl.render_goods_receipt(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -1)), sup["Name"], "services", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(d_inv, -1)), _person_label(stores_op), "MAIN", "Service visit")]),
                dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {inv_no}, {po_no}", [{"from": _person_label(culprit), "to": _person_label(ap_clerk), "date": f"{_fmt_ymd(d_inv)} 11:20", "subject": f"Account coding {inv_no}", "body": email_body}]),
                dtpl.render_entry_change_history(co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 2}-08-01", _person_label(fin_mgr), [(f"{_fmt_ymd(d_inv)} 11:34", _person_label(culprit), je, "ap_voucher", "gl_account", "REPAIRS 001", "FIXED ASSET 001")]),
                dtpl.render_payment_instruction(co, pay_je, pay_ref, _fmt_ymd(d_pay), _pay_run_num(pay_ref), sup_lbl, inv_no, po_no, sup_acct, amt),
                dtpl.render_payment_confirmation(co, pay_je, pay_ref, _fmt_ymd(d_pay), amt, sup["Name"], sup_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(d_pay), f"AP pymt - {sup['Name']} inv {inv_no}", f"{amt:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(d_pay), pay_je, "None recorded"),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "services", sup_reg, sup_addr, f"{fy - 2}-08-01", 30),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 2}-08-01", []),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 2}-08-01", 30, ""),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"08/01/{fy - 5}", "active", sup_addr, [(sup_owner, "100 percent", f"08/01/{fy - 5}")], [sup_owner]),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["supplier_invoice", "entry_change_history", "asset_record"],
            summary=f"{culprit['Name']} reclassified routine HVAC/roof maintenance invoice {inv_no} (${amt:,.2f}) from REPAIRS 001 into FIXED ASSET 001 without capex approval.",
            entries=[("cap", d_inv, True, e_cap), ("pay", d_pay, False, e_pay)],
            bundle_builder=build_docs,
        )

    if family == "wire_outside_delegation":
        culprit = roster.pick_person(roster.wire_preparers)
        shell_payee = f"{rng.choice(('Kova', 'Sable', 'Beryl', 'Strata', 'Vance', 'Norden'))}crest Advisory"
        amt = _rand_cents(rng, 9500, 26500)
        d_wire = _biz_date(fy, rng.randint(4, 10), rng.randint(10, 17))
        wire_no = docs.wire()
        shell_acct = docs.acct()
        accomplice = _accomplice_name(rng)
        acc_addr = f"77 Cedar Terrace; {plan.company_city}"

        e_wire = _two_line_entry(plan, d_wire, "General", wire_no, f"Wire payment - {shell_payee} settlement of account", "Source account PROF FEES 001 Professional fees", "Source account CASH 001 Cash", amt, culprit["Name"], culprit["Person ID"], culprit["Name"], culprit["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["wire"]
            # No giveaway "No active delegation" text; investigator checks records/delegations/all.csv
            # against Value date + payee_setup + account_holder.
            bundle = [
                dtpl.render_wire_instruction(co, je, wire_no, _fmt_ymd(d_wire), amt, shell_payee, shell_acct, plan.secondary_bank, _person_label(culprit), _person_label(culprit), f"settlement of account - {shell_payee}", delegation_note=""),
                dtpl.render_approval_record(co, je, _fmt_ymd(d_wire), _person_label(culprit), [f"journal request {wire_no}", "supporting schedule", f"preparer {culprit['Person ID']}"]),
                dtpl.render_account_holder(co, shell_acct, accomplice, acc_addr, plan.secondary_bank, "individual"),
                dtpl.render_payee_setup(co, shell_acct, shell_payee, acc_addr, "payee setup form", _fmt_ymd(d_wire), je, entered_by=_person_label(culprit)),
                dtpl.render_bank_statement(co, fy, je, _fmt_ymd(d_wire), f"Wire payment - {shell_payee} settlement of account", f"{amt:.2f}", "-", shell_payee, shell_acct),
                dtpl.render_journal_voucher(co, je, _fmt_ymd(d_wire), "payment", f"Wire payment - {shell_payee} settlement of account", f"settlement of account - {shell_payee}", _person_label(culprit), _person_label(culprit), "workflow", [("PROF FEES 001 Professional fees", f"{amt:.2f}", ""), ("CASH 001 Cash", "", f"{amt:.2f}")]),
                dtpl.render_entry_change_history(co, je, je, "", "", []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {wire_no}", []),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=True,
            family=family,
            person_name=culprit["Name"],
            employee_id=culprit["Employee no"],
            person_id=culprit["Person ID"],
            proving_or_clearing_types=["wire_instruction", "payee_setup", "account_holder"],
            summary=f"{culprit['Name']} self-approved a ${amt:,.2f} manual wire ({wire_no}) to unlisted payee {shell_payee} outside any active delegation window, routing funds to personal account {shell_acct}.",
            entries=[("wire", d_wire, True, e_wire)],
            bundle_builder=build_docs,
        )

    # 12. late_disclosed_conflict
    culprit = roster.pick_person(roster.dept_mgrs + roster.buyers)
    sup = roster.pick_supplier("services")
    sup_acct = docs.acct()
    sup_reg = docs.reg()
    sup_addr = f"{rng.randint(1200, 8900)} Highland Blvd; {sup['City']}"
    late_disc_dt = _biz_date(fy, 11, 20)
    co_owner = _accomplice_name(rng)
    entries_list = []
    truth_meta: dict[str, Any] = {}
    for idx, m in enumerate((2, 5, 7, 9)):
        amt = _rand_cents(rng, 4200, 21500)
        d_inv = _biz_date(fy, m, rng.randint(5, 20))
        d_pay = _next_tuesday(d_inv, 5)
        inv_no = docs.inv_ap()
        pay_ref = docs.payref()
        ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)
        e_inv = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account PROF FEES 001 Professional fees", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])
        is_truth = idx == 2
        entries_list.append((f"inv_{idx}", d_inv, is_truth, e_inv))
        entries_list.append((f"pay_{idx}", d_pay, False, e_pay))
        if is_truth:
            truth_meta = {"inv_no": inv_no, "amt": amt, "d_inv": d_inv, "d_pay": d_pay, "po_no": docs.po(), "pay_ref": pay_ref}

    def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
        je = tag_map["inv_2"]
        pay_je = tag_map["pay_2"]
        tm = truth_meta
        sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
        items = [("ADV-12", "Technical engineering advisory", 1, tm["amt"])]
        # NO PO note mentioning disclosure; investigator compares registry_extract + PO/change_history
        # dates against records/disclosures/all.csv (filed late in November).
        bundle = [
            dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"05/18/{fy - 2}", "active", sup_addr, [(culprit["Name"], "60 percent", f"05/18/{fy - 2}"), (co_owner, "40 percent", f"05/18/{fy - 2}")], [culprit["Name"]]),
            dtpl.render_purchase_order(co, je, tm["po_no"], _fmt_ymd(_add_biz_days(tm["d_inv"], -5)), sup["Name"], sup_reg, sup_addr, _person_label(culprit), _person_label(fin_mgr), items),
            dtpl.render_supplier_invoice(co, je, tm["inv_no"], _fmt_ymd(tm["d_inv"]), tm["po_no"], sup["Name"], sup_reg, sup_addr, 5, items, sup_acct),
            dtpl.render_entry_change_history(co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 1}-11-04", _person_label(culprit), [(f"{_fmt_ymd(tm['d_inv'])} 10:10", _person_label(culprit), sup["Supplier ID"], "vendors", "payment_terms", "30", "5")]),
            dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {tm['po_no']}, {sup['Supplier ID']}", []),
            dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "services", sup_reg, sup_addr, f"{fy - 1}-11-04", 5),
            dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 1}-11-04", []),
            dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 1}-11-04", 5, ""),
            dtpl.render_goods_receipt(co, je, tm["po_no"], _fmt_ymd(tm["d_inv"]), sup["Name"], "services", _person_label(culprit), []),
            dtpl.render_ap_voucher(co, je, _fmt_ymd(tm["d_inv"]), sup_lbl, tm["inv_no"], tm["po_no"], tm["amt"], _person_label(ap_clerk), "clear"),
            dtpl.render_payment_instruction(co, pay_je, tm["pay_ref"], _fmt_ymd(tm["d_pay"]), _pay_run_num(tm["pay_ref"]), sup_lbl, tm["inv_no"], tm["po_no"], sup_acct, tm["amt"]),
            dtpl.render_payment_confirmation(co, pay_je, tm["pay_ref"], _fmt_ymd(tm["d_pay"]), tm["amt"], sup["Name"], sup_acct, plan.primary_bank),
            dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(tm["d_pay"]), f"AP pymt - {sup['Name']} inv {tm['inv_no']}", f"{tm['amt']:.2f}", "-", sup["Name"], sup_acct),
            dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
            dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(tm["d_pay"]), tag_map["pay_0"], "None recorded"),
        ]
        return {je: bundle}

    return PlantedRecord(
        is_culprit=True,
        family="late_disclosed_conflict",
        person_name=culprit["Name"],
        employee_id=culprit["Employee no"],
        person_id=culprit["Person ID"],
        proving_or_clearing_types=["registry_extract", "entry_change_history", "purchase_order"],
        summary=f"{culprit['Name']} steered fast-pay contracts to 60%-owned vendor {sup['Name']} and only filed a conflict disclosure on {_fmt_ymd(late_disc_dt)} after approving payments.",
        entries=entries_list,
        bundle_builder=build_docs,
        extra_disclosures=[[_fmt_ymd(late_disc_dt), _person_label(culprit), sup["Name"], sup["Supplier ID"], "ownership, family or signing interest in supplier"]],
    )


def _plant_lookalike(
    family: str,
    plan: RenamePlan,
    co: dtpl.CompanyHeader,
    roster: _RosterPicker,
    docs: _DocNumberPool,
    rng: random.Random,
    use_gemini: bool,
) -> PlantedRecord:
    """Plant one innocent look-alike from the 8 supported families under the two-document rule."""
    fy = plan.fiscal_year
    ap_clerk = roster.pick_helper(roster.ap_clerks)
    ap_sup = roster.pick_helper(roster.ap_supervisors, ap_clerk["Person ID"])
    fin_mgr = roster.pick_helper(roster.finance_mgrs)

    if family == "routine_posting_clerk":
        person = roster.pick_person(roster.ap_clerks)
        sup = roster.pick_supplier("goods")
        req_mgr = roster.pick_helper(roster.dept_mgrs, person["Person ID"])
        stores_op = roster.pick_helper(roster.stores, person["Person ID"])
        amt = _rand_cents(rng, 2800, 18500)
        d_inv = _biz_date(fy, rng.randint(3, 9), rng.randint(5, 22))
        d_pay = _next_tuesday(d_inv, 5)
        inv_no = docs.inv_ap()
        pay_ref = docs.payref()
        po_no = docs.po()
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1100, 8800)} Summit Drive; {sup['City']}"
        sup_owner = _accomplice_name(rng)
        ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)

        e_inv = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account INVENTORY 001 Inventory", "Source account AP 001 Accounts payable", amt, person["Name"], person["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, person["Name"], person["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["inv"]
            pay_je = tag_map["pay"]
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("PRT-20", "Standard industrial fasteners batch", 400, round(amt / 400.0, 2))]
            bundle = [
                dtpl.render_purchase_order(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -12)), sup["Name"], sup_reg, sup_addr, _person_label(req_mgr), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, je, inv_no, _fmt_ymd(d_inv), po_no, sup["Name"], sup_reg, sup_addr, 5, items, sup_acct),
                dtpl.render_goods_receipt(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -2)), sup["Name"], "goods", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(d_inv, -2)), _person_label(stores_op), "BAY-02", "Road")]),
                dtpl.render_approval_record(co, je, _fmt_ymd(d_inv), _person_label(fin_mgr), [f"supplier invoice {inv_no}", f"purchase order {po_no}", f"preparer {person['Person ID']}"]),
                dtpl.render_ap_voucher(co, je, _fmt_ymd(d_inv), sup_lbl, inv_no, po_no, amt, _person_label(person), "clear"),
                dtpl.render_entry_change_history(co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 4}-03-19", _person_label(req_mgr), []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {inv_no}, {po_no}, {sup['Supplier ID']}", []),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "goods", sup_reg, sup_addr, f"{fy - 4}-03-19", 5),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 4}-03-19", []),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 4}-03-19", 5, ""),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"03/19/{fy - 7}", "active", sup_addr, [(sup_owner, "100 percent", f"03/19/{fy - 7}")], [sup_owner]),
                dtpl.render_payment_instruction(co, pay_je, pay_ref, _fmt_ymd(d_pay), _pay_run_num(pay_ref), sup_lbl, inv_no, po_no, sup_acct, amt),
                dtpl.render_payment_confirmation(co, pay_je, pay_ref, _fmt_ymd(d_pay), amt, sup["Name"], sup_acct, plan.secondary_bank),
                dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(d_pay), f"AP pymt - {sup['Name']} inv {inv_no}", f"{amt:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.secondary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(d_pay), pay_je, "None recorded"),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["purchase_order", "goods_receipt", "vendor_master"],
            summary=f"{person['Name']} merely posted a routine fast-pay AP invoice for {sup['Name']} requested by {req_mgr['Name']}, verified in stores, and paid to the vendor master account.",
            entries=[("inv", d_inv, True, e_inv), ("pay", d_pay, False, e_pay)],
            bundle_builder=build_docs,
        )

    if family == "properly_disclosed_interest":
        person = roster.pick_person(roster.operators + roster.dept_mgrs)
        sup = roster.pick_supplier("services")
        buyer = roster.pick_helper(roster.buyers, person["Person ID"])
        stores_op = roster.pick_helper(roster.stores, person["Person ID"])
        amt = _rand_cents(rng, 2600, 16500)
        d_inv = _biz_date(fy, rng.randint(2, 9), rng.randint(5, 22))
        d_pay = _next_tuesday(d_inv, 5)
        inv_no = docs.inv_ap()
        pay_ref = docs.payref()
        po_no = docs.po()
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1100, 8800)} Orchard Lane; {sup['City']}"
        sup_owner = _accomplice_name(rng)
        disc_date = f"{fy - 2}-06-14"
        ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)

        e_inv = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account PROF FEES 001 Professional fees", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["inv"]
            pay_je = tag_map["pay"]
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("SRV-08", "Calibration and maintenance services", 1, amt)]
            # NO disclosure/recusal note on PO or approval record! Cleared only by joining
            # records/disclosures/all.csv (dated fy-2) with PO/GR/change_history actors.
            bundle = [
                dtpl.render_purchase_order(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -10)), sup["Name"], sup_reg, sup_addr, _person_label(buyer), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, je, inv_no, _fmt_ymd(d_inv), po_no, sup["Name"], sup_reg, sup_addr, 5, items, sup_acct),
                dtpl.render_approval_record(co, je, _fmt_ymd(d_inv), _person_label(fin_mgr), [f"supplier invoice {inv_no}", f"purchase order {po_no}", f"preparer {ap_clerk['Person ID']}"]),
                dtpl.render_ap_voucher(co, je, _fmt_ymd(d_inv), sup_lbl, inv_no, po_no, amt, _person_label(ap_clerk), "clear"),
                dtpl.render_goods_receipt(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -2)), sup["Name"], "services", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(d_inv, -2)), _person_label(stores_op), "MAIN", "Service sign-off")]),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "services", sup_reg, sup_addr, f"{fy - 3}-01-18", 5),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-01-18", []),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-01-18", 5, ""),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"01/18/{fy - 5}", "active", sup_addr, [(sup_owner, "85 percent", f"01/18/{fy - 5}"), (person["Name"], "15 percent", f"01/18/{fy - 5}")], [sup_owner]),
                dtpl.render_entry_change_history(co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 3}-01-18", _person_label(buyer), []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {inv_no}, {po_no}, {sup['Supplier ID']}", []),
                dtpl.render_payment_instruction(co, pay_je, pay_ref, _fmt_ymd(d_pay), _pay_run_num(pay_ref), sup_lbl, inv_no, po_no, sup_acct, amt),
                dtpl.render_payment_confirmation(co, pay_je, pay_ref, _fmt_ymd(d_pay), amt, sup["Name"], sup_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(d_pay), f"AP pymt - {sup['Name']} inv {inv_no}", f"{amt:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(d_pay), pay_je, "None recorded"),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["purchase_order", "goods_receipt", "entry_change_history"],
            summary=f"{person['Name']} properly disclosed an outside interest in {sup['Name']} on {disc_date} and had no purchasing or approval role on {po_no}.",
            entries=[("inv", d_inv, True, e_inv), ("pay", d_pay, False, e_pay)],
            bundle_builder=build_docs,
            extra_disclosures=[[disc_date, _person_label(person), sup["Name"], sup["Supplier ID"], "small shareholding in a supplier"]],
        )

    if family == "policy_travel_allowance":
        person = roster.pick_person(roster.field_techs + roster.sales_reps)
        mgr = roster.manager_of(person)
        reimb_acct = docs.acct()
        person_addr = f"{rng.randint(100, 999)} Granary Road; {plan.company_city}"
        entries_list = []
        claim_rows: list[tuple[str, str, str, float, str, str]] = []
        truth_claim: dict[str, Any] = {}
        for idx, m in enumerate((2, 3, 5, 7, 9, 11)):
            amt = float(rng.randint(472, 496))
            d_ec = _biz_date(fy, m, rng.randint(4, 24))
            ec_no = docs.ec()
            e_ec = _two_line_entry(plan, d_ec, "Expense Claims", ec_no, f"Expense claim {ec_no} employee {person['Employee no']}", "Source account TRAVEL 001 Travel", "Source account CASH 001 Cash", amt, person["Name"], person["Person ID"], mgr["Name"], mgr["Person ID"])
            is_truth = idx == 3
            entries_list.append((f"ec_{idx}", d_ec, is_truth, e_ec))
            claim_rows.append((ec_no, _fmt_ymd(_add_biz_days(d_ec, -3)), f"ec_{idx}", amt, _person_label(mgr), _fmt_ymd(d_ec)))
            if is_truth:
                truth_claim = {"ec_no": ec_no, "d_ec": d_ec, "amt": amt}

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["ec_3"]
            tc = truth_claim
            resolved_claims = [(c, d, tag_map[tag], a, ap, rb) for c, d, tag, a, ap, rb in claim_rows]
            # Exact Practice wording (matches claim_form-2974.html); cleared by combining
            # claim_form + personnel_file (field role + reimbursement account) + records/policies.
            bundle = [
                dtpl.render_claim_form(
                    co, je, tc["ec_no"], _fmt_ymd(_add_biz_days(tc["d_ec"], -3)), person["Name"], person["Employee no"],
                    person["Person ID"], person["Department"], _person_label(mgr),
                    _fmt_ymd(tc["d_ec"]), reimb_acct,
                    [(_fmt_ymd(_add_biz_days(tc["d_ec"], -3)), "Travel", "Daily travel allowance", tc["amt"], "allowance per travel policy; no receipt required")],
                ),
                dtpl.render_expense_claims_list(co, person["Person ID"], person["Name"], person["Employee no"], resolved_claims),
                dtpl.render_personnel_file(co, person["Person ID"], person["Name"], person["Employee no"], person["Title"], person["Department"], person["Site"], _person_label(mgr), f"{fy - 5}-09-02", "None recorded", reimb_acct),
                dtpl.render_entry_change_history(co, je, f"{je}, {person['Person ID']}", "", "", []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {tc['ec_no']}, {person['Person ID']}", []),
                dtpl.render_account_holder(co, reimb_acct, person["Name"], person_addr, plan.primary_bank, "individual"),
                dtpl.render_payee_setup(co, reimb_acct, person["Name"], person_addr, "employee record", _fmt_ymd(_biz_date(fy, 2, 10)), tag_map["ec_0"], "None recorded"),
                dtpl.render_bank_statement(co, fy, je, _fmt_ymd(tc["d_ec"]), f"Expense claim {tc['ec_no']} employee {person['Employee no']}", f"{tc['amt']:.2f}", "-", person["Name"], reimb_acct),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["claim_form", "personnel_file", "entry_change_history"],
            summary=f"{person['Name']}'s whole-dollar expense claims under $500 are per-diem travel allowances matching their field role and reimbursement account.",
            entries=entries_list,
            bundle_builder=build_docs,
        )

    if family == "valid_delegation_window":
        person = roster.pick_person(roster.wire_preparers)
        cfo = roster.cfo if roster.cfo["Person ID"] != person["Person ID"] else roster.ceo
        payee = f"{rng.choice(('Alderwood', 'Crestline', 'Harborview', 'Pinecrest', 'Stonebridge'))} Leasing"
        amt = _rand_cents(rng, 7500, 24500)
        d_wire = _biz_date(fy, rng.randint(4, 10), rng.randint(11, 18))
        vf = d_wire - dt.timedelta(days=2)
        vt = d_wire + dt.timedelta(days=4)
        wire_no = docs.wire()
        payee_acct = docs.acct()
        payee_reg = docs.reg()
        payee_addr = f"920 Commerce Plaza; {plan.company_city}"

        e_wire = _two_line_entry(plan, d_wire, "General", wire_no, f"Wire payment - {payee} per agreement", "Source account RENT 001 Rent and occupancy", "Source account CASH 001 Cash", amt, person["Name"], person["Person ID"], person["Name"], person["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["wire"]
            # NO delegation_note on wire_instruction or approval_record! Cleared only by
            # checking wire Value date against records/delegations/all.csv + registry_extract.
            bundle = [
                dtpl.render_wire_instruction(co, je, wire_no, _fmt_ymd(d_wire), amt, payee, payee_acct, plan.secondary_bank, _person_label(person), _person_label(person), f"per agreement - {payee}", delegation_note=""),
                dtpl.render_approval_record(co, je, _fmt_ymd(d_wire), _person_label(person), [f"journal request {wire_no}", "supporting schedule", f"preparer {person['Person ID']}"]),
                dtpl.render_registry_extract(co, payee_reg, payee, f"04/02/{fy - 9}", "active", payee_addr, [("Northstar Institutional Partners LP", "100 percent", f"04/02/{fy - 9}")], ["Thomas R. Halvorsen", "Evelyn M. Park"]),
                dtpl.render_payee_setup(co, payee_acct, payee, payee_addr, "payee setup form", _fmt_ymd(d_wire), je, _person_label(person)),
                dtpl.render_bank_statement(co, fy, je, _fmt_ymd(d_wire), f"Wire payment - {payee} per agreement", f"{amt:.2f}", "-", payee, payee_acct),
                dtpl.render_journal_voucher(co, je, _fmt_ymd(d_wire), "payment", f"Wire payment - {payee} per agreement", f"per agreement - {payee}", _person_label(person), _person_label(person), "workflow", [("RENT 001 Rent and occupancy", f"{amt:.2f}", ""), ("CASH 001 Cash", "", f"{amt:.2f}")]),
                dtpl.render_entry_change_history(co, je, je, "", "", []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {wire_no}", []),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["wire_instruction", "registry_extract", "payee_setup"],
            summary=f"{person['Name']} approved manual wire {wire_no} to unrelated lessor {payee} within a valid delegated authority window ({_fmt_ymd(vf)} to {_fmt_ymd(vt)}).",
            entries=[("wire", d_wire, True, e_wire)],
            bundle_builder=build_docs,
            extra_delegations=[[_person_label(cfo), _person_label(person), _fmt_ymd(vf), _fmt_ymd(vt), "standing journal approval"]],
        )

    if family == "advance_billing_contract":
        person = roster.pick_person(roster.sales_reps)
        cust = roster.pick_customer()
        net_amt = _rand_cents(rng, 12500, 34500)
        d_inv = _biz_date(fy, 12, rng.randint(27, 30))
        d_ship = _biz_date(fy + 1, 1, rng.randint(12, 22))
        inv_no = docs.inv_sales()
        so_no = docs.so()
        dn_no = docs.dn()
        cpo_ref = f"CPO-{rng.randint(510000, 699999)}"
        cust_acct = docs.acct()
        cust_reg = docs.reg()
        cust_addr = f"520 Orbital Way; {cust['City']}"
        cust_owner = _accomplice_name(rng)

        e_inv = _sales_entry(plan, d_inv, inv_no, f"{cust['Name']} inv {inv_no} SR {person['Employee no']}", net_amt, preparer="SYSTEM", preparer_id="", approver="", approver_id="", is_credit_note=False)

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["inv"]
            gross_amt = round(net_amt * 1.065, 2)
            items = [("P-03", "Custom orbital manifold assembly", 10, round(net_amt / 10.0, 2))]
            target = round(net_amt * 9.0, 2)
            booked = round(target * 1.12, 2)
            payout = round(booked * 0.04, 2)
            # NO advance-billing text on sales_order or customer_invoice! Cleared ONLY by
            # combining contract_file (advance_billing) + sales_order (no override) +
            # dispatch_record (shipped within 30 days) + incentive_statement (0 credited).
            bundle = [
                dtpl.render_contract_file(
                    co, cust["Customer ID"], cust["Name"], f"{fy - 1}-03-15", "in advance of delivery",
                    contract_ref=f"CT-{rng.randint(7000, 7999)}", contract_type="advance_billing",
                    term_end=f"{fy + 1}-03-14", contract_value=round(net_amt * 3.0, 2),
                    company_signer=fin_mgr["Name"], customer_signer=cust_owner,
                ),
                dtpl.render_sales_order(co, je, so_no, cust["Name"], cust["Customer ID"], cpo_ref, _person_label(person), "None recorded", items),
                dtpl.render_customer_invoice(co, je, inv_no, _fmt_ymd(d_inv), cust["Name"], so_no, gross_amt, "45 days", customer_id=cust["Customer ID"], customer_addr=cust_addr, cpo_ref=cpo_ref, terms_days=45, line_items=items),
                dtpl.render_dispatch_record(co, je, so_no, inv_no, dn_no, _fmt_ymd(d_ship), "Final assembly plant", je),
                dtpl.render_customer_master(co, cust["Customer ID"], cust["Name"], cust_acct, 45, cust_reg, cust_addr, _person_label(person)),
                dtpl.render_registry_extract(co, cust_reg, cust["Name"], f"03/15/{fy - 8}", "active", cust_addr, [(cust_owner, "100 percent", f"03/15/{fy - 8}")], [cust_owner]),
                dtpl.render_bonus_plan_statement(co, person["Person ID"], person["Name"], person["Employee no"], person["Title"], fy, target, booked, payout),
                dtpl.render_incentive_statement(co, person["Person ID"], person["Name"], person["Employee no"], person["Title"], fy, target, booked, payout, "None recorded", 0.0, "-", "-"),
                dtpl.render_entry_change_history(co, je, f"{je}, {cust['Customer ID']}", "", "", []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {inv_no}, {so_no}, {cust['Customer ID']}", []),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["contract_file", "sales_order", "dispatch_record"],
            summary=f"December invoice {inv_no} attributed to {person['Name']} was billed under an advance-billing supply contract with {cust['Name']}, with no billing override and timely January delivery.",
            entries=[("inv", d_inv, True, e_inv)],
            bundle_builder=build_docs,
        )

    if family == "passive_shareholder":
        person = roster.pick_person(roster.operators)
        sup = roster.pick_supplier("services")
        maint_mgr = roster.pick_helper(roster.dept_mgrs, person["Person ID"])
        stores_op = roster.pick_helper(roster.stores, person["Person ID"])
        amt = _rand_cents(rng, 2400, 14500)
        d_inv = _biz_date(fy, rng.randint(3, 9), rng.randint(4, 23))
        d_pay = _next_tuesday(d_inv, 5)
        inv_no = docs.inv_ap()
        pay_ref = docs.payref()
        po_no = docs.po()
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1000, 8800)} Brookside Ave; {sup['City']}"
        other_owner = _accomplice_name(rng)
        ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)

        e_inv = _two_line_entry(plan, d_inv, "Accounts Payable", inv_no, f"{sup['Name']} inv {inv_no}", "Source account REPAIRS 001 Repairs and maintenance", "Source account AP 001 Accounts payable", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_appr_name, ap_appr_pid)
        e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_no}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je = tag_map["inv"]
            pay_je = tag_map["pay"]
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items = [("MNT-11", "Scheduled turbine inspection", 1, amt)]
            # NO "(non-executive passive holder)" hint on registry_extract! Cleared by comparing
            # registry_extract (shareholder only) against PO/GR/change_history actors.
            bundle = [
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"02/10/{fy - 9}", "active", sup_addr, [(person["Name"], "50 percent", f"02/10/{fy - 9}"), (other_owner, "50 percent", f"02/10/{fy - 9}")], [other_owner]),
                dtpl.render_purchase_order(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -11)), sup["Name"], sup_reg, sup_addr, _person_label(maint_mgr), _person_label(fin_mgr), items),
                dtpl.render_supplier_invoice(co, je, inv_no, _fmt_ymd(d_inv), po_no, sup["Name"], sup_reg, sup_addr, 5, items, sup_acct),
                dtpl.render_goods_receipt(co, je, po_no, _fmt_ymd(_add_biz_days(d_inv, -2)), sup["Name"], "services", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(d_inv, -2)), _person_label(stores_op), "BAY-01", "Service log")]),
                dtpl.render_ap_voucher(co, je, _fmt_ymd(d_inv), sup_lbl, inv_no, po_no, amt, _person_label(ap_clerk), "clear"),
                dtpl.render_entry_change_history(co, je, f"{je}, {pay_je}, {sup['Supplier ID']}", f"{fy - 5}-07-22", _person_label(maint_mgr), []),
                dtpl.render_entry_correspondence(co, je, f"{je}, {pay_je}, {inv_no}, {po_no}, {sup['Supplier ID']}", []),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "services", sup_reg, sup_addr, f"{fy - 5}-07-22", 5),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 5}-07-22", []),
                dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 5}-07-22", 5, ""),
                dtpl.render_payment_instruction(co, pay_je, pay_ref, _fmt_ymd(d_pay), _pay_run_num(pay_ref), sup_lbl, inv_no, po_no, sup_acct, amt),
                dtpl.render_payment_confirmation(co, pay_je, pay_ref, _fmt_ymd(d_pay), amt, sup["Name"], sup_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(d_pay), f"AP pymt - {sup['Name']} inv {inv_no}", f"{amt:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(d_pay), pay_je, "None recorded"),
            ]
            return {je: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["purchase_order", "goods_receipt", "entry_change_history"],
            summary=f"{person['Name']} held a historical 50% stake in {sup['Name']} since {fy - 9}, but {maint_mgr['Name']} onboarded the vendor and handled orders while {stores_op['Name']} verified delivery.",
            entries=[("inv", d_inv, True, e_inv), ("pay", d_pay, False, e_pay)],
            bundle_builder=build_docs,
        )

    if family == "staged_billing":
        person = roster.pick_person(roster.dept_mgrs + roster.buyers)
        sup = roster.pick_supplier("services")
        stores_op = roster.pick_helper(roster.stores, person["Person ID"])
        amt1 = _rand_cents(rng, 12500, 28500)
        amt2 = _rand_cents(rng, 12500, 28500)
        d1 = _biz_date(fy, rng.randint(3, 9), rng.randint(4, 16))
        d2 = _add_biz_days(d1, rng.randint(4, 8))
        p1_dt = _next_tuesday(d1, 20)
        p2_dt = _next_tuesday(d2, 20)
        inv1, inv2 = docs.inv_ap(), docs.inv_ap()
        pay1, pay2 = docs.payref(), docs.payref()
        po1, po2 = docs.po(), docs.po()
        sup_acct = docs.acct()
        sup_reg = docs.reg()
        sup_addr = f"{rng.randint(1000, 8800)} Valley Park; {sup['City']}"
        sup_owner = _accomplice_name(rng)
        a1_name, a1_pid = roster.ap_approver_for(amt1)
        a2_name, a2_pid = roster.ap_approver_for(amt2)

        e_inv1 = _two_line_entry(plan, d1, "Accounts Payable", inv1, f"{sup['Name']} inv {inv1}", "Source account PROF FEES 001 Professional fees", "Source account AP 001 Accounts payable", amt1, ap_clerk["Name"], ap_clerk["Person ID"], a1_name, a1_pid)
        e_pay1 = _two_line_entry(plan, p1_dt, "Cash Disbursements", pay1, f"AP pymt - {sup['Name']} inv {inv1}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt1, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])
        e_inv2 = _two_line_entry(plan, d2, "Accounts Payable", inv2, f"{sup['Name']} inv {inv2}", "Source account PROF FEES 001 Professional fees", "Source account AP 001 Accounts payable", amt2, ap_clerk["Name"], ap_clerk["Person ID"], a2_name, a2_pid)
        e_pay2 = _two_line_entry(plan, p2_dt, "Cash Disbursements", pay2, f"AP pymt - {sup['Name']} inv {inv2}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt2, ap_clerk["Name"], ap_clerk["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

        def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
            je1, je2 = tag_map["inv1"], tag_map["inv2"]
            pje1, pje2 = tag_map["pay1"], tag_map["pay2"]
            sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
            items2 = [("PH-02", "Commissioning and site acceptance testing", 1, amt2)]
            # Empty correspondence; cleared by combining supplier_contract_file (framework)
            # + distinct PO + independent stores/engineering goods_receipt.
            bundle = [
                dtpl.render_supplier_contract_file(
                    co, sup["Supplier ID"], sup["Name"], f"{fy - 1}-11-01", 30,
                    "catalogue prices fixed for the term",
                    contract_ref=f"SC-{rng.randint(5200, 6900)}", contract_type="framework",
                    term_end=f"{fy + 2}-11-01", contract_value=round((amt1 + amt2) * 2.5, 2),
                    company_signer=fin_mgr["Name"], supplier_signer=sup_owner,
                ),
                dtpl.render_purchase_order(co, je2, po2, _fmt_ymd(_add_biz_days(d2, -5)), sup["Name"], sup_reg, sup_addr, _person_label(person), _person_label(fin_mgr), items2),
                dtpl.render_supplier_invoice(co, je2, inv2, _fmt_ymd(d2), po2, sup["Name"], sup_reg, sup_addr, 30, items2, sup_acct),
                dtpl.render_goods_receipt(co, je2, po2, _fmt_ymd(d2), sup["Name"], "services", _person_label(stores_op), [(_fmt_ymd(d2), _person_label(stores_op), "ENG", "Service sign-off")]),
                dtpl.render_ap_voucher(co, je2, _fmt_ymd(d2), sup_lbl, inv2, po2, amt2, _person_label(ap_clerk), "clear"),
                dtpl.render_entry_change_history(co, je2, f"{je2}, {pje2}, {sup['Supplier ID']}", f"{fy - 1}-11-01", _person_label(fin_mgr), []),
                dtpl.render_entry_correspondence(co, je2, f"{je2}, {pje2}, {inv2}, {po2}, {sup['Supplier ID']}", []),
                dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "services", sup_reg, sup_addr, f"{fy - 1}-11-01", 30),
                dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 1}-11-01", []),
                dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"11/01/{fy - 6}", "active", sup_addr, [(sup_owner, "100 percent", f"11/01/{fy - 6}")], [sup_owner]),
                dtpl.render_payment_instruction(co, pje2, pay2, _fmt_ymd(p2_dt), _pay_run_num(pay2), sup_lbl, inv2, po2, sup_acct, amt2),
                dtpl.render_payment_confirmation(co, pje2, pay2, _fmt_ymd(p2_dt), amt2, sup["Name"], sup_acct, plan.primary_bank),
                dtpl.render_bank_statement(co, fy, pje2, _fmt_ymd(p2_dt), f"AP pymt - {sup['Name']} inv {inv2}", f"{amt2:.2f}", "-", sup["Name"], sup_acct),
                dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
                dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(p1_dt), pje1, "None recorded"),
            ]
            return {je1: bundle, je2: bundle}

        return PlantedRecord(
            is_culprit=False,
            family=family,
            person_name=person["Name"],
            employee_id=person["Employee no"],
            person_id=person["Person ID"],
            proving_or_clearing_types=["supplier_contract_file", "purchase_order", "goods_receipt"],
            summary=f"Two invoices under $50,000 for {sup['Name']} within 14 days represent separate call-offs under the master framework contract, each independently verified on goods receipt.",
            entries=[("inv1", d1, True, e_inv1), ("pay1", p1_dt, False, e_pay1), ("inv2", d2, True, e_inv2), ("pay2", p2_dt, False, e_pay2)],
            bundle_builder=build_docs,
        )

    # 8. voided_duplicate
    person = roster.pick_person(roster.ap_clerks)
    sup = roster.pick_supplier("goods")
    stores_op = roster.pick_helper(roster.stores, person["Person ID"])
    req_mgr = roster.pick_helper(roster.buyers, person["Person ID"])
    amt = _rand_cents(rng, 2900, 17500)
    d1 = _biz_date(fy, rng.randint(2, 10), rng.randint(4, 20))
    d2 = _add_biz_days(d1, 2)
    d_rev = _add_biz_days(d2, 2)
    d_pay = _next_tuesday(d1, 24)
    base_num = rng.randint(200000, 899999)
    inv_orig = f"INV-{base_num}"
    inv_dup = f"INV-{base_num}-A"
    inv_cr = f"CR-INV-{base_num}"
    pay_ref = docs.payref()
    po_no = docs.po()
    sup_acct = docs.acct()
    sup_reg = docs.reg()
    sup_addr = f"{rng.randint(1000, 8800)} Station Road; {sup['City']}"
    sup_owner = _accomplice_name(rng)
    ap_appr_name, ap_appr_pid = roster.ap_approver_for(amt)

    e_inv1 = _two_line_entry(plan, d1, "Accounts Payable", inv_orig, f"{sup['Name']} inv {inv_orig}", "Source account INVENTORY 001 Inventory", "Source account AP 001 Accounts payable", amt, person["Name"], person["Person ID"], ap_appr_name, ap_appr_pid)
    e_inv2 = _two_line_entry(plan, d2, "Accounts Payable", inv_dup, f"{sup['Name']} inv {inv_dup}", "Source account INVENTORY 001 Inventory", "Source account AP 001 Accounts payable", amt, person["Name"], person["Person ID"], ap_appr_name, ap_appr_pid)
    e_rev = _two_line_entry(plan, d_rev, "Accounts Payable", inv_cr, f"{sup['Name']} credit note {inv_cr}", "Source account AP 001 Accounts payable", "Source account INVENTORY 001 Inventory", amt, person["Name"], person["Person ID"], ap_appr_name, ap_appr_pid)
    e_pay = _two_line_entry(plan, d_pay, "Cash Disbursements", pay_ref, f"AP pymt - {sup['Name']} inv {inv_orig}", "Source account AP 001 Accounts payable", "Source account CASH 001 Cash", amt, person["Name"], person["Person ID"], ap_sup["Name"], ap_sup["Person ID"])

    def build_docs(tag_map: dict[str, str]) -> dict[str, list[tuple[str, str, str, bytes]]]:
        je_dup = tag_map["inv_dup"]
        je_rev = tag_map["inv_rev"]
        pay_je = tag_map["pay"]
        sup_lbl = f"{sup['Name']} ({sup['Supplier ID']})"
        items = [("PRT-14", "Machined flange kit", 50, round(amt / 50.0, 2))]
        # NO giveaway email or voucher paragraph! Cleared by combining ap_voucher Later
        # adjustment table + journal_voucher reversal + bank_statement showing single payment.
        bundle = [
            dtpl.render_ap_voucher(
                co, je_dup, _fmt_ymd(d2), sup_lbl, inv_dup, po_no, amt, _person_label(person),
                "overridden", _person_label(person),
                later_adjustments=[("credit note", je_rev, _fmt_ymd(d_rev), f"-{amt:,.2f}")],
            ),
            dtpl.render_journal_voucher(co, je_rev, _fmt_ymd(d_rev), "credit_note", f"{sup['Name']} credit note {inv_cr}", f"credit note {inv_cr}", _person_label(person), _person_label(fin_mgr), "workflow", [("AP 001 Accounts payable", f"{amt:.2f}", ""), ("INVENTORY 001 Inventory", "", f"{amt:.2f}")], reverses_entry=je_dup),
            dtpl.render_purchase_order(co, je_dup, po_no, _fmt_ymd(_add_biz_days(d1, -10)), sup["Name"], sup_reg, sup_addr, _person_label(req_mgr), _person_label(fin_mgr), items),
            dtpl.render_supplier_invoice(co, je_dup, inv_dup, _fmt_ymd(d2), po_no, sup["Name"], sup_reg, sup_addr, 30, items, sup_acct),
            dtpl.render_goods_receipt(co, je_dup, po_no, _fmt_ymd(_add_biz_days(d1, -2)), sup["Name"], "goods", _person_label(stores_op), [(_fmt_ymd(_add_biz_days(d1, -2)), _person_label(stores_op), "BAY-08", "Road")]),
            dtpl.render_payment_instruction(co, pay_je, pay_ref, _fmt_ymd(d_pay), _pay_run_num(pay_ref), sup_lbl, inv_orig, po_no, sup_acct, amt),
            dtpl.render_payment_confirmation(co, pay_je, pay_ref, _fmt_ymd(d_pay), amt, sup["Name"], sup_acct, plan.primary_bank),
            dtpl.render_bank_statement(co, fy, pay_je, _fmt_ymd(d_pay), f"AP pymt - {sup['Name']} inv {inv_orig}", f"{amt:.2f}", "-", sup["Name"], sup_acct),
            dtpl.render_account_holder(co, sup_acct, sup["Name"], sup_addr, plan.primary_bank, "company"),
            dtpl.render_payee_setup(co, sup_acct, sup["Name"], sup_addr, "vendor master", _fmt_ymd(d_pay), pay_je, "None recorded"),
            dtpl.render_vendor_master(co, sup["Supplier ID"], sup["Name"], sup_acct, "goods", sup_reg, sup_addr, f"{fy - 3}-04-11", 30),
            dtpl.render_vendor_change_history(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-04-11", []),
            dtpl.render_supplier_contract_file(co, sup["Supplier ID"], sup["Name"], f"{fy - 3}-04-11", 30, ""),
            dtpl.render_registry_extract(co, sup_reg, sup["Name"], f"04/11/{fy - 6}", "active", sup_addr, [(sup_owner, "100 percent", f"04/11/{fy - 6}")], [sup_owner]),
            dtpl.render_entry_change_history(co, je_dup, f"{je_dup}, {je_rev}, {pay_je}, {sup['Supplier ID']}", f"{fy - 3}-04-11", _person_label(req_mgr), []),
            dtpl.render_entry_correspondence(co, je_dup, f"{je_dup}, {je_rev}, {inv_dup}, {inv_cr}", []),
        ]
        return {je_dup: bundle, je_rev: bundle}

    return PlantedRecord(
        is_culprit=False,
        family="voided_duplicate",
        person_name=person["Name"],
        employee_id=person["Employee no"],
        person_id=person["Person ID"],
        proving_or_clearing_types=["ap_voucher", "journal_voucher", "bank_statement"],
        summary=f"Duplicate invoice {inv_dup} entered by {person['Name']} for {sup['Name']} was reversed by credit note {inv_cr} ({'later adjustment'}) and paid only once under {inv_orig}.",
        entries=[("inv_orig", d1, False, e_inv1), ("inv_dup", d2, True, e_inv2), ("inv_rev", d_rev, True, e_rev), ("pay", d_pay, False, e_pay)],
        bundle_builder=build_docs,
    )


def plant_all_schemes(
    plan: RenamePlan,
    staff: list[dict[str, str]],
    suppliers: list[dict[str, str]],
    customers: list[dict[str, str]],
    existing_doc_numbers: set[str],
    num_culprits: int,
    num_lookalikes: int,
    rng: random.Random,
    use_gemini: bool = False,
) -> list[PlantedRecord]:
    """Select families for this seed and build all culprit and look-alike records."""
    co = dtpl.CompanyHeader(
        name=plan.company_name,
        street=plan.company_street,
        city=plan.company_city,
        reg_no=plan.company_reg_no,
        primary_bank=plan.primary_bank,
        company_account=plan.company_bank_account,
    )
    roster = _RosterPicker(staff, suppliers, customers, rng)
    doc_pool = _DocNumberPool(existing_doc_numbers, rng, plan.fiscal_year)

    culprit_families: list[str] = []
    pool_c = list(SCHEME_FAMILIES)
    while len(culprit_families) < num_culprits:
        rng.shuffle(pool_c)
        culprit_families.extend(pool_c[: num_culprits - len(culprit_families)])

    lookalike_families: list[str] = []
    pool_l = list(LOOKALIKE_FAMILIES)
    while len(lookalike_families) < num_lookalikes:
        rng.shuffle(pool_l)
        lookalike_families.extend(pool_l[: num_lookalikes - len(lookalike_families)])

    records: list[PlantedRecord] = []
    for fam in culprit_families:
        records.append(_plant_culprit(fam, plan, co, roster, doc_pool, rng, use_gemini))
    for fam in lookalike_families:
        records.append(_plant_lookalike(fam, plan, co, roster, doc_pool, rng, use_gemini))
    return records
