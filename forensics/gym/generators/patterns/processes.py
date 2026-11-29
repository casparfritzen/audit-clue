"""Bottom-up business process simulators emitting ledger entries and corporate schedules.

Overview:
    Simulates normal day-to-day enterprise accounting cycles across the 13-month
    audit window (``FY-01-01`` through ``(FY+1)-01-31``):
    1. Opening balances & prior-period AR/AP ``opening_items`` settlement
    2. Purchase-to-Pay (``Accounts Payable`` invoices & ``Cash Disbursements`` runs)
    3. Order-to-Cash (``Sales`` invoices, ``Inventory`` COGS relief, ``Cash Receipts``, ``CN``)
    4. Payroll (monthly ``PAYSLIP`` runs + ``Bank`` payroll funding transfers)
    5. Expense Claims (employee claims & manager/second-level approvals)
    6. Inventory (quarterly ``SC-...`` stock count adjustments)
    7. Fixed Assets & Property (capex, monthly depreciation, leased rent wires, ``PT-01``)
    8. Treasury & Tax (``TL-01``/``RCF-01`` interest, drawdowns, repayments, tax filings, dividend)
    9. Period-end Manual Journals (accruals, reversals, account-review reclasses, legal wires)

Use Cases:
    - Produces background ``RawJournalEntry`` objects and shared ``IdAllocator``
      state so planted schemes in ``schemes.py`` run through identical formatters
      and date-scoped document numbering.
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import random
import re
from dataclasses import dataclass, field
from typing import Any

from forensics.gym.generators.patterns.chart_conventions import IdStyle, _practice_id_style
from forensics.gym.generators.patterns.company import (
    CompanyWorld,
    Customer,
    Employee,
    Supplier,
)


@dataclass(slots=True)
class RawJournalEntry:
    """Unnumbered journal entry emitted by any business process prior to daily shuffle."""

    posting_date: dt.date
    source: str
    doc_no: str
    memo: str
    lines: list[tuple[str, float, float]]  # (acct_code, debit, credit)
    preparer_name: str
    preparer_id: str
    approver_name: str
    approver_id: str
    is_opening: bool = False
    planted_role: str = ""  # "", "culprit", "lookalike", "sibling"
    bundle_spec: dict[str, Any] | None = None
    assigned_entry_no: str = ""
    site_idx: int | None = None


class IdAllocator:
    """Document number allocator shared by normal and planted process runs."""

    def __init__(self, fy_start: dt.date, scale: int, ids: IdStyle | None = None) -> None:
        """Initialize shared ID allocator anchored at ``fy_start``."""
        self.fy_start = fy_start
        self.scale = scale
        self.ids: IdStyle = ids or _practice_id_style()
        self._used: set[str] = set()
        self._pay_run_by_date: dict[dt.date, int] = {}
        self._pay_seq_by_date: dict[dt.date, int] = {}
        self._next_run_no = 315
        self._seq_counters: dict[str, int] = {
            "CINV": 10000,
            "CN": 40100,
            "DN": 11200,
            "RCPT": 22100,
            "EC": 5200,
            "WIRE": 3600,
        }

    def _day_idx(self, d: dt.date) -> int:
        return max(0, (d - self.fy_start).days)

    def _alloc_seq(self, key: str, prefix: str, width: int) -> str:
        """Allocate a monotonically increasing unique placeholder reference."""
        while True:
            self._seq_counters[key] += 1
            num = self._seq_counters[key]
            cand = f"{prefix}{num:0{width}d}"
            if cand not in self._used:
                self._used.add(cand)
                return cand

    def alloc_scoped(self, prefix: str, post_date: dt.date, base: int, daily_rate: int, rng: random.Random, width: int = 0) -> str:
        """Allocate a unique document number proportional to ``post_date`` with local jitter."""
        day_i = self._day_idx(post_date)
        eff_rate = daily_rate * (1 if self.scale == 1 else self.scale)
        span = max(6, eff_rate * 2)
        num = base + day_i * eff_rate + rng.randint(0, span)
        while True:
            cand = f"{prefix}{num:0{width}d}" if width > 0 else f"{prefix}{num}"
            if cand not in self._used:
                self._used.add(cand)
                return cand
            num += 1

    def supplier_invoice_no(self, supplier: Supplier, post_date: dt.date, rng: random.Random) -> str:
        """Generate an external vendor invoice reference matching supplier numbering styles."""
        s_num = int(re.split(r"[-_.]", supplier.supplier_id)[-1])
        style = s_num % 20
        sup_base = ((s_num * 3719) % 680000) + 120000
        if style < 6:
            if self.ids.sales_inv_prefix == "INV-":
                pref = "INV-" if style < 4 else "SI-"
            else:
                pref = "BILL-" if style < 4 else "VB-"
            return self.alloc_scoped(pref, post_date, sup_base, 14, rng, width=6)
        if style < 11:
            # Pure 6-digit numeric vendor invoice (~25%)
            return self.alloc_scoped("", post_date, sup_base, 16, rng, width=6)
        if style < 16:
            # Single-letter + 6-digit vendor invoice e.g. A249335 (~25%)
            letter = ("A", "B", "S", "M", "V")[s_num % 5]
            return self.alloc_scoped(letter, post_date, sup_base, 15, rng, width=6)
        # Year-prefixed 6-digit vendor invoice e.g. 2022-514209 (~20%)
        return self.alloc_scoped(f"{post_date.year}-", post_date, sup_base, 12, rng, width=6)

    def po_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a date-scoped purchase order number."""
        return self.alloc_scoped(self.ids.po_prefix, post_date, 60100, 26, rng)

    def cust_inv_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a 5-digit customer sales invoice number (renumbered in batch posting order)."""
        del post_date, rng
        return self._alloc_seq("CINV", self.ids.sales_inv_prefix, 5)

    def sales_order_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a date-scoped sales order number."""
        return self.alloc_scoped(self.ids.so_prefix, post_date, 610000, 35, rng)

    def delivery_note_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a 5-digit warehouse delivery note number (renumbered in batch posting order)."""
        del post_date, rng
        return self._alloc_seq("DN", self.ids.delivery_note_prefix, 5)

    def receipt_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a 5-digit customer cash receipt number (renumbered in batch posting order)."""
        del post_date, rng
        return self._alloc_seq("RCPT", self.ids.receipt_prefix, 5)

    def credit_note_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a 5-digit customer credit note number (renumbered in batch posting order)."""
        del post_date, rng
        return self._alloc_seq("CN", self.ids.credit_note_prefix, 5)

    def expense_claim_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate an employee expense claim number (renumbered in batch posting order)."""
        del post_date, rng
        return self._alloc_seq("EC", self.ids.expense_claim_prefix, 4)

    def wire_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate an outgoing wire reference (renumbered in batch posting order)."""
        del post_date, rng
        return self._alloc_seq("WIRE", self.ids.wire_prefix, 4)

    def jv_no(self, post_date: dt.date, rng: random.Random) -> str:
        """Allocate a date-scoped internal journal voucher reference."""
        return self.alloc_scoped(self.ids.jv_prefix, post_date, 100, 6, rng, width=6)

    def payref_no(self, pay_date: dt.date, rng: random.Random | None = None) -> tuple[str, int]:
        """Allocate a payment-run reference for ``pay_date``."""
        del rng
        if pay_date not in self._pay_run_by_date:
            run_idx = self._next_run_no + len(self._pay_run_by_date)
            self._pay_run_by_date[pay_date] = run_idx
            self._pay_seq_by_date[pay_date] = 0
        run_no = self._pay_run_by_date[pay_date]
        self._pay_seq_by_date[pay_date] += 1
        seq = self._pay_seq_by_date[pay_date]
        while True:
            cand = self.ids.payref_no(run_no, seq)
            if cand not in self._used:
                self._used.add(cand)
                return cand, run_no
            seq += 1


@dataclass
class ProcessOutputs:
    """Collected entries and corporate schedule records produced by normal simulation."""

    entries: list[RawJournalEntry] = field(default_factory=list)
    opening_items: list[dict[str, Any]] = field(default_factory=list)
    rent_schedules: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    loan_statements: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    tax_filings: list[dict[str, Any]] = field(default_factory=list)
    property_purchase: dict[str, Any] = field(default_factory=dict)
    capital_event: dict[str, Any] = field(default_factory=dict)
    accrual_pairs: list[tuple[RawJournalEntry, RawJournalEntry]] = field(default_factory=list)


def next_business_day(d: dt.date) -> dt.date:
    """Advance ``d`` to Monday if it falls on Saturday or Sunday."""
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def next_payment_run_day(d: dt.date, payment_weekdays: tuple[int, ...], end_date: dt.date) -> dt.date:
    """Find the first scheduled payment-run weekday on or after ``d`` (clamped to ``end_date``)."""
    cur = d
    for _ in range(14):
        if cur.weekday() in payment_weekdays:
            break
        cur += dt.timedelta(days=1)
    if cur > end_date:
        cur = end_date
        while cur.weekday() >= 5:
            cur -= dt.timedelta(days=1)
    return cur


def pick_valid_approver(
    world: CompanyWorld,
    rng: random.Random,
    amount: float,
    preferred_roles: tuple[str, ...],
    exclude_pid: str = "",
    post_date: dt.date | None = None,
) -> Employee:
    """Select an approver strictly within ``authority_matrix`` (or active delegation) for ``amount``."""
    amt = round(amount, 2)
    candidates: list[Employee] = []
    for role in preferred_roles:
        for e in world.employees:
            if e.role != role or e.person_id == exclude_pid:
                continue
            if e.approval_limit is None or e.approval_limit >= amt:
                candidates.append(e)
    if candidates:
        return rng.choice(candidates)

    # Check delegated staff if post_date provided
    if post_date is not None:
        for delg in world.delegations:
            if delg.to_pid == exclude_pid:
                continue
            if delg.valid_from <= post_date <= delg.valid_to:
                if delg.effective_limit is None or delg.effective_limit >= amt:
                    candidates.append(world.emp_by_pid[delg.to_pid])
        if candidates:
            return rng.choice(candidates)

    # Fallback across high-limit directors / CFO / CEO
    for e in world.employees:
        if e.person_id == exclude_pid:
            continue
        if e.approval_limit is None or e.approval_limit >= amt:
            candidates.append(e)
    if candidates:
        # Prefer Finance/Ops directors before CEO
        non_ceo = [c for c in candidates if c.role != "ceo"]
        return rng.choice(non_ceo if non_ceo else candidates)
    return next(e for e in world.employees if e.role == "cfo")


def format_ap_invoice_entry(
    *,
    post_date: dt.date,
    supplier: Supplier,
    doc_no: str,
    acct_code: str,
    amount: float,
    preparer: Employee,
    approver: Employee | None,
    planted_role: str = "",
    bundle_spec: dict[str, Any] | None = None,
) -> RawJournalEntry:
    """Canonical ``Accounts Payable`` ledger entry constructor shared by all P2P runs."""
    amt = round(amount, 2)
    return RawJournalEntry(
        posting_date=post_date,
        source="Accounts Payable",
        doc_no=doc_no,
        memo=f"{supplier.name} inv {doc_no}",
        lines=[
            (acct_code, amt, 0.0),
            ("AP 001", 0.0, amt),
        ],
        preparer_name=preparer.name,
        preparer_id=preparer.person_id,
        approver_name=approver.name if approver else "",
        approver_id=approver.person_id if approver else "",
        planted_role=planted_role,
        bundle_spec=bundle_spec,
    )


def format_cd_payment_entry(
    *,
    post_date: dt.date,
    supplier_name: str,
    inv_doc_no: str,
    payref: str,
    amount: float,
    preparer: Employee,
    approver: Employee,
    planted_role: str = "",
    bundle_spec: dict[str, Any] | None = None,
) -> RawJournalEntry:
    """Canonical ``Cash Disbursements`` ledger entry constructor shared by all P2P runs."""
    amt = round(amount, 2)
    return RawJournalEntry(
        posting_date=post_date,
        source="Cash Disbursements",
        doc_no=payref,
        memo=f"AP pymt - {supplier_name} inv {inv_doc_no}",
        lines=[
            ("AP 001", amt, 0.0),
            ("CASH 001", 0.0, amt),
        ],
        preparer_name=preparer.name,
        preparer_id=preparer.person_id,
        approver_name=approver.name,
        approver_id=approver.person_id,
        planted_role=planted_role,
        bundle_spec=bundle_spec,
    )


def format_sales_invoice_entry(
    *,
    post_date: dt.date,
    customer: Customer,
    inv_no: str,
    rev_acct_code: str,
    net_amount: float,
    tax_rate: float,
    preparer_name: str = "SYSTEM",
    preparer_id: str = "",
    planted_role: str = "",
    bundle_spec: dict[str, Any] | None = None,
) -> tuple[RawJournalEntry, float, float]:
    """Canonical ``Sales`` invoice entry constructor returning ``(entry, net, gross)``."""
    net = round(net_amount, 2)
    tax = round(net * tax_rate, 2)
    gross = round(net + tax, 2)
    entry = RawJournalEntry(
        posting_date=post_date,
        source="Sales",
        doc_no=inv_no,
        memo=f"{customer.name} inv {inv_no} SR {customer.rep_emp_no}",
        lines=[
            ("AR 001", gross, 0.0),
            (rev_acct_code, 0.0, net),
            ("SALES TAX 001", 0.0, tax),
        ],
        preparer_name=preparer_name,
        preparer_id=preparer_id,
        approver_name="",
        approver_id="",
        planted_role=planted_role,
        bundle_spec=bundle_spec,
    )
    return entry, net, gross


def format_credit_note_entry(
    *,
    post_date: dt.date,
    customer_name: str,
    cn_no: str,
    rev_acct_code: str,
    net_amount: float,
    tax_rate: float,
    preparer: Employee,
    approver: Employee,
    planted_role: str = "",
    bundle_spec: dict[str, Any] | None = None,
) -> tuple[RawJournalEntry, float]:
    """Canonical ``Sales`` credit-note entry constructor returning ``(entry, gross)``."""
    net = round(net_amount, 2)
    tax = round(net * tax_rate, 2)
    gross = round(net + tax, 2)
    entry = RawJournalEntry(
        posting_date=post_date,
        source="Sales",
        doc_no=cn_no,
        memo=f"{customer_name} credit note {cn_no}",
        lines=[
            (rev_acct_code, net, 0.0),
            ("SALES TAX 001", tax, 0.0),
            ("AR 001", 0.0, gross),
        ],
        preparer_name=preparer.name,
        preparer_id=preparer.person_id,
        approver_name=approver.name,
        approver_id=approver.person_id,
        planted_role=planted_role,
        bundle_spec=bundle_spec,
    )
    return entry, gross


def simulate_normal_processes(world: CompanyWorld, ids: IdAllocator, rng: random.Random) -> ProcessOutputs:
    """Simulate all background accounting processes across ``FY-01-01``..``(FY+1)-01-31``."""
    out = ProcessOutputs()
    fy = world.fiscal_year
    id_style = world.chart.ids
    site_idx_by_id = {s.site_id: idx for idx, s in enumerate(world.sites)}
    start_date = dt.date(fy, 1, 1)
    end_date = dt.date(fy + 1, 1, 30)
    tax_rate = float(world.industry["sales_tax_rate"])
    cogs_ratio = float(world.industry["cogs_ratio"])
    pay_weekdays = tuple(world.control["payment_weekdays"])
    tx_mult = 1.0 if world.scale == 1 else (world.scale * 1.05)

    cfo = next(e for e in world.employees if e.role == "cfo")
    controller = next(e for e in world.employees if e.role == "controller")
    treasury_mgr = next(e for e in world.employees if e.role == "treasury")
    ap_sup = next(e for e in world.employees if e.role == "ap_sup")
    proc_dir = next(e for e in world.employees if e.role == "proc_dir")
    fin_mgr_primary = next(e for e in world.employees if e.role == "fin_mgr")
    ap_clerks = [e for e in world.employees if e.role == "ap"]
    ar_clerks = [e for e in world.employees if e.role == "ar"]
    gl_clerks = [e for e in world.employees if e.role == "gl"]

    def pick_ap_approver(amt_val: float) -> Employee:
        """Select from the 3-person AP finance sign-off pool within authority limits."""
        pool = [
            e
            for e in (ap_sup, controller, cfo)
            if e.approval_limit is None or e.approval_limit >= round(amt_val, 2)
        ]
        return rng.choice(pool) if pool else cfo

    def pick_gl_approver(amt_val: float, exclude_pid: str = "") -> Employee:
        """Select from the compact GL/Treasury approval pool within authority limits."""
        pool = [
            e
            for e in (fin_mgr_primary, controller, treasury_mgr, cfo)
            if e.person_id != exclude_pid and (e.approval_limit is None or e.approval_limit >= round(amt_val, 2))
        ]
        return rng.choice(pool) if pool else cfo

    # 1. Opening items (prior-year open AR & AP) + balanced Opening Balance journal
    num_open_ar = 620 if world.scale == 1 else 1400
    num_open_ap = 460 if world.scale == 1 else 1050
    open_ar_total = 0.0
    open_ap_total = 0.0

    for oi_idx in range(num_open_ar):
        cust = rng.choice(world.customers)
        doc_dt = dt.date(fy - 1, rng.randint(11, 12), rng.randint(1, 28))
        amt = round(math.exp(rng.gauss(8.85, 1.05)), 2)
        inv_doc = f"{id_style.sales_inv_prefix}{28500 + oi_idx:05d}"
        settle_dt = next_business_day(dt.date(fy, 1, 2) + dt.timedelta(days=rng.randint(1, 42)))
        rcpt_no = ids.receipt_no(settle_dt, rng)
        rcpt_entry = RawJournalEntry(
            posting_date=settle_dt,
            source="Cash Receipts",
            doc_no=rcpt_no,
            memo=f"Deposit - {cust.name}",
            lines=[("CASH 001", amt, 0.0), ("AR 001", 0.0, amt)],
            preparer_name="SYSTEM",
            preparer_id="",
            approver_name="",
            approver_id="",
        )
        out.entries.append(rcpt_entry)
        out.opening_items.append(
            {
                "type": "receivable",
                "party": f"{cust.name} ({cust.customer_id})",
                "document": inv_doc,
                "document_date": doc_dt.isoformat(),
                "amount": amt,
                "entry_ref": rcpt_entry,
            }
        )
        open_ar_total = round(open_ar_total + amt, 2)

    for oi_ap_idx in range(num_open_ap):
        sup = rng.choice(world.suppliers)
        doc_dt = dt.date(fy - 1, rng.randint(11, 12), rng.randint(1, 28))
        amt = round(math.exp(rng.gauss(8.55, 1.02)), 2)
        inv_doc = ids.supplier_invoice_no(sup, doc_dt, rng)
        pay_dt = next_payment_run_day(dt.date(fy, 1, 3) + dt.timedelta(days=rng.randint(0, 34)), pay_weekdays, end_date)
        payref, _ = ids.payref_no(pay_dt, rng)
        ap_clerk = rng.choice(ap_clerks)
        cd_app = treasury_mgr if (treasury_mgr.approval_limit is None or treasury_mgr.approval_limit >= amt) else cfo
        cd_entry = format_cd_payment_entry(
            post_date=pay_dt,
            supplier_name=sup.name,
            inv_doc_no=inv_doc,
            payref=payref,
            amount=amt,
            preparer=ap_clerk,
            approver=cd_app,
        )
        out.entries.append(cd_entry)
        out.opening_items.append(
            {
                "type": "payable",
                "party": f"{sup.name} ({sup.supplier_id})",
                "document": inv_doc,
                "document_date": doc_dt.isoformat(),
                "amount": amt,
                "entry_ref": cd_entry,
            }
        )
        open_ap_total = round(open_ap_total + amt, 2)

    # Opening balance lines matching owned sites, share register, and term loan
    size_mult = 1.0 if world.scale == 1 else 3.5
    cash_open = round(48500000.00 * size_mult + rng.uniform(100000, 4000000), 2)
    pay_cash_open = round(840000.00 * size_mult + rng.uniform(10000, 90000), 2)
    inv_open = round(24200000.00 * size_mult + rng.uniform(100000, 2000000), 2)
    fa_open = round(38600000.00 * size_mult + rng.uniform(100000, 3000000), 2)
    accum_depr_open = round(fa_open * 0.36, 2)
    accrued_open = round(485000.00 * size_mult + rng.uniform(5000, 55000), 2)
    stax_open = round(275000.00 * size_mult + rng.uniform(5000, 45000), 2)
    wh_open = round(395000.00 * size_mult + rng.uniform(5000, 45000), 2)
    share_cap = 2000000.00
    share_prem = 9000000.00

    open_lines: list[tuple[str, float, float]] = [
        ("CASH 001", cash_open, 0.0),
        ("CASH 002", pay_cash_open, 0.0),
        ("INVENTORY 001", inv_open, 0.0),
        ("FIXED ASSET 001", fa_open, 0.0),
        ("ACCUM DEPR 001", 0.0, accum_depr_open),
        ("ACCRUED 001", 0.0, accrued_open),
        ("SALES TAX 001", 0.0, stax_open),
        ("WH PAYABLE 001", 0.0, wh_open),
        ("AR 001", open_ar_total, 0.0),
        ("AP 001", 0.0, open_ap_total),
        ("LOAN 001", 0.0, world.term_loan_opening),
    ]
    for s in world.sites:
        if s.owned:
            open_lines.append(("LAND 001", s.land_cost, 0.0))
            open_lines.append(("BUILDINGS 001", s.building_cost, 0.0))
    open_lines.append(("SHARE CAPITAL 001", 0.0, share_cap))
    open_lines.append(("SHARE PREMIUM 001", 0.0, share_prem))
    dr_sum = round(sum(x[1] for x in open_lines), 2)
    cr_sum = round(sum(x[2] for x in open_lines), 2)
    retained = round(dr_sum - cr_sum, 2)
    if retained >= 0:
        open_lines.append(("CAPITAL 001", 0.0, retained))
    else:
        open_lines.append(("CAPITAL 001", round(-retained, 2), 0.0))

    out.entries.append(
        RawJournalEntry(
            posting_date=start_date,
            source="General",
            doc_no="Not applicable - internal journal",
            memo="Opening balances carried forward from prior-year close",
            lines=open_lines,
            preparer_name="SYSTEM",
            preparer_id="",
            approver_name=cfo.name,
            approver_id=cfo.person_id,
            is_opening=True,
        )
    )

    # Enumerate business days across 13 months (FY-01 .. (FY+1)-01)
    business_days: list[dt.date] = []
    cur_d = dt.date(fy, 1, 2)
    while cur_d <= end_date:
        if cur_d.weekday() < 5:
            business_days.append(cur_d)
        cur_d += dt.timedelta(days=1)

    goods_suppliers = [s for s in world.suppliers if s.category == "goods"]
    equip_suppliers = [s for s in world.suppliers if s.category == "equipment"] or goods_suppliers
    service_suppliers = [s for s in world.suppliers if s.category == "services"]
    claim_Accounts = ("TRAVEL 001", "MEALS 001", "OFFICE 001", "MARKETING 001")
    expense_staff = [e for e in world.employees if e.role in ("rep", "field", "buyer", "dept_mgr", "sales_mgr", "fin_mgr")]
    buyers = [e for e in world.employees if e.role == "buyer"]
    wh_ops = [e for e in world.employees if e.role in ("wh", "wh_sup")]

    # 2 & 3 & 5. Daily P2P, O2C, Expense Claims, and Bank charges
    sampled_bg_sales = 0
    sampled_bg_ap = 0
    sampled_bg_exp = 0

    for b_idx, b_day in enumerate(business_days):
        # Lumpy enterprise seasonality: quarter-end shipping/billing surges + holiday/summer dips
        dom_max = calendar.monthrange(b_day.year, b_day.month)[1]
        is_q_end_push = b_day.month in (3, 6, 9, 12) and b_day.day >= dom_max - 6
        is_m_end_push = b_day.day >= dom_max - 3
        is_holiday_dip = (b_day.month == 1 and b_day.day <= 6) or (b_day.month == 8 and 10 <= b_day.day <= 18) or (b_day.month == 12 and b_day.day >= 26 and not is_q_end_push)
        season = 1.0 + 0.10 * math.sin((b_day.month - 3) * math.pi / 6.0)
        if is_q_end_push:
            season *= 1.42 if b_day.month == 12 else 1.28
        elif is_m_end_push:
            season *= 1.16
        elif is_holiday_dip:
            season *= 0.68
        season *= rng.uniform(0.86, 1.16)

        # --- Order-to-Cash (Sales + Inventory COGS + Cash Receipts) ---
        n_sales = max(2, int(round(rng.gauss(25.6 * tx_mult * season, 4.2 * math.sqrt(tx_mult)))))
        for _ in range(n_sales):
            cust = rng.choice(world.customers)
            is_product = rng.random() < 0.88
            rev_code = "SERVICE REVENUE 001" if is_product else "SERVICE REVENUE 002"
            item = rng.choice(world.items)
            qty = max(1, int(round(math.exp(rng.gauss(3.85, 1.12)))))
            net_amt = round(qty * item.unit_price + rng.uniform(14.0, 85.0), 2)
            inv_no = ids.cust_inv_no(b_day, rng)

            attach_bg = sampled_bg_sales < 18 and rng.random() < (0.0028 / tx_mult)
            so_no = ids.sales_order_no(b_day, rng) if attach_bg else ""
            dn_no = ids.delivery_note_no(b_day, rng) if is_product else ""
            bspec: dict[str, Any] | None = None
            if attach_bg:
                sampled_bg_sales += 1
                bspec = {
                    "kind": "bg_sales",
                    "customer": cust,
                    "inv_no": inv_no,
                    "so_no": so_no,
                    "cpo_no": id_style.cpo_no(rng.randint(410000, 489999)),
                    "dn_no": dn_no,
                    "item": item,
                    "qty": qty,
                    "net": net_amt,
                    "is_product": is_product,
                }

            # ~1.4% bundled product + installation/commissioning multi-line Sales invoices (5 lines)
            if is_product and bspec is None and rng.random() < 0.014:
                prod_net = round(net_amt * 0.82, 2)
                svc_net = round(net_amt - prod_net, 2)
                frt_net = round(rng.uniform(45.0, 240.0), 2)
                tot_net = round(prod_net + svc_net + frt_net, 2)
                tax_v = round(tot_net * tax_rate, 2)
                gross_amt = round(tot_net + tax_v, 2)
                s_entry = RawJournalEntry(
                    posting_date=b_day,
                    source="Sales",
                    doc_no=inv_no,
                    memo=f"{cust.name} inv {inv_no} SR {cust.rep_emp_no}",
                    lines=[
                        ("AR 001", gross_amt, 0.0),
                        ("SERVICE REVENUE 001", 0.0, prod_net),
                        ("SERVICE REVENUE 002", 0.0, svc_net),
                        ("SERVICE REVENUE 002", 0.0, frt_net),
                        ("SALES TAX 001", 0.0, tax_v),
                    ],
                    preparer_name="SYSTEM",
                    preparer_id="",
                    approver_name="",
                    approver_id="",
                )
            else:
                s_entry, _, gross_amt = format_sales_invoice_entry(
                    post_date=b_day,
                    customer=cust,
                    inv_no=inv_no,
                    rev_acct_code=rev_code,
                    net_amount=net_amt,
                    tax_rate=tax_rate,
                    bundle_spec=bspec,
                )
            out.entries.append(s_entry)

            if is_product:
                cogs_amt = round(qty * item.standard_cost * rng.uniform(0.97, 1.03), 2)
                cogs_entry = RawJournalEntry(
                    posting_date=b_day,
                    source="Inventory",
                    doc_no=dn_no,
                    memo=f"Cost of goods sold relief on shipment {dn_no} for {inv_no}",
                    lines=[("COGS 001", cogs_amt, 0.0), ("INVENTORY 001", 0.0, cogs_amt)],
                    preparer_name="SYSTEM",
                    preparer_id="",
                    approver_name="",
                    approver_id="",
                    site_idx=site_idx_by_id.get(item.stocked_at),
                )
                out.entries.append(cogs_entry)
                if bspec is not None:
                    bspec["dn_entry"] = cogs_entry

            # Customer receipt collection
            collect_lag = cust.terms_days + rng.randint(-6, 12)
            rcpt_dt = next_business_day(b_day + dt.timedelta(days=max(2, collect_lag)))
            if rcpt_dt <= end_date:
                rcpt_no = ids.receipt_no(rcpt_dt, rng)
                out.entries.append(
                    RawJournalEntry(
                        posting_date=rcpt_dt,
                        source="Cash Receipts",
                        doc_no=rcpt_no,
                        memo=f"Deposit - {cust.name}",
                        lines=[("CASH 001", gross_amt, 0.0), ("AR 001", 0.0, gross_amt)],
                        preparer_name="SYSTEM",
                        preparer_id="",
                        approver_name="",
                        approver_id="",
                    )
                )

            # Routine small return / allowance credit notes (~2.2% of invoices)
            if rng.random() < 0.022:
                cn_dt = next_business_day(b_day + dt.timedelta(days=rng.randint(5, 24)))
                if cn_dt <= end_date:
                    cn_no = ids.credit_note_no(cn_dt, rng)
                    cn_net = round(net_amt * rng.uniform(0.15, 0.55), 2)
                    ar_c = rng.choice(ar_clerks)
                    cn_app = pick_valid_approver(world, rng, cn_net * (1.0 + tax_rate), ("sales_mgr", "sales_dir", "controller"), ar_c.person_id, cn_dt)
                    cn_bspec: dict[str, Any] | None = None
                    if sampled_bg_sales < 24 and rng.random() < (0.04 / tx_mult):
                        sampled_bg_sales += 1
                        cn_bspec = {
                            "kind": "bg_sales_cn",
                            "customer": cust,
                            "cn_no": cn_no,
                            "orig_inv_no": inv_no,
                        }
                    cn_entry, cn_gross = format_credit_note_entry(
                        post_date=cn_dt,
                        customer_name=cust.name,
                        cn_no=cn_no,
                        rev_acct_code=rev_code,
                        net_amount=cn_net,
                        tax_rate=tax_rate,
                        preparer=ar_c,
                        approver=cn_app,
                        bundle_spec=cn_bspec,
                    )
                    if cn_bspec is not None:
                        cn_bspec["gross_amt"] = cn_gross
                    out.entries.append(cn_entry)

        # --- Purchase-to-Pay (Accounts Payable + Cash Disbursements) ---
        n_ap = max(2, int(round(rng.gauss(24.6 * tx_mult * season, 4.0 * math.sqrt(tx_mult)))))
        for ap_i in range(n_ap):
            # ~0.22% routine shop-floor / lab equipment capex additions via AP
            is_capex_add = ap_i == 0 and (b_idx % 16 == 4)
            is_goods = (not is_capex_add) and (rng.random() < 0.64)
            if is_capex_add:
                sup = rng.choice(equip_suppliers)
            elif is_goods:
                sup = rng.choice(goods_suppliers)
            else:
                sup = rng.choice(service_suppliers)
            ap_clerk = rng.choice(ap_clerks)
            doc_no = ids.supplier_invoice_no(sup, b_day, rng)
            ap_item = rng.choice(world.items) if is_goods else None
            ap_qty = max(2, int(round(math.exp(rng.gauss(3.55, 1.08))))) if is_goods else 1

            if is_capex_add:
                amt = round(math.exp(rng.gauss(10.95, 0.55)), 2)
                acct_code = "FIXED ASSET 001"
                approver = pick_ap_approver(amt)
            elif is_goods and ap_item is not None:
                amt = round(ap_qty * ap_item.standard_cost * rng.uniform(0.95, 1.06), 2)
                acct_code = "INVENTORY 001"
                # 83% of goods invoices pass 3-way match auto-clear (Approver=""), ~17% have variance approval
                approver = None if rng.random() < 0.83 else pick_ap_approver(amt)
            else:
                acct_code = "REPAIRS 001" if rng.random() < 0.24 else sup.default_account_code
                amt = round(math.exp(rng.gauss(7.95, 1.18)), 2)
                approver = pick_ap_approver(amt)

            attach_ap_bg = (not is_capex_add) and sampled_bg_ap < 30 and rng.random() < (0.0048 / tx_mult)
            ap_bspec: dict[str, Any] | None = None
            if attach_ap_bg:
                sampled_bg_ap += 1
                po_num = ids.po_no(b_day - dt.timedelta(days=4), rng)
                req_emp = rng.choice(buyers)
                rec_emp = rng.choice(wh_ops)
                ap_bspec = {
                    "kind": "bg_ap",
                    "supplier": sup,
                    "doc_no": doc_no,
                    "po_no": po_num,
                    "amount": amt,
                    "requester": req_emp,
                    "receiver": rec_emp,
                    "item": ap_item,
                    "qty": ap_qty,
                    "approver": approver,
                }

            ap_entry = format_ap_invoice_entry(
                post_date=b_day,
                supplier=sup,
                doc_no=doc_no,
                acct_code=acct_code,
                amount=amt,
                preparer=ap_clerk,
                approver=approver,
                bundle_spec=ap_bspec,
            )
            if is_goods and ap_item is not None:
                ap_entry.site_idx = site_idx_by_id.get(ap_item.stocked_at)
            elif acct_code == "REPAIRS 001":
                ap_entry.site_idx = ap_i % len(world.sites)
            if ap_bspec is not None:
                ap_bspec["ap_entry"] = ap_entry
            out.entries.append(ap_entry)

            due_dt = b_day + dt.timedelta(days=sup.terms_days + rng.randint(-1, 4))
            pay_dt = next_payment_run_day(due_dt, pay_weekdays, end_date)
            if pay_dt <= end_date or rng.random() < 0.86:
                actual_pay_dt = min(pay_dt, end_date)
                payref, run_no = ids.payref_no(actual_pay_dt, rng)
                pay_clerk = rng.choice(ap_clerks)
                pay_app = (
                    treasury_mgr
                    if (treasury_mgr.approval_limit is None or treasury_mgr.approval_limit >= amt)
                    else cfo
                )
                cd_bspec = ap_bspec if (ap_bspec is not None and rng.random() < 0.30) else None
                cd_entry = format_cd_payment_entry(
                    post_date=actual_pay_dt,
                    supplier_name=sup.name,
                    inv_doc_no=doc_no,
                    payref=payref,
                    amount=amt,
                    preparer=pay_clerk,
                    approver=pay_app,
                    bundle_spec=cd_bspec,
                )
                out.entries.append(cd_entry)
                if ap_bspec is not None:
                    ap_bspec["cd_entry"] = cd_entry
                    ap_bspec["payref"] = payref
                    ap_bspec["run_no"] = run_no
                    ap_bspec["pay_dt"] = actual_pay_dt

            # ~0.25% routine duplicate/erroneous vendor bill reversed via REV- before payment
            if (not attach_ap_bg) and (not is_capex_add) and rng.random() < 0.0025:
                rev_dt = next_business_day(b_day + dt.timedelta(days=rng.randint(2, 9)))
                if rev_dt <= end_date:
                    dup_doc = f"{doc_no}-A"
                    ids._used.add(dup_doc)
                    out.entries.append(
                        format_ap_invoice_entry(
                            post_date=b_day,
                            supplier=sup,
                            doc_no=dup_doc,
                            acct_code=acct_code,
                            amount=amt,
                            preparer=ap_clerk,
                            approver=approver,
                        )
                    )
                    rev_app = pick_ap_approver(amt)
                    out.entries.append(
                        RawJournalEntry(
                            posting_date=rev_dt,
                            source="Accounts Payable",
                            doc_no=f"{id_style.rev_prefix}{dup_doc}",
                            memo=f"{sup.name} reversal {dup_doc}",
                            lines=[("AP 001", amt, 0.0), (acct_code, 0.0, amt)],
                            preparer_name=ap_clerk.name,
                            preparer_id=ap_clerk.person_id,
                            approver_name=rev_app.name,
                            approver_id=rev_app.person_id,
                            site_idx=ap_entry.site_idx,
                        )
                    )

        # --- Expense Claims ---
        exp_acct_pool = ("TRAVEL 001", "MEALS 001", "OFFICE 001", "MARKETING 001")
        exp_acct_weights = (0.48, 0.26, 0.18, 0.08)
        n_exp = max(1, int(round(rng.gauss(7.4 * tx_mult, 2.0 * math.sqrt(tx_mult)))))
        for _ in range(n_exp):
            claimant = rng.choice(expense_staff)
            ec_no = ids.expense_claim_no(b_day, rng)
            n_lines = rng.choices((1, 2, 3), weights=(0.50, 0.31, 0.19))[0]
            chosen_accts: list[str] = []
            while len(chosen_accts) < n_lines:
                cand_a = rng.choices(exp_acct_pool, weights=exp_acct_weights)[0]
                if cand_a not in chosen_accts:
                    chosen_accts.append(cand_a)
            line_tuples: list[tuple[str, float, float]] = []
            tot_claim = 0.0
            for c_acct in chosen_accts:
                if c_acct == "TRAVEL 001" and rng.random() < 0.07:
                    lamt = float(rng.randint(180, int(world.control["expense_second_approval"]) - 25))
                else:
                    lamt = round(math.exp(rng.gauss(4.45, 0.92)), 2)
                line_tuples.append((c_acct, lamt, 0.0))
                tot_claim = round(tot_claim + lamt, 2)
            line_tuples.append(("CASH 001", 0.0, tot_claim))

            # Per POL-EXP: direct manager approves within threshold; Financial Controller (policy owner) gives second approval above threshold
            mgr = world.emp_by_pid.get(claimant.manager_pid)
            if mgr and (mgr.approval_limit is None or mgr.approval_limit >= tot_claim) and tot_claim < float(world.control["expense_second_approval"]):
                exp_app = mgr
            else:
                exp_app = controller if (controller.person_id != claimant.person_id and (controller.approval_limit is None or controller.approval_limit >= tot_claim)) else cfo

            exp_bspec: dict[str, Any] | None = None
            if sampled_bg_exp < 16 and rng.random() < (0.0085 / tx_mult):
                sampled_bg_exp += 1
                exp_bspec = {
                    "kind": "bg_exp",
                    "claimant": claimant,
                    "approver": exp_app,
                    "ec_no": ec_no,
                    "c_dt": b_day,
                    "tot_claim": tot_claim,
                    "line_tuples": list(line_tuples[:-1]),
                }

            out.entries.append(
                RawJournalEntry(
                    posting_date=b_day,
                    source="Expense Claims",
                    doc_no=ec_no,
                    memo=f"Expense claim {ec_no} employee {claimant.employee_no}",
                    lines=line_tuples,
                    preparer_name=claimant.name,
                    preparer_id=claimant.person_id,
                    approver_name=exp_app.name,
                    approver_id=exp_app.person_id,
                    bundle_spec=exp_bspec,
                )
            )

        # --- Bank service charges & interest income (posted on periodic statement/sweep days ~40% of business days) ---
        if b_idx % 5 in (1, 3):
            n_fee = rng.randint(3, 6) if world.scale == 1 else rng.randint(28, 52)
            ym_tag = f"{b_day.year}-{b_day.month:02d}"
            for _ in range(n_fee):
                fee_amt = round(math.exp(rng.gauss(3.05, 0.65)), 2)
                out.entries.append(
                    RawJournalEntry(
                        posting_date=b_day,
                        source="Bank",
                        doc_no=f"{id_style.bank_stmt_prefix}{ym_tag}",
                        memo="Bank service charge",
                        lines=[("BANK FEES 001", fee_amt, 0.0), ("CASH 001", 0.0, fee_amt)],
                        preparer_name="SYSTEM",
                        preparer_id="",
                        approver_name="",
                        approver_id="",
                    )
                )
            n_int = rng.randint(1, 3) if world.scale == 1 else rng.randint(12, 22)
            for _ in range(n_int):
                int_amt = round(math.exp(rng.gauss(6.75, 0.75)), 2)
                out.entries.append(
                    RawJournalEntry(
                        posting_date=b_day,
                        source="Bank",
                        doc_no=f"{id_style.bank_stmt_prefix}{ym_tag}",
                        memo="Interest credited",
                        lines=[("CASH 001", int_amt, 0.0), ("INTEREST 001", 0.0, int_amt)],
                        preparer_name="SYSTEM",
                        preparer_id="",
                        approver_name="",
                        approver_id="",
                    )
                )

    # 4 & 6 & 7 & 8 & 9. Monthly & Quarterly Scheduled Processes across 13 periods
    periods: list[tuple[int, int]] = [(fy, m) for m in range(1, 13)] + [(fy + 1, 1)]
    tl_id = id_style.term_loan_id
    rcf_id = id_style.rcf_id
    tl_balance = world.term_loan_opening
    rcf_balance = 0.0
    out.loan_statements[tl_id] = []
    out.loan_statements[rcf_id] = []
    for s in world.sites:
        if not s.owned:
            out.rent_schedules[s.lease_id] = []

    pending_accruals: list[tuple[dt.date, str, float, RawJournalEntry]] = []
    prev_wh_payable = wh_open
    prev_stax_payable = round(stax_open, 2)

    for p_idx, (yr, mo) in enumerate(periods):
        ym = f"{yr}-{mo:02d}"
        last_dom = calendar.monthrange(yr, mo)[1]
        if yr == fy + 1 and mo == 1:
            last_dom = 30
        month_end_bday = dt.date(yr, mo, last_dom)
        while month_end_bday.weekday() >= 5:
            month_end_bday -= dt.timedelta(days=1)

        month_start_bday = next_business_day(dt.date(yr, mo, 2))

        # Reverse prior month's accruals across the first 3 business days of the new month
        for rev_i, (_, acc_code, acc_amt, orig_acc_entry) in enumerate(pending_accruals):
            rev_dt = next_business_day(dt.date(yr, mo, 2 + (rev_i % 4)))
            gl_c = rng.choice(gl_clerks)
            app_c = pick_valid_approver(world, rng, acc_amt, ("fin_mgr", "controller", "cfo"), gl_c.person_id, rev_dt)
            rev_entry = RawJournalEntry(
                posting_date=rev_dt,
                source="General",
                doc_no="Not applicable - internal journal",
                memo="",  # filled after orig_acc_entry gets assigned_entry_no!
                lines=[("ACCRUED 001", acc_amt, 0.0), (acc_code, 0.0, acc_amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=app_c.name,
                approver_id=app_c.person_id,
            )
            out.entries.append(rev_entry)
            out.accrual_pairs.append((orig_acc_entry, rev_entry))
        pending_accruals = []

        # Leased site rent wires run together on the monthly property payment date
        rent_batch_dt = next_business_day(dt.date(yr, mo, 3))
        for s_idx_r, s in enumerate(world.sites):
            if s.owned:
                continue
            w_no = ids.wire_no(rent_batch_dt, rng)
            gl_c = rng.choice(gl_clerks)
            rent_app = pick_valid_approver(world, rng, s.monthly_rent, ("treasury", "controller", "fin_mgr", "cfo"), gl_c.person_id, rent_batch_dt)
            rent_entry = RawJournalEntry(
                posting_date=rent_batch_dt,
                source="Property",
                doc_no=w_no,
                memo=f"Wire payment - {s.lessor_name} rent {s.label} {ym}",
                lines=[("RENT 001", s.monthly_rent, 0.0), ("CASH 001", 0.0, s.monthly_rent)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=rent_app.name,
                approver_id=rent_app.person_id,
                site_idx=s_idx_r,
            )
            out.entries.append(rent_entry)
            out.rent_schedules[s.lease_id].append(
                {
                    "period": ym,
                    "paid_on": rent_batch_dt.isoformat(),
                    "amount": s.monthly_rent,
                    "entry_ref": rent_entry,
                }
            )

        # Prior-month payroll withholdings & sales tax remittance + filing
        prev_yr, prev_mo = (yr - 1, 12) if mo == 1 else (yr, mo - 1)
        prev_ym = f"{prev_yr}-{prev_mo:02d}"
        wh_dt = next_business_day(dt.date(yr, mo, 6))
        wh_wire = ids.wire_no(wh_dt, rng)
        gl_c = rng.choice(gl_clerks)
        wh_app = pick_valid_approver(world, rng, prev_wh_payable, ("treasury", "controller", "cfo"), gl_c.person_id, wh_dt)
        wh_entry = RawJournalEntry(
            posting_date=wh_dt,
            source="General",
            doc_no=wh_wire,
            memo=f"Wire payment - Federal Tax Deposit Service payroll withholdings {prev_ym}",
            lines=[("WH PAYABLE 001", prev_wh_payable, 0.0), ("CASH 001", 0.0, prev_wh_payable)],
            preparer_name=gl_c.name,
            preparer_id=gl_c.person_id,
            approver_name=wh_app.name,
            approver_id=wh_app.person_id,
        )
        out.entries.append(wh_entry)
        out.tax_filings.append(
            {
                "filed_on": wh_dt.isoformat(),
                "tax": "payroll withholdings",
                "period": prev_ym,
                "authority": "Federal Tax Deposit Service",
                "amount": prev_wh_payable,
                "entry_ref": wh_entry,
            }
        )

        stax_dt = next_business_day(dt.date(yr, mo, 19))
        stax_wire = ids.wire_no(stax_dt, rng)
        stax_app = pick_valid_approver(world, rng, prev_stax_payable, ("treasury", "controller", "cfo"), gl_c.person_id, stax_dt)
        stax_entry = RawJournalEntry(
            posting_date=stax_dt,
            source="General",
            doc_no=stax_wire,
            memo=f"Wire payment - State Department of Revenue sales tax {prev_ym}",
            lines=[("SALES TAX 001", prev_stax_payable, 0.0), ("CASH 001", 0.0, prev_stax_payable)],
            preparer_name=gl_c.name,
            preparer_id=gl_c.person_id,
            approver_name=stax_app.name,
            approver_id=stax_app.person_id,
        )
        out.entries.append(stax_entry)
        out.tax_filings.append(
            {
                "filed_on": stax_dt.isoformat(),
                "tax": "sales tax",
                "period": prev_ym,
                "authority": "State Department of Revenue",
                "amount": prev_stax_payable,
                "entry_ref": stax_entry,
            }
        )
        prev_stax_payable = round(rng.uniform(240000.0, 380000.0) * (1.0 if world.scale == 1 else 6.0), 2)

        # Monthly Payroll Run (around 26th of month)
        pay_run_dt = dt.date(yr, mo, 26)
        while pay_run_dt.weekday() >= 5:
            pay_run_dt -= dt.timedelta(days=1)

        month_net_payroll = 0.0
        month_wh_total = 0.0
        for emp_idx_p, emp in enumerate(world.employees):
            if emp.hire_date > pay_run_dt:
                continue
            if emp.leave_date is not None and emp.leave_date < dt.date(yr, mo, 1):
                continue
            gross = round(emp.monthly_gross * rng.uniform(0.99, 1.02), 2)
            er_tax = round(gross * 0.0765, 2)
            wh_amt = round(gross * 0.285 + er_tax, 2)
            net_pay = round(gross + er_tax - wh_amt, 2)
            month_net_payroll = round(month_net_payroll + net_pay, 2)
            month_wh_total = round(month_wh_total + wh_amt, 2)
            pay_bspec: dict[str, Any] | None = None
            if yr == fy and mo in (2, 5, 8, 11) and emp_idx_p == (mo * 17) % 80:
                pay_bspec = {
                    "kind": "bg_payroll",
                    "emp": emp,
                    "ym": ym,
                    "pay_dt": pay_run_dt,
                    "net_pay": net_pay,
                    "jv_no": ids.jv_no(pay_run_dt, rng),
                }
            out.entries.append(
                RawJournalEntry(
                    posting_date=pay_run_dt,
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
                    bundle_spec=pay_bspec,
                )
            )

        prev_wh_payable = month_wh_total
        out.entries.append(
            RawJournalEntry(
                posting_date=pay_run_dt,
                source="Bank",
                doc_no=f"{id_style.transfer_prefix}{ym}",
                memo=f"Payroll funding transfer {ym}",
                lines=[("CASH 002", month_net_payroll, 0.0), ("CASH 001", 0.0, month_net_payroll)],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
            )
        )

        # Monthly Depreciation
        depr_amt = round((fa_open / 120.0) + sum(s.building_cost for s in world.sites if s.owned) / 360.0, 2)
        out.entries.append(
            RawJournalEntry(
                posting_date=month_end_bday,
                source="General",
                doc_no="Not applicable - internal journal",
                memo=f"Monthly depreciation {ym}",
                lines=[("DEPR EXPENSE 001", depr_amt, 0.0), ("ACCUM DEPR 001", 0.0, depr_amt)],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
            )
        )

        # Treasury: Term Loan & RCF activity
        tl_int = round(tl_balance * (world.term_loan_rate / 100.0) / 12.0, 2)
        gl_t = rng.choice(gl_clerks)
        tl_acc_entry = RawJournalEntry(
            posting_date=month_end_bday,
            source="Treasury",
            doc_no=f"{tl_id}-INT-{ym}",
            memo=f"Interest accrual {tl_id} {ym}",
            lines=[("INTEREST EXPENSE 001", tl_int, 0.0), ("ACCRUED INTEREST 001", 0.0, tl_int)],
            preparer_name=gl_t.name,
            preparer_id=gl_t.person_id,
            approver_name=treasury_mgr.name,
            approver_id=treasury_mgr.person_id,
        )
        out.entries.append(tl_acc_entry)
        due_next = dt.date(yr + (1 if mo == 12 else 0), 1 if mo == 12 else mo + 1, 5)
        out.loan_statements[tl_id].append(
            {
                "date": month_end_bday.isoformat(),
                "entry_ref": tl_acc_entry,
                "type": "interest accrual",
                "period": ym,
                "due_on": due_next.isoformat(),
                "amount": tl_int,
                "balance": tl_balance,
            }
        )
        if due_next <= end_date:
            pay_int_dt = next_business_day(due_next)
            int_wire = ids.wire_no(pay_int_dt, rng)
            tl_pay_entry = RawJournalEntry(
                posting_date=pay_int_dt,
                source="Treasury",
                doc_no=int_wire,
                memo=f"Interest {tl_id} {ym} {world.lender_name}",
                lines=[("ACCRUED INTEREST 001", tl_int, 0.0), ("CASH 001", 0.0, tl_int)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=treasury_mgr.name,
                approver_id=treasury_mgr.person_id,
            )
            out.entries.append(tl_pay_entry)
            out.loan_statements[tl_id].append(
                {
                    "date": pay_int_dt.isoformat(),
                    "entry_ref": tl_pay_entry,
                    "type": "interest payment",
                    "period": ym,
                    "due_on": due_next.isoformat(),
                    "amount": tl_int,
                    "balance": tl_balance,
                }
            )

        # Monthly cycle-count adjustments across stocked sites (plus full quarterly count)
        cycle_sites = world.sites if (yr == fy and mo in (3, 6, 9, 12)) else world.sites[1 : min(3, len(world.sites))]
        q_lbl = f"Q{((mo - 1) // 3) + 1}"
        for s_idx_sc, s in enumerate(cycle_sites):
            sc_doc = id_style.sc_doc_no(yr, q_lbl if (yr == fy and mo in (3, 6, 9, 12)) else f"{mo:02d}", s.site_id)
            sc_amt = round(math.exp(rng.gauss(7.85, 0.85)), 2)
            is_shortage = rng.random() < 0.65
            sc_lines = (
                [("INVENTORY ADJ 001", sc_amt, 0.0), ("INVENTORY 001", 0.0, sc_amt)]
                if is_shortage
                else [("INVENTORY 001", sc_amt, 0.0), ("INVENTORY ADJ 001", 0.0, sc_amt)]
            )
            sc_app = pick_gl_approver(sc_amt, gl_t.person_id)
            sc_bspec: dict[str, Any] | None = None
            if yr == fy and mo in (3, 6, 9, 12) and s_idx_sc == 0:
                sc_bspec = {
                    "kind": "bg_inv_count",
                    "site": s,
                    "sc_doc": sc_doc,
                    "jv_no": ids.jv_no(month_end_bday, rng),
                    "amount": sc_amt,
                    "is_shortage": is_shortage,
                    "sc_dt": month_end_bday,
                    "preparer": gl_t,
                    "approver": sc_app,
                    "counter": rng.choice(wh_ops),
                }
            out.entries.append(
                RawJournalEntry(
                    posting_date=month_end_bday,
                    source="Inventory",
                    doc_no=sc_doc,
                    memo=f"Stock count adjustment {sc_doc}",
                    lines=sc_lines,
                    preparer_name=gl_t.name,
                    preparer_id=gl_t.person_id,
                    approver_name=sc_app.name,
                    approver_id=sc_app.person_id,
                    bundle_spec=sc_bspec,
                    site_idx=site_idx_by_id.get(s.site_id),
                )
            )

        # Quarterly Term Loan principal instalment & Insurance instalments
        if yr == fy and mo in (3, 6, 9, 12):
            q_num = mo // 3
            prin_step = 200000.00
            tl_balance = round(tl_balance - prin_step, 2)
            prin_wire = ids.wire_no(month_end_bday, rng)
            prin_app = pick_gl_approver(prin_step, gl_t.person_id)
            prin_entry = RawJournalEntry(
                posting_date=month_end_bday,
                source="Treasury",
                doc_no=prin_wire,
                memo=f"Instalment {q_num} {tl_id} {world.lender_name}",
                lines=[("LOAN 001", prin_step, 0.0), ("CASH 001", 0.0, prin_step)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=prin_app.name,
                approver_id=prin_app.person_id,
            )
            out.entries.append(prin_entry)
            out.loan_statements[tl_id].append(
                {
                    "date": month_end_bday.isoformat(),
                    "entry_ref": prin_entry,
                    "type": "principal repayment",
                    "period": ym,
                    "due_on": month_end_bday.isoformat(),
                    "amount": prin_step,
                    "balance": tl_balance,
                }
            )

            # Quarterly insurance policy instalments
            ins_dt = next_business_day(dt.date(yr, mo, 10))
            for pol in world.insurance_policies:
                ins_wire = ids.wire_no(ins_dt, rng)
                ins_amt = float(pol["quarterly_instalment"])
                ins_app = pick_valid_approver(world, rng, ins_amt, ("treasury", "controller", "fin_mgr"), gl_t.person_id, ins_dt)
                ins_entry = RawJournalEntry(
                    posting_date=ins_dt,
                    source="General",
                    doc_no=ins_wire,
                    memo=f"Wire payment - {world.insurer_name} premium {pol['policy_no']} {ym}",
                    lines=[("INSURANCE 001", ins_amt, 0.0), ("CASH 001", 0.0, ins_amt)],
                    preparer_name=gl_t.name,
                    preparer_id=gl_t.person_id,
                    approver_name=ins_app.name,
                    approver_id=ins_app.person_id,
                )
                out.entries.append(ins_entry)
                pol["journal_entries"].append((ym, ins_amt, ins_entry))

        # RCF drawdown in month 3 and partial repayment in month 9
        if yr == fy and mo == 3:
            draw_dt = next_business_day(dt.date(yr, 3, 17))
            draw_amt = 300000.00
            rcf_balance = draw_amt
            draw_entry = RawJournalEntry(
                posting_date=draw_dt,
                source="Treasury",
                doc_no=f"{rcf_id}-DRW-{ym}",
                memo=f"Drawdown {rcf_id} {world.lender_name}",
                lines=[("CASH 001", draw_amt, 0.0), ("LOAN 002", 0.0, draw_amt)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=cfo.name,
                approver_id=cfo.person_id,
            )
            out.entries.append(draw_entry)
            out.loan_statements[rcf_id].append(
                {
                    "date": draw_dt.isoformat(),
                    "entry_ref": draw_entry,
                    "type": "drawdown",
                    "period": ym,
                    "due_on": "-",
                    "amount": draw_amt,
                    "balance": rcf_balance,
                }
            )
        if yr == fy and mo == 9 and rcf_balance > 0:
            rep_dt = next_business_day(dt.date(yr, 9, 22))
            rep_amt = 150000.00
            rcf_balance = round(rcf_balance - rep_amt, 2)
            rep_wire = ids.wire_no(rep_dt, rng)
            rep_entry = RawJournalEntry(
                posting_date=rep_dt,
                source="Treasury",
                doc_no=rep_wire,
                memo=f"Repayment {rcf_id} {world.lender_name}",
                lines=[("LOAN 002", rep_amt, 0.0), ("CASH 001", 0.0, rep_amt)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=treasury_mgr.name,
                approver_id=treasury_mgr.person_id,
            )
            out.entries.append(rep_entry)
            out.loan_statements[rcf_id].append(
                {
                    "date": rep_dt.isoformat(),
                    "entry_ref": rep_entry,
                    "type": "repayment",
                    "period": ym,
                    "due_on": "-",
                    "amount": rep_amt,
                    "balance": rcf_balance,
                }
            )

        if rcf_balance > 0:
            rcf_int = round(rcf_balance * (world.rcf_rate / 100.0) / 12.0, 2)
            rcf_acc = RawJournalEntry(
                posting_date=month_end_bday,
                source="Treasury",
                doc_no=f"{rcf_id}-INT-{ym}",
                memo=f"Interest accrual {rcf_id} {ym}",
                lines=[("INTEREST EXPENSE 001", rcf_int, 0.0), ("ACCRUED INTEREST 001", 0.0, rcf_int)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=treasury_mgr.name,
                approver_id=treasury_mgr.person_id,
            )
            out.entries.append(rcf_acc)
            out.loan_statements[rcf_id].append(
                {
                    "date": month_end_bday.isoformat(),
                    "entry_ref": rcf_acc,
                    "type": "interest accrual",
                    "period": ym,
                    "due_on": due_next.isoformat(),
                    "amount": rcf_int,
                    "balance": rcf_balance,
                }
            )
            if due_next <= end_date:
                pay_rcf_dt = next_business_day(due_next)
                rcf_wire = ids.wire_no(pay_rcf_dt, rng)
                rcf_pay = RawJournalEntry(
                    posting_date=pay_rcf_dt,
                    source="Treasury",
                    doc_no=rcf_wire,
                    memo=f"Interest {rcf_id} {ym} {world.lender_name}",
                    lines=[("ACCRUED INTEREST 001", rcf_int, 0.0), ("CASH 001", 0.0, rcf_int)],
                    preparer_name=gl_t.name,
                    preparer_id=gl_t.person_id,
                    approver_name=treasury_mgr.name,
                    approver_id=treasury_mgr.person_id,
                )
                out.entries.append(rcf_pay)
                out.loan_statements[rcf_id].append(
                    {
                        "date": pay_rcf_dt.isoformat(),
                        "entry_ref": rcf_pay,
                        "type": "interest payment",
                        "period": ym,
                        "due_on": due_next.isoformat(),
                        "amount": rcf_int,
                        "balance": rcf_balance,
                    }
                )

        # Mid-year Property Purchase & Dividend
        if yr == fy and mo == 2:
            pt_dt = next_business_day(dt.date(fy, 2, 18))
            pt_wire = ids.wire_no(pt_dt, rng)
            pt_land = 100000.00
            pt_bldg = 215000.00
            pt_fees = 10000.00
            pt_total = pt_land + pt_bldg + pt_fees
            seller_name = "Crestline Industrial Properties LLC"
            br1_id = id_style.board_res_id(fy, 1)
            pt_entry = RawJournalEntry(
                posting_date=pt_dt,
                source="Property",
                doc_no=pt_wire,
                memo=f"Wire payment - {seller_name} purchase of Expansion annex",
                lines=[
                    ("LAND 001", pt_land, 0.0),
                    ("BUILDINGS 001", pt_bldg, 0.0),
                    ("PROF FEES 001", pt_fees, 0.0),
                    ("CASH 001", 0.0, pt_total),
                ],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=cfo.name,
                approver_id=cfo.person_id,
            )
            out.entries.append(pt_entry)
            out.property_purchase = {
                "file_id": id_style.prop_purchase_id,
                "seller": seller_name,
                "agreement_date": dt.date(fy, 2, 5).isoformat(),
                "settlement_date": pt_dt.isoformat(),
                "price": pt_land + pt_bldg,
                "land": pt_land,
                "building": pt_bldg,
                "closing_costs": pt_fees,
                "resolution": br1_id,
                "entry_ref": pt_entry,
            }

        if yr == fy and mo == 5:
            decl_dt = next_business_day(dt.date(fy, 5, 15))
            paid_dt = next_business_day(dt.date(fy, 6, 9))
            div_amt = 450000.00
            br2_id = id_style.board_res_id(fy, 2)
            decl_entry = RawJournalEntry(
                posting_date=decl_dt,
                source="General",
                doc_no="Not applicable - internal journal",
                memo=f"Dividend declared per board resolution {br2_id}",
                lines=[("CAPITAL 001", div_amt, 0.0), ("DIVIDENDS PAYABLE 001", 0.0, div_amt)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=cfo.name,
                approver_id=cfo.person_id,
            )
            div_wire = ids.wire_no(paid_dt, rng)
            paid_entry = RawJournalEntry(
                posting_date=paid_dt,
                source="General",
                doc_no=div_wire,
                memo=f"Wire payment - {world.parent_company} dividend distribution",
                lines=[("DIVIDENDS PAYABLE 001", div_amt, 0.0), ("CASH 001", 0.0, div_amt)],
                preparer_name=gl_t.name,
                preparer_id=gl_t.person_id,
                approver_name=cfo.name,
                approver_id=cfo.person_id,
            )
            out.entries.append(decl_entry)
            out.entries.append(paid_entry)
            out.capital_event = {
                "event_id": id_style.cap_event_id(fy, 1),
                "declared_on": decl_dt.isoformat(),
                "paid_on": paid_dt.isoformat(),
                "amount": div_amt,
                "resolution": br2_id,
                "decl_entry_ref": decl_entry,
                "paid_entry_ref": paid_entry,
            }

        # Period accruals, reclasses, and legitimate non-AP contractor/counsel wires
        acc_accts = ("UTILITIES 001", "PROF FEES 001", "FREIGHT 001", "REPAIRS 001", "MARKETING 001", "OFFICE 001", "RENT 001")
        n_accruals = int(round(36 * tx_mult))
        for acc_i in range(n_accruals):
            a_code = rng.choice(acc_accts)
            a_amt = round(math.exp(rng.gauss(8.45, 1.05)), 2)
            gl_c = rng.choice(gl_clerks)
            # Spread interim & close accruals across the closing window (days 24..last_dom)
            acc_dom = last_dom if acc_i < (n_accruals // 3) else max(22, last_dom - (acc_i % 6))
            acc_dt = dt.date(yr, mo, min(last_dom, acc_dom))
            while acc_dt.weekday() >= 5:
                acc_dt -= dt.timedelta(days=1)
            app_c = pick_gl_approver(a_amt, gl_c.person_id)
            label_words = world.chart.account_name_for_canonical(a_code).lower()
            acc_entry = RawJournalEntry(
                posting_date=acc_dt,
                source="General",
                doc_no="Not applicable - internal journal",
                memo=f"Accrual - {label_words} {ym}",
                lines=[(a_code, a_amt, 0.0), ("ACCRUED 001", 0.0, a_amt)],
                preparer_name=gl_c.name,
                preparer_id=gl_c.person_id,
                approver_name=app_c.name,
                approver_id=app_c.person_id,
            )
            out.entries.append(acc_entry)
            if p_idx < len(periods) - 1:
                pending_accruals.append((acc_dt, a_code, a_amt, acc_entry))

        n_reclass = int(round(48 * tx_mult))
        for _ in range(n_reclass):
            src_c, dst_c = rng.sample(acc_accts, k=2)
            rc_amt = round(math.exp(rng.gauss(8.15, 1.05)), 2)
            rc_dt = next_business_day(dt.date(yr, mo, rng.randint(4, min(27, last_dom))))
            if rc_dt.month != mo:
                rc_dt = month_end_bday
            gl_c = rng.choice(gl_clerks)
            app_c = pick_gl_approver(rc_amt, gl_c.person_id)
            label_words = world.chart.account_name_for_canonical(dst_c).lower()
            out.entries.append(
                RawJournalEntry(
                    posting_date=rc_dt,
                    source="General",
                    doc_no="Not applicable - internal journal",
                    memo=f"Reclass {label_words} per account review",
                    lines=[(dst_c, rc_amt, 0.0), (src_c, 0.0, rc_amt)],
                    preparer_name=gl_c.name,
                    preparer_id=gl_c.person_id,
                    approver_name=app_c.name,
                    approver_id=app_c.person_id,
                )
            )

        n_wires = int(round(36 * tx_mult))
        for w_i in range(n_wires):
            cp = rng.choice(world.non_ap_counterparties)
            w_dt = next_business_day(dt.date(yr, mo, rng.randint(2, min(27, last_dom))))
            if w_dt.month != mo:
                w_dt = month_end_bday
            w_no = ids.wire_no(w_dt, rng)
            w_amt = round(math.exp(rng.gauss(8.85, 0.95)), 2)
            gl_c = rng.choice(gl_clerks)
            app_c = pick_gl_approver(w_amt, gl_c.person_id)
            w_bspec: dict[str, Any] | None = None
            if (w_i < 2 and world.scale == 1) or (world.scale > 1 and w_i == 0):
                w_bspec = {
                    "kind": "bg_general_wire",
                    "cp": cp,
                    "w_no": w_no,
                    "jv_no": ids.jv_no(w_dt, rng),
                    "amount": w_amt,
                    "w_dt": w_dt,
                    "preparer": gl_c,
                    "approver": app_c,
                }
            out.entries.append(
                RawJournalEntry(
                    posting_date=w_dt,
                    source="General",
                    doc_no=w_no,
                    memo=f"Wire payment - {cp['name']} {cp['purpose']}",
                    lines=[(cp["account_code"], w_amt, 0.0), ("CASH 001", 0.0, w_amt)],
                    preparer_name=gl_c.name,
                    preparer_id=gl_c.person_id,
                    approver_name=app_c.name,
                    approver_id=app_c.person_id,
                    bundle_spec=w_bspec,
                )
            )

    return out
