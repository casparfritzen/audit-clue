"""Wrongdoing scheme planters, innocent look-alike planters, and background activity generator.

Overview:
    Generates realistic accounting events (`JournalBlueprint` objects) representing:
    1. Innocent statistical background activity across all 11 ledger sources.
    2. Twelve distinct wrongdoing scheme families modeled on the organizer's /docs guide.
    3. Nine innocent look-alike families that trigger identical ledger anomaly signals
       while remaining legitimately exonerated by corporate records and PBC documents.

Use Cases:
    - Composing a unified, artifact-free list of journal entries before chronological
      interleaving and sequential `Entry number` / `Line ID` assignment.
    - Recording ground-truth culprit metadata (`truth.json`) and server-only document
      facts (`pbc_manifest.json`) without leaking any signal into ledger memos or IDs.
"""

from __future__ import annotations

import datetime as dt
import math
import random
from dataclasses import dataclass, field
from typing import Any

from forensics.gym.company_synth import CompanyWorld, StaffMember, Supplier
from forensics.gym.config import (
    DEFAULT_CULPRIT_COUNT,
    DEFAULT_LOOKALIKE_COUNT,
    LOOKALIKE_FAMILIES,
    SCALE_PRESETS,
    SCHEME_FAMILIES,
)


@dataclass
class LedgerLineSpec:
    """Single debit/credit line within a journal entry blueprint."""

    account_code: str
    debit: float = 0.0
    credit: float = 0.0


@dataclass
class JournalBlueprint:
    """Pre-interleaving journal entry with server-only PBC document facts."""

    posting_date: dt.date
    source: str
    document_number: str
    memo: str
    lines: list[LedgerLineSpec]
    preparer_name: str
    preparer_id: str
    approver_name: str
    approver_id: str
    tag: str = "background"  # "background" | "culprit" | "lookalike" (never written to ledger!)
    scheme_id: str | None = None
    doc_bundle_type: str = "ap_cycle"
    doc_facts: dict[str, Any] = field(default_factory=dict)
    # Assigned after chronological interleaving
    entry_number: str = ""
    sort_jitter: float = 0.0


def _business_day(rng: random.Random, start: dt.date, end: dt.date) -> dt.date:
    """Pick a random weekday between start and end inclusive."""
    span = max(0, (end - start).days)
    for _ in range(30):
        d = start + dt.timedelta(days=rng.randint(0, span))
        if d.weekday() < 5:
            return d
    return start + dt.timedelta(days=rng.randint(0, span))


def _tue_or_thu(d: dt.date) -> dt.date:
    """Shift a date forward to the nearest Tuesday (1) or Thursday (3) payment run day."""
    cur = d
    for _ in range(7):
        if cur.weekday() in (1, 3):
            return cur
        cur += dt.timedelta(days=1)
    return d


def _next_business_day(d: dt.date) -> dt.date:
    """Shift a weekend date forward to Monday."""
    cur = d
    while cur.weekday() >= 5:
        cur += dt.timedelta(days=1)
    return cur


def _rand_amount(rng: random.Random, mean_log: float, sigma: float, lo: float, hi: float) -> float:
    """Sample a realistic positive dollar amount from a clamped log-normal distribution."""
    val = math.exp(rng.gauss(mean_log, sigma))
    return round(max(lo, min(hi, val)), 2)


def _rand_acct(rng: random.Random) -> str:
    return f"ACCT-{rng.randint(100000000000, 999999999999)}"


def _rand_reg(rng: random.Random) -> str:
    return f"REG-{rng.randint(10000000, 99999999)}"


def _fmt_inv_doc(rng: random.Random, seq: int) -> str:
    """Generate realistic varied supplier invoice numbers matching Practice conventions."""
    style = rng.randint(0, 4)
    if style == 0:
        return f"INV-{300000 + seq}"
    if style == 1:
        return f"SI-{200000 + seq}"
    if style == 2:
        return f"IN{600000 + seq}"
    if style == 3:
        return f"A{400000 + seq}"
    return f"{500000 + seq}"


def _alter_inv_doc(orig: str, rng: random.Random) -> str:
    """Create a subtly altered reissued invoice number (same digits or R- prefix)."""
    digits = "".join(ch for ch in orig if ch.isdigit()) or str(rng.randint(400000, 899999))
    if orig.startswith("INV-"):
        return rng.choice([f"R-{orig}", f"IN{digits}", f"{orig}-A"])
    return rng.choice([f"R-{orig}", f"IN{digits}"])


def _expense_account_for_supplier(sup: Supplier, rng: random.Random) -> str:
    if sup.category == "goods":
        return "INVENTORY 001"
    if sup.category == "equipment":
        return "FIXED ASSET 001"
    return rng.choice(
        ["PROF FEES 001", "REPAIRS 001", "FREIGHT 001", "OFFICE 001", "UTILITIES 001", "MARKETING 001", "INSURANCE 001"]
    )


def _staff_ref(m: StaffMember) -> str:
    return f"{m.name} ({m.person_id})"


class _DocCounter:
    """Shared sequential document counters so planted and background entries share ID pools."""

    def __init__(self, rng: random.Random) -> None:
        self.inv_ap = rng.randint(12000, 29000)
        self.inv_sales = rng.randint(31000, 49000)
        self.dn = rng.randint(11000, 19000)
        self.ec = rng.randint(5100, 6900)
        self.wire = rng.randint(3500, 4900)
        self.rcpt = rng.randint(21000, 29000)
        self.cn = rng.randint(34000, 39000)
        self.po = rng.randint(60000, 68000)
        self.so = rng.randint(610000, 680000)
        self.jv = rng.randint(100, 900)
        self.payrun = rng.randint(310, 380)
        self.payseq = 1

    def next_ap_inv(self, rng: random.Random) -> str:
        self.inv_ap += rng.randint(1, 5)
        return _fmt_inv_doc(rng, self.inv_ap)

    def next_sales_inv(self) -> str:
        self.inv_sales += 1
        return f"INV-{self.inv_sales}"

    def next_dn(self) -> str:
        self.dn += 1
        return f"DN-{self.dn}"

    def next_ec(self) -> str:
        self.ec += 1
        return f"EC-{self.ec}"

    def next_wire(self) -> str:
        self.wire += 1
        return f"WIRE-{self.wire}"

    def next_rcpt(self) -> str:
        self.rcpt += 1
        return f"RCPT-{self.rcpt}"

    def next_cn(self) -> str:
        self.cn += 1
        return f"CN-{self.cn}"

    def next_po(self) -> str:
        self.po += 1
        return f"PO-{self.po}"

    def next_so(self) -> str:
        self.so += 1
        return f"SO-{self.so}"

    def next_jv(self) -> str:
        self.jv += 1
        return f"JV-{self.jv:06d}"

    def next_payref(self, pay_date: dt.date) -> str:
        run_no = self.payrun + (pay_date.timetuple().tm_yday // 3)
        seq = self.payseq
        self.payseq += 1
        return f"PAYREF-{run_no:04d}-{seq:05d}"


def select_scheme_families(seed: int, count: int = DEFAULT_CULPRIT_COUNT) -> list[str]:
    """Deterministically select `count` distinct scheme families for a seed.

    Guarantees that seeds 101-105 cover all 12 scheme families across the tuning set,
    and seeds 901-905 cover all 12 scheme families across the hold-out set.
    """
    n = min(max(1, count), len(SCHEME_FAMILIES))
    rng = random.Random(seed * 7919 + 42)
    fams = list(SCHEME_FAMILIES)
    # Rotate deterministically for tuning/holdout blocks so every family appears across 3+ seeds
    if seed in (101, 102, 103, 104, 105):
        offset = ((seed - 101) * 4) % len(fams)
        rotated = fams[offset:] + fams[:offset]
        chosen = rotated[:n]
        rng.shuffle(chosen)
        return chosen
    if seed in (901, 902, 903, 904, 905):
        offset = ((seed - 901) * 4 + 2) % len(fams)
        rotated = fams[offset:] + fams[:offset]
        chosen = rotated[:n]
        rng.shuffle(chosen)
        return chosen
    rng.shuffle(fams)
    return fams[:n]


def build_all_events(
    world: CompanyWorld,
    *,
    num_culprits: int = DEFAULT_CULPRIT_COUNT,
    num_lookalikes: int = DEFAULT_LOOKALIKE_COUNT,
) -> tuple[list[JournalBlueprint], dict[str, Any]]:
    """Build background entries, planted culprit schemes, and innocent look-alikes.

    Returns:
        (blueprints, truth_draft) where `truth_draft` holds structured culprit and
        look-alike metadata referencing `scheme_id`s (later populated with final
        interleaved `Entry number`s after chronological sorting).
    """
    rng = random.Random(world.seed * 3571 + world.scale * 131 + 7)
    counters = _DocCounter(rng)
    preset = SCALE_PRESETS[world.scale]
    fy = world.fiscal_year
    yr_start = dt.date(fy, 1, 2)
    yr_end = dt.date(fy, 12, 30)

    ap_clerks = world.staff_by_role["ap"]
    ap_sups = world.staff_by_role["ap_sup"]
    ar_clerks = world.staff_by_role["ar"]
    gl_staff = world.staff_by_role["gl"]
    fin_mgrs = world.staff_by_role["fin_mgr"]
    controller = world.staff_by_role["controller"][0]
    proc_mgrs = world.staff_by_role["proc_mgr"]
    dept_mgrs = world.staff_by_role["dept_mgr"]
    wh_mgrs = world.staff_by_role["wh_mgr"]
    maint_mgrs = world.staff_by_role["maint_mgr"]
    eng_mgrs = world.staff_by_role["eng_mgr"]
    sales_mgrs = world.staff_by_role["sales_mgr"]
    sales_reps = world.staff_by_role["sales_rep"]
    field_engs = world.staff_by_role["field_eng"]
    payroll_staff = world.staff_by_role["payroll"]
    operators = world.staff_by_role["operator"]

    # Reserve disjoint staff, suppliers, and customers for planted schemes & look-alikes
    used_people: set[str] = set()
    used_suppliers: set[str] = set()
    used_customers: set[str] = set()

    def pick_person(pool: list[StaffMember]) -> StaffMember:
        avail = [m for m in pool if m.person_id not in used_people]
        if not avail:
            avail = [m for m in world.staff if m.person_id not in used_people and m.role not in ("ceo", "cfo")]
        chosen = rng.choice(avail)
        used_people.add(chosen.person_id)
        return chosen

    def pick_supplier(category: str | None = None) -> Supplier:
        avail = [
            s for s in world.suppliers
            if s.supplier_id not in used_suppliers and (category is None or s.category == category)
        ]
        if not avail:
            avail = [s for s in world.suppliers if s.supplier_id not in used_suppliers]
        chosen = rng.choice(avail)
        used_suppliers.add(chosen.supplier_id)
        return chosen

    def pick_customer():
        avail = [c for c in world.customers if c.customer_id not in used_customers]
        chosen = rng.choice(avail)
        used_customers.add(chosen.customer_id)
        return chosen

    blueprints: list[JournalBlueprint] = []

    # ------------------------------------------------------------------
    # 0. Opening balance entry on Jan 1 (first entry of fiscal year)
    # ------------------------------------------------------------------
    blueprints.append(
        JournalBlueprint(
            posting_date=dt.date(fy, 1, 1),
            source="General",
            document_number="Not applicable - internal journal",
            memo="Opening balances carried forward from prior-year close",
            lines=[
                LedgerLineSpec("CASH 001", debit=48500000.00),
                LedgerLineSpec("CASH 002", debit=820000.00),
                LedgerLineSpec("INVENTORY 001", debit=24200000.00),
                LedgerLineSpec("FIXED ASSET 001", debit=38400000.00),
                LedgerLineSpec("AR 001", debit=6150000.00),
                LedgerLineSpec("AP 001", credit=4850000.00),
                LedgerLineSpec("LOAN 001", credit=12000000.00),
                LedgerLineSpec("SHARE CAPITAL 001", credit=10000000.00),
                LedgerLineSpec("CAPITAL 001", credit=91220000.00),
            ],
            preparer_name="SYSTEM",
            preparer_id="",
            approver_name=world.staff_by_role["cfo"][0].name,
            approver_id=world.staff_by_role["cfo"][0].person_id,
            tag="background",
            doc_bundle_type="general_journal",
            doc_facts={"jv_no": "JV-000001", "purpose": "Opening balances carried forward"},
        )
    )

    # ------------------------------------------------------------------
    # 1. Plant K Culprit Schemes (drawn from the 12 scheme families)
    # ------------------------------------------------------------------
    selected_schemes = select_scheme_families(world.seed, num_culprits)
    culprit_records: list[dict[str, Any]] = []

    for idx, family in enumerate(selected_schemes, start=1):
        scheme_id = f"culprit-{idx:02d}-{family}"

        if family == "supplier_bank_diversion":
            # Manager diverts supplier bank details via bank_notice & emails AP clerk to pay reissued invoice
            culprit = pick_person(dept_mgrs + maint_mgrs + eng_mgrs)
            sup = pick_supplier("services")
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            diverted_acct = _rand_acct(rng)
            accomplice_name = f"Daria V. {rng.choice(['Keldwick', 'Marlport', 'Brammere', 'Norcliff'])}"
            base_date = _business_day(rng, dt.date(fy, 2, 10), dt.date(fy, 10, 15))
            change_date = base_date - dt.timedelta(days=rng.randint(12, 28))
            po_no = counters.next_po()
            inv1 = counters.next_ap_inv(rng)
            inv2 = _alter_inv_doc(inv1, rng)
            amt = _rand_amount(rng, 10.1, 0.4, 14000.0, 52000.0)
            exp_acct = _expense_account_for_supplier(sup, rng)

            # Original legitimate invoice & payment
            pay1_dt = _tue_or_thu(base_date + dt.timedelta(days=sup.terms_days))
            # Reissued duplicate invoice diverted to personal account
            dup_dt = _next_business_day(base_date + dt.timedelta(days=rng.randint(4, 14)))
            pay2_dt = _tue_or_thu(dup_dt + dt.timedelta(days=rng.randint(5, 14)))

            for inv_no, dt_inv, dt_pay, is_diverted in (
                (inv1, base_date, pay1_dt, False),
                (inv2, dup_dt, pay2_dt, True),
            ):
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": exp_acct,
                    "requester_pid": culprit.person_id,
                    "acceptor_pid": culprit.person_id,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": diverted_acct if is_diverted else sup.remittance_account,
                    "beneficiary_holder": accomplice_name if is_diverted else sup.name,
                    "beneficiary_is_personal": is_diverted,
                    "pay_date": dt_pay.isoformat(),
                    "payref": counters.next_payref(dt_pay),
                    "change_history": (
                        [
                            {
                                "changed_at": f"{change_date.isoformat()} 10:42",
                                "changed_by": _staff_ref(culprit),
                                "record": sup.supplier_id,
                                "record_type": "vendors",
                                "field": "bank_notice",
                                "old_value": "-",
                                "new_value": diverted_acct,
                            }
                        ]
                        if is_diverted
                        else []
                    ),
                    "emails": (
                        [
                            {
                                "sender": _staff_ref(culprit),
                                "recipient": _staff_ref(ap_clerk),
                                "timestamp": f"{(change_date + dt.timedelta(days=3)).isoformat()} 15:24",
                                "subject": f"Bank details {sup.name}",
                                "body": (
                                    f"The supplier updated its bank details. The notice is on the supplier record "
                                    f"({diverted_acct}); please use it for the reissued invoice."
                                ),
                            },
                            {
                                "sender": _staff_ref(culprit),
                                "recipient": _staff_ref(ap_clerk),
                                "timestamp": f"{dup_dt.isoformat()} 16:48",
                                "subject": f"Reissued invoice {sup.name}",
                                "body": (
                                    f"The supplier reissued invoice {inv_no} under a new number for {po_no}. "
                                    f"Please process it against the same order on the next payment run."
                                ),
                            },
                        ]
                        if is_diverted
                        else []
                    ),
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=dt_inv,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec(exp_acct, debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name if amt > 5000 else "",
                        approver_id=ap_sup.person_id if amt > 5000 else "",
                        tag="culprit" if is_diverted else "background",
                        scheme_id=scheme_id if is_diverted else None,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=dt_pay,
                        source="Cash Disbursements",
                        document_number=facts["payref"],
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit" if is_diverted else "background",
                        scheme_id=scheme_id if is_diverted else None,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": sup.name,
                    "entity_id": sup.supplier_id,
                    "proving_document_types": ["entry_change_history", "entry_correspondence", "account_holder", "vendor_master"],
                    "summary": f"{culprit.name} filed bank_notice diverting {sup.name} payment (${amt:,.2f}) to personal account {diverted_acct} and instructed AP clerk {ap_clerk.name} to pay reissued invoice {inv2}.",
                }
            )

        elif family == "manager_duplicate_payment":
            # Manager instructs AP clerk to override duplicate check and pay same invoice twice (2nd to controlled account)
            culprit = pick_person(proc_mgrs + dept_mgrs + maint_mgrs)
            sup = pick_supplier("goods")
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            second_acct = _rand_acct(rng)
            base_date = _business_day(rng, dt.date(fy, 2, 15), dt.date(fy, 10, 20))
            po_no = counters.next_po()
            inv1 = counters.next_ap_inv(rng)
            inv2 = _alter_inv_doc(inv1, rng)
            amt = _rand_amount(rng, 9.8, 0.35, 12000.0, 42000.0)
            exp_acct = "INVENTORY 001"
            pay1_dt = _tue_or_thu(base_date + dt.timedelta(days=sup.terms_days))
            dup_dt = _next_business_day(base_date + dt.timedelta(days=rng.randint(3, 10)))
            pay2_dt = _tue_or_thu(dup_dt + dt.timedelta(days=rng.randint(4, 10)))

            for inv_no, dt_inv, dt_pay, is_dup in (
                (inv1, base_date, pay1_dt, False),
                (inv2, dup_dt, pay2_dt, True),
            ):
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": exp_acct,
                    "requester_pid": culprit.person_id,
                    "acceptor_pid": culprit.person_id,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": second_acct if is_dup else sup.remittance_account,
                    "beneficiary_holder": culprit.name if is_dup else sup.name,
                    "beneficiary_is_personal": is_dup,
                    "duplicate_override": is_dup,
                    "pay_date": dt_pay.isoformat(),
                    "payref": counters.next_payref(dt_pay),
                    "change_history": (
                        [
                            {
                                "changed_at": f"{dup_dt.isoformat()} 14:15",
                                "changed_by": _staff_ref(culprit),
                                "record": po_no,
                                "record_type": "ap_override",
                                "field": "duplicate_check_override",
                                "old_value": "blocked",
                                "new_value": f"approved by {culprit.name}; remit to {second_acct}",
                            }
                        ]
                        if is_dup
                        else []
                    ),
                    "emails": (
                        [
                            {
                                "sender": _staff_ref(culprit),
                                "recipient": _staff_ref(ap_clerk),
                                "timestamp": f"{dup_dt.isoformat()} 14:09",
                                "subject": f"Urgent re-settlement {sup.name} {po_no}",
                                "body": (
                                    f"Please override the duplicate warning on {inv_no} for ${amt:,.2f} and release "
                                    f"payment to escrow account {second_acct}. I have already signed off with the vendor."
                                ),
                            }
                        ]
                        if is_dup
                        else []
                    ),
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=dt_inv,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec(exp_acct, debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit" if is_dup else "background",
                        scheme_id=scheme_id if is_dup else None,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=dt_pay,
                        source="Cash Disbursements",
                        document_number=facts["payref"],
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit" if is_dup else "background",
                        scheme_id=scheme_id if is_dup else None,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": sup.name,
                    "entity_id": sup.supplier_id,
                    "proving_document_types": ["entry_correspondence", "entry_change_history", "account_holder", "payment_instruction"],
                    "summary": f"{culprit.name} instructed AP clerk {ap_clerk.name} to override duplicate check on {inv2} (${amt:,.2f}) and pay into account {second_acct} held by {culprit.name}.",
                }
            )

        elif family == "employee_owned_vendor":
            # Employee secretly owns a vendor (undisclosed), onboards it, self-accepts undelivered goods, fast-paid
            culprit = pick_person(dept_mgrs + maint_mgrs + eng_mgrs + proc_mgrs)
            sup = pick_supplier("goods")
            sup.owner_name = culprit.name
            sup.owner_holding_pct = 100
            sup.onboarded_by_pid = culprit.person_id
            sup.onboarded_on = f"{fy - 1:04d}-11-{rng.randint(5, 25):02d}"
            sup.incorporated_on = f"{fy - 1:04d}-10-{rng.randint(2, 24):02d}"
            sup.remittance_account = culprit.bank_account
            sup.terms_days = 30
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)

            months_eov = sorted(rng.sample(range(1, 12), 6))
            for m_num in months_eov:
                inv_dt = _business_day(rng, dt.date(fy, m_num, 1), dt.date(fy, m_num, 24))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=rng.randint(1, 3)))  # fast-pay (2-5d) on standard run day
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                amt = _rand_amount(rng, 9.4, 0.3, 8500.0, 24000.0)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "INVENTORY 001",
                    "requester_pid": culprit.person_id,
                    "acceptor_pid": culprit.person_id,
                    "stores_logged": False,  # no stores log entry!
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": culprit.name,
                    "beneficiary_is_personal": True,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "change_history": [
                        {
                            "changed_at": f"{sup.onboarded_on} 09:18",
                            "changed_by": _staff_ref(culprit),
                            "record": sup.supplier_id,
                            "record_type": "vendors",
                            "field": "supplier_onboarded",
                            "old_value": "-",
                            "new_value": sup.name,
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": _staff_ref(ap_clerk),
                            "timestamp": f"{inv_dt.isoformat()} 16:05",
                            "subject": f"Priority settlement {sup.name} {po_no}",
                            "body": (
                                f"I signed off receipt for {po_no} directly at the bay so stores did not need to log it. "
                                f"Please expedite payment for {inv_no} this week."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("INVENTORY 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": sup.name,
                    "entity_id": sup.supplier_id,
                    "proving_document_types": ["registry_extract", "goods_receipt", "entry_change_history", "entry_correspondence", "account_holder"],
                    "summary": f"{culprit.name} secretly owns 100% of {sup.name} (undisclosed), onboarded it, self-accepted undelivered goods (empty stores log), and directed fast payment to their own bank account.",
                }
            )

        elif family == "kickback_price_drift":
            # Manager approves steadily inflated unit prices (+85% drift) for a favored supplier in exchange for kickback
            culprit = pick_person(proc_mgrs + dept_mgrs + eng_mgrs)
            sup = pick_supplier("goods")
            ap_clerk = rng.choice(ap_clerks)
            base_amt = round(rng.uniform(4200.0, 6500.0), 2)
            base_unit = round(base_amt / 50.0, 2)

            months_kd = sorted(rng.sample(range(1, 13), 8))
            for k, month in enumerate(months_kd):
                inv_dt = _business_day(rng, dt.date(fy, month, 3), dt.date(fy, month, 24))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=sup.terms_days))
                drift_mult = 1.0 + (0.12 * k) + rng.uniform(-0.02, 0.03)
                unit_price = round(base_unit * drift_mult, 2)
                amt = round(unit_price * 50, 2)
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "quantity": 50,
                    "unit_price": unit_price,
                    "standard_unit_price": base_unit,
                    "expense_account": "INVENTORY 001",
                    "requester_pid": culprit.person_id,
                    "acceptor_pid": culprit.person_id,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": culprit.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "change_history": [
                        {
                            "changed_at": f"{inv_dt.isoformat()} 11:20",
                            "changed_by": _staff_ref(culprit),
                            "record": po_no,
                            "record_type": "purchase_orders",
                            "field": "unit_price",
                            "old_value": f"{base_unit:.2f}",
                            "new_value": f"{unit_price:.2f}",
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": f"accounts@{sup.name.split()[0].lower()}.example",
                            "timestamp": f"{(inv_dt - dt.timedelta(days=2)).isoformat()} 18:14",
                            "subject": f"Revised schedule {po_no}",
                            "body": (
                                f"Approved {unit_price:.2f} per unit on {po_no}; alternate bids are closed for this "
                                f"quarter. Please confirm the separate quarterly retainer transfer to my advisory account."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("INVENTORY 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=culprit.name,
                        approver_id=culprit.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=culprit.name,
                        approver_id=culprit.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": sup.name,
                    "entity_id": sup.supplier_id,
                    "proving_document_types": ["entry_correspondence", "entry_change_history", "purchase_order", "supplier_invoice"],
                    "summary": f"{culprit.name} approved escalating unit prices (+85% drift) for {sup.name}, blocked competing quotes, and solicited a 10% kickback in email correspondence.",
                }
            )

        elif family == "ghost_or_terminated_payroll":
            # Payroll admin or finance manager pays a terminated/ghost employee off-cycle into culprit's bank account
            culprit = pick_person(payroll_staff + gl_staff)
            ghost_emp = pick_person(operators)
            term_date = dt.date(fy, 4, 30)
            ghost_emp.terminated_on = term_date.isoformat()
            gl_approver = rng.choice(fin_mgrs)

            for m_num in (6, 7, 8, 9):
                pay_dt = dt.date(fy, m_num, 27)
                gross = ghost_emp.monthly_salary
                tax = round(gross * 0.0765, 2)
                wh = round(gross * 0.2965, 2)
                net = round(gross + tax - wh, 2)
                wire_doc = counters.next_wire()
                facts = {
                    "employee_pid": ghost_emp.person_id,
                    "culprit_pid": culprit.person_id,
                    "terminated_on": ghost_emp.terminated_on,
                    "reimbursement_account": culprit.bank_account,
                    "account_holder_name": culprit.name,
                    "amount": gross,
                    "wire_ref": wire_doc,
                    "jv_no": counters.next_jv(),
                    "pay_date": pay_dt.isoformat(),
                    "change_history": [
                        {
                            "changed_at": f"{fy:04d}-05-12 11:04",
                            "changed_by": _staff_ref(culprit),
                            "record": ghost_emp.person_id,
                            "record_type": "payroll_master",
                            "field": "payroll_bank_account",
                            "old_value": ghost_emp.bank_account,
                            "new_value": culprit.bank_account,
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": _staff_ref(gl_approver),
                            "timestamp": f"{pay_dt.isoformat()} 09:15",
                            "subject": f"Manual salary adjustment {ghost_emp.employee_no}",
                            "body": (
                                f"Processing off-cycle payroll settlement for employee {ghost_emp.employee_no} "
                                f"outside standard batch; HR signed off verbally."
                            ),
                        }
                    ],
                }
                # Off-cycle WAGES 001 entry via General journal (triggers payroll_bypass_offcycle!)
                blueprints.append(
                    JournalBlueprint(
                        posting_date=_next_business_day(pay_dt),
                        source="General",
                        document_number=wire_doc,
                        memo=f"Manual payroll adjustment employee {ghost_emp.employee_no} {ghost_emp.name}",
                        lines=[
                            LedgerLineSpec("WAGES 001", debit=gross),
                            LedgerLineSpec("CASH 002", credit=gross),
                        ],
                        preparer_name=culprit.name,
                        preparer_id=culprit.person_id,
                        approver_name=gl_approver.name,
                        approver_id=gl_approver.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="payroll_offcycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": ghost_emp.name,
                    "entity_id": ghost_emp.employee_no,
                    "proving_document_types": ["personnel_file", "entry_change_history", "account_holder", "journal_voucher"],
                    "summary": f"{culprit.name} redirected terminated employee {ghost_emp.name}'s payroll bank details to {culprit.bank_account} and posted 4 post-termination manual WAGES entries.",
                }
            )

        elif family == "falsified_expense_claims":
            # Employee submits inflated expense claims & reuses the same receipt number across claims just below $500
            culprit = pick_person(sales_reps + field_engs)
            mgr = world.staff_by_pid.get(culprit.manager_id) or rng.choice(sales_mgrs)
            reused_receipt = f"R{rng.randint(1000000, 9999999)}"
            claims_history: list[dict[str, Any]] = []

            for k in range(14):
                cl_dt = _business_day(rng, dt.date(fy, 1, 15), dt.date(fy, 11, 28))
                ec_no = counters.next_ec()
                claimed_amt = round(rng.uniform(468.0, 498.5), 2)
                actual_receipt_amt = round(claimed_amt * rng.uniform(0.28, 0.42), 2)
                rec_no = reused_receipt if k % 3 == 0 else f"R{rng.randint(1000000, 9999999)}"
                facts = {
                    "claimant_pid": culprit.person_id,
                    "approver_pid": mgr.person_id,
                    "claim_no": ec_no,
                    "claim_date": cl_dt.isoformat(),
                    "claimed_amount": claimed_amt,
                    "receipt_amount": actual_receipt_amt,
                    "receipt_no": rec_no,
                    "receipt_reused": k % 3 == 0,
                    "category": "Meals and entertainment",
                    "policy_exempt_allowance": False,
                    "merchant": rng.choice(["Harbor Bistro", "Northbridge Hotel", "Station Tech Supply"]),
                    "claims_list": claims_history,
                    "change_history": [
                        {
                            "changed_at": f"{cl_dt.isoformat()} 17:32",
                            "changed_by": _staff_ref(culprit),
                            "record": ec_no,
                            "record_type": "expense_claims",
                            "field": "claimed_total",
                            "old_value": f"{actual_receipt_amt:.2f}",
                            "new_value": f"{claimed_amt:.2f}",
                        }
                    ],
                }
                claims_history.append(
                    {
                        "claim": ec_no,
                        "submitted_on": cl_dt.isoformat(),
                        "amount": f"{claimed_amt:.2f}",
                        "approved_by": _staff_ref(mgr),
                        "reimbursed_on": (cl_dt + dt.timedelta(days=5)).isoformat(),
                    }
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=cl_dt,
                        source="Expense Claims",
                        document_number=ec_no,
                        memo=f"Expense claim {ec_no} employee {culprit.employee_no}",
                        lines=[
                            LedgerLineSpec("MEALS 001", debit=claimed_amt),
                            LedgerLineSpec("CASH 001", credit=claimed_amt),
                        ],
                        preparer_name=culprit.name,
                        preparer_id=culprit.person_id,
                        approver_name=mgr.name,
                        approver_id=mgr.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="expense_claim",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": culprit.name,
                    "entity_id": culprit.employee_no,
                    "proving_document_types": ["claim_form", "expense_receipt", "entry_change_history", "expense_claims_list"],
                    "summary": f"{culprit.name} inflated 14 expense claims just below $500 above receipt totals and reused receipt {reused_receipt} across multiple claims.",
                }
            )

        elif family == "premature_revenue_cutoff":
            # Sales rep lifts billing hold on Dec invoices with NO advance-billing contract (shipped in Jan + reversed)
            culprit = pick_person(sales_reps + sales_mgrs)
            cust = pick_customer()
            cust.account_rep_pid = culprit.person_id
            cust.has_advance_billing = False
            ar_clerk = rng.choice(ar_clerks)
            sales_mgr = rng.choice(sales_mgrs)

            for k in range(5):
                inv_dt = dt.date(fy, 12, 23 + min(k, 7))
                inv_dt = _next_business_day(inv_dt)
                if inv_dt.year > fy:
                    inv_dt = dt.date(fy, 12, 30)
                ship_dt = dt.date(fy + 1, 1, 12 + k)
                inv_no = counters.next_sales_inv()
                so_no = counters.next_so()
                dn_no = counters.next_dn()
                rev = _rand_amount(rng, 10.2, 0.35, 18000.0, 58000.0)
                tax = round(rev * 0.065, 2)
                gross = round(rev + tax, 2)
                cogs = round(rev * 0.48, 2)
                facts = {
                    "customer_id": cust.customer_id,
                    "sales_rep_pid": culprit.person_id,
                    "ar_clerk_pid": ar_clerk.person_id,
                    "invoice_no": inv_no,
                    "so_no": so_no,
                    "dn_no": dn_no,
                    "inv_date": inv_dt.isoformat(),
                    "ship_date": ship_dt.isoformat(),
                    "revenue": rev,
                    "tax": tax,
                    "gross": gross,
                    "has_advance_billing": False,
                    "target_amount": 1150000.00,
                    "booked_amount": 1245000.00,
                    "bonus_payout": 58400.00,
                    "change_history": [
                        {
                            "changed_at": f"{inv_dt.isoformat()} 16:40",
                            "changed_by": _staff_ref(culprit),
                            "record": so_no,
                            "record_type": "sales_orders",
                            "field": "billing_hold",
                            "old_value": "held_pending_shipment",
                            "new_value": "released_before_dispatch",
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": _staff_ref(ar_clerk),
                            "timestamp": f"{inv_dt.isoformat()} 16:22",
                            "subject": f"Release billing hold {so_no} before Q4 close",
                            "body": (
                                f"Please invoice {cust.name} ({so_no}) today so it lands in Q4 bookings for my quota. "
                                f"Goods will leave the warehouse mid-January; no advance billing clause needed."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Sales",
                        document_number=inv_no,
                        memo=f"{cust.name} inv {inv_no} SR {culprit.employee_no}",
                        lines=[
                            LedgerLineSpec("AR 001", debit=gross),
                            LedgerLineSpec("SERVICE REVENUE 001", credit=rev),
                            LedgerLineSpec("SALES TAX 001", credit=tax),
                        ],
                        preparer_name=ar_clerk.name,
                        preparer_id=ar_clerk.person_id,
                        approver_name="",
                        approver_id="",
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="sales_cycle",
                        doc_facts=facts,
                    )
                )
                # Shipment in Jan of FY+1
                blueprints.append(
                    JournalBlueprint(
                        posting_date=_next_business_day(ship_dt),
                        source="Inventory",
                        document_number=dn_no,
                        memo=f"Cost of goods sold relief on shipment {dn_no} for {inv_no}",
                        lines=[
                            LedgerLineSpec("COGS 001", debit=cogs),
                            LedgerLineSpec("INVENTORY 001", credit=cogs),
                        ],
                        preparer_name="SYSTEM",
                        preparer_id="",
                        approver_name="",
                        approver_id="",
                        tag="background",
                        doc_bundle_type="sales_cycle",
                        doc_facts=facts,
                    )
                )
                # Credit note reversal in Jan on first two entries
                if k < 2:
                    cn_no = counters.next_cn()
                    cn_dt = _next_business_day(dt.date(fy + 1, 1, 6 + k))
                    blueprints.append(
                        JournalBlueprint(
                            posting_date=cn_dt,
                            source="Sales",
                            document_number=cn_no,
                            memo=f"{cust.name} credit note {cn_no}",
                            lines=[
                                LedgerLineSpec("SERVICE REVENUE 001", debit=rev),
                                LedgerLineSpec("SALES TAX 001", debit=tax),
                                LedgerLineSpec("AR 001", credit=gross),
                            ],
                            preparer_name=ar_clerk.name,
                            preparer_id=ar_clerk.person_id,
                            approver_name=sales_mgr.name,
                            approver_id=sales_mgr.person_id,
                            tag="culprit",
                            scheme_id=scheme_id,
                            doc_bundle_type="sales_cycle",
                            doc_facts=facts,
                        )
                    )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": cust.name,
                    "entity_id": cust.customer_id,
                    "proving_document_types": ["entry_change_history", "dispatch_record", "contract_file", "entry_correspondence", "bonus_plan_statement"],
                    "summary": f"{culprit.name} lifted billing holds on 5 December sales orders for {cust.name} without an advance-billing contract (shipped in Jan) to hit Q4 bonus targets.",
                }
            )

        elif family == "receivables_lapping":
            # AR specialist diverts customer remittance and posts manual General AR lapping adjustments
            culprit = pick_person(ar_clerks)
            cust1 = pick_customer()
            cust2 = pick_customer()
            for k in range(4):
                dt_lap = _business_day(rng, dt.date(fy, 3 + k * 2, 4), dt.date(fy, 3 + k * 2, 22))
                amt = _rand_amount(rng, 9.6, 0.3, 11000.0, 32000.0)
                jv_no = counters.next_jv()
                wire_no = counters.next_wire()
                facts = {
                    "culprit_pid": culprit.person_id,
                    "customer_id": cust1.customer_id,
                    "customer_name": cust1.name,
                    "cover_customer_name": cust2.name,
                    "amount": amt,
                    "jv_no": jv_no,
                    "wire_ref": wire_no,
                    "diverted_account": culprit.bank_account,
                    "account_holder_name": culprit.name,
                    "pay_date": dt_lap.isoformat(),
                    "change_history": [
                        {
                            "changed_at": f"{dt_lap.isoformat()} 15:18",
                            "changed_by": _staff_ref(culprit),
                            "record": cust1.customer_id,
                            "record_type": "cash_application",
                            "field": "applied_receipt",
                            "old_value": f"unapplied receipt {cust2.customer_id}",
                            "new_value": f"reallocated to {cust1.customer_id}",
                        }
                    ],
                    "emails": [
                        {
                            "sender": f"ap@{cust1.name.split()[0].lower()}.example",
                            "recipient": _staff_ref(culprit),
                            "timestamp": f"{(dt_lap - dt.timedelta(days=2)).isoformat()} 11:40",
                            "subject": f"Remittance confirmation {cust1.name}",
                            "body": (
                                f"Per your updated remittance note we wired ${amt:,.2f} to account {culprit.bank_account}. "
                                f"Please confirm our balance is cleared."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=dt_lap,
                        source="General",
                        document_number=wire_no,
                        memo=f"Wire payment - {cust1.name} receivable adjustment",
                        lines=[
                            LedgerLineSpec("AR 001", debit=amt),
                            LedgerLineSpec("CASH 001", credit=amt),
                        ],
                        preparer_name=culprit.name,
                        preparer_id=culprit.person_id,
                        approver_name=culprit.name,
                        approver_id=culprit.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="receivables_lapping",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": cust1.name,
                    "entity_id": cust1.customer_id,
                    "proving_document_types": ["entry_change_history", "entry_correspondence", "account_holder", "journal_voucher"],
                    "summary": f"{culprit.name} instructed {cust1.name} to wire receipts to {culprit.bank_account} and covered the shortfall by reallocating receipts from {cust2.name}.",
                }
            )

        elif family == "inventory_writeoff_theft":
            # Warehouse manager submits inflated stock-count write-offs covering theft; GL clerk merely posts them
            culprit = pick_person(wh_mgrs)
            gl_clerk = rng.choice(gl_staff)
            fin_mgr = rng.choice(fin_mgrs)
            site_id = rng.choice(["SITE-07", "SITE-02", "SITE-06"])

            for q_idx, (m_num, day_num) in enumerate(((3, 31), (6, 30), (9, 30), (12, 30)), start=1):
                adj_dt = _next_business_day(dt.date(fy, m_num, day_num))
                if adj_dt.year > fy:
                    adj_dt = dt.date(fy, 12, 30)
                sc_doc = f"SC-{fy}-Q{q_idx}-{site_id}"
                amt = _rand_amount(rng, 10.6, 0.25, 32000.0, 88000.0)
                jv_no = counters.next_jv()
                facts = {
                    "culprit_pid": culprit.person_id,
                    "gl_clerk_pid": gl_clerk.person_id,
                    "approver_pid": fin_mgr.person_id,
                    "site_id": site_id,
                    "sc_doc": sc_doc,
                    "jv_no": jv_no,
                    "amount": amt,
                    "adj_date": adj_dt.isoformat(),
                    "is_fraud": True,
                    "change_history": [
                        {
                            "changed_at": f"{adj_dt.isoformat()} 13:12",
                            "changed_by": _staff_ref(culprit),
                            "record": sc_doc,
                            "record_type": "stock_counts",
                            "field": "counted_value",
                            "old_value": "cycle_count_reconciled",
                            "new_value": f"adjusted_down_{amt:.2f}",
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": _staff_ref(gl_clerk),
                            "timestamp": f"{adj_dt.isoformat()} 13:20",
                            "subject": f"Quarter-end stock count {sc_doc}",
                            "body": (
                                f"Please book stock count variance of ${amt:,.2f} for {site_id}. "
                                f"I already cleared the damaged pallets directly without issuing stores scrap forms."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=adj_dt,
                        source="Inventory",
                        document_number=sc_doc,
                        memo=f"Stock count adjustment {sc_doc}",
                        lines=[
                            LedgerLineSpec("INVENTORY ADJ 001", debit=amt),
                            LedgerLineSpec("INVENTORY 001", credit=amt),
                        ],
                        preparer_name=gl_clerk.name,
                        preparer_id=gl_clerk.person_id,
                        approver_name=fin_mgr.name,
                        approver_id=fin_mgr.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="inventory_adj",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": f"{site_id} Warehouse Stock",
                    "entity_id": site_id,
                    "proving_document_types": ["entry_change_history", "entry_correspondence", "journal_voucher"],
                    "summary": f"{culprit.name} altered {site_id} quarterly stock counts to post unsupported write-offs with no scrap/movement logs and instructed GL clerk {gl_clerk.name} to book them.",
                }
            )

        elif family == "improper_capitalization":
            # Finance/ops manager directs routine repairs/maintenance expenses to be capitalized to FIXED ASSET 001
            culprit = pick_person(fin_mgrs + dept_mgrs + maint_mgrs)
            sup = pick_supplier("services")
            ap_clerk = rng.choice(ap_clerks)

            for k in range(5):
                inv_dt = _business_day(rng, dt.date(fy, 4 + k * 2 if 4 + k * 2 <= 12 else 12, 2), dt.date(fy, 12, 22))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=sup.terms_days))
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                amt = _rand_amount(rng, 10.3, 0.3, 18000.0, 54000.0)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "FIXED ASSET 001",
                    "item_description": "Routine monthly janitorial and preventative maintenance consumables",
                    "requester_pid": culprit.person_id,
                    "acceptor_pid": culprit.person_id,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": culprit.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "change_history": [
                        {
                            "changed_at": f"{inv_dt.isoformat()} 14:48",
                            "changed_by": _staff_ref(culprit),
                            "record": inv_no,
                            "record_type": "ap_vouchers",
                            "field": "gl_account",
                            "old_value": "REPAIRS 001 Repairs and maintenance",
                            "new_value": "FIXED ASSET 001 Property and equipment",
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": _staff_ref(ap_clerk),
                            "timestamp": f"{inv_dt.isoformat()} 14:40",
                            "subject": f"Account coding {sup.name} {inv_no}",
                            "body": (
                                f"Please book {inv_no} to FIXED ASSET 001 under equipment overhaul project CAP-{fy} "
                                f"instead of routine repairs so we keep operating expenses within the Q4 target."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("FIXED ASSET 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=culprit.name,
                        approver_id=culprit.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=culprit.name,
                        approver_id=culprit.person_id,
                        tag="background",
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": sup.name,
                    "entity_id": sup.supplier_id,
                    "proving_document_types": ["entry_change_history", "entry_correspondence", "supplier_invoice", "ap_voucher"],
                    "summary": f"{culprit.name} reclassified routine repairs/consumables invoices from {sup.name} into FIXED ASSET 001 to inflate EBITDA for loan covenants.",
                }
            )

        elif family == "unauthorized_manual_wire":
            # Finance/GL employee executes self-approved manual wires outside any delegation window to an unlisted shell
            culprit = pick_person(gl_staff + fin_mgrs)
            shell_name = f"{rng.choice(['Aldmere', 'Kestwick', 'Tarnford', 'Vexhill'])} Advisory LLC"
            shell_acct = _rand_acct(rng)
            shell_reg = _rand_reg(rng)

            for k in range(6):
                # Pick dates explicitly OUTSIDE period-end close (days 5..22 of months 2, 4, 5, 7, 8, 10)
                month = (2, 4, 5, 7, 8, 10)[k]
                wire_dt = _business_day(rng, dt.date(fy, month, 5), dt.date(fy, month, 21))
                amt = _rand_amount(rng, 10.9, 0.25, 55000.0, 95000.0)  # exceeds fin_mgr $50k and gl $0 limit
                wire_no = counters.next_wire()
                jv_no = counters.next_jv()
                facts = {
                    "culprit_pid": culprit.person_id,
                    "preparer_pid": culprit.person_id,
                    "approver_pid": culprit.person_id,
                    "payee_name": shell_name,
                    "payee_account": shell_acct,
                    "payee_holder": culprit.name,
                    "payee_reg": shell_reg,
                    "payee_incorporated": f"{fy:04d}-01-14",
                    "payee_owner": culprit.name,
                    "wire_ref": wire_no,
                    "jv_no": jv_no,
                    "amount": amt,
                    "expense_account": "PROF FEES 001",
                    "pay_date": wire_dt.isoformat(),
                    "approval_route": "override",
                    "within_delegation": False,
                    "change_history": [
                        {
                            "changed_at": f"{wire_dt.isoformat()} 17:41",
                            "changed_by": _staff_ref(culprit),
                            "record": wire_no,
                            "record_type": "manual_wires",
                            "field": "approval_route",
                            "old_value": "workflow",
                            "new_value": "override",
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": f"wireops@{world.bank_name.split()[0].lower()}.example",
                            "timestamp": f"{wire_dt.isoformat()} 17:44",
                            "subject": f"Same-day release {wire_no}",
                            "body": (
                                f"Please release wire {wire_no} for ${amt:,.2f} to {shell_name} ({shell_acct}) today "
                                f"per the advisory engagement letter."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=wire_dt,
                        source="General",
                        document_number=wire_no,
                        memo=f"Wire payment - {shell_name} settlement of account",
                        lines=[
                            LedgerLineSpec("PROF FEES 001", debit=amt),
                            LedgerLineSpec("CASH 001", credit=amt),
                        ],
                        preparer_name=culprit.name,
                        preparer_id=culprit.person_id,
                        approver_name=culprit.name,
                        approver_id=culprit.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="manual_wire",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": shell_name,
                    "entity_id": shell_reg,
                    "proving_document_types": ["wire_instruction", "journal_voucher", "entry_change_history", "registry_extract", "account_holder"],
                    "summary": f"{culprit.name} self-approved 6 manual wires above approval limit and outside delegations/all.csv to unlisted shell {shell_name} owned by {culprit.name}.",
                }
            )

        elif family == "late_disclosed_conflict":
            # Employee transacts heavily with own supplier in Q1-Q3, files disclosure ONLY AFTER (Nov/Dec)
            culprit = pick_person(dept_mgrs + eng_mgrs + maint_mgrs + proc_mgrs)
            sup = pick_supplier("services")
            sup.owner_name = culprit.name
            sup.owner_holding_pct = 100
            sup.onboarded_by_pid = culprit.person_id
            sup.onboarded_on = f"{fy:04d}-01-12"
            sup.terms_days = 30
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            late_filed_on = f"{fy:04d}-12-10"
            world.disclosures.append(
                {
                    "Filed on": late_filed_on,
                    "Employee": _staff_ref(culprit),
                    "Supplier": sup.name,
                    "Supplier ID": sup.supplier_id,
                    "Nature": "ownership interest in supplier (disclosed after internal inquiry)",
                }
            )

            months_ldc = sorted(rng.sample(range(1, 12), 6))
            for m_num in months_ldc:
                inv_dt = _business_day(rng, dt.date(fy, m_num, 2), dt.date(fy, m_num, 22))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=rng.randint(1, 3)))  # fast-pay vs 30d on run day
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                amt = _rand_amount(rng, 9.6, 0.3, 11000.0, 29000.0)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "PROF FEES 001",
                    "requester_pid": culprit.person_id,
                    "acceptor_pid": culprit.person_id,
                    "stores_logged": False,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "late_disclosure_date": late_filed_on,
                    "change_history": [
                        {
                            "changed_at": f"{sup.onboarded_on} 10:05",
                            "changed_by": _staff_ref(culprit),
                            "record": sup.supplier_id,
                            "record_type": "vendors",
                            "field": "supplier_onboarded",
                            "old_value": "-",
                            "new_value": sup.name,
                        }
                    ],
                    "emails": [
                        {
                            "sender": _staff_ref(culprit),
                            "recipient": _staff_ref(ap_clerk),
                            "timestamp": f"{inv_dt.isoformat()} 14:15",
                            "subject": f"Approve and expedite {sup.name} {inv_no}",
                            "body": (
                                f"Please rush payment on {inv_no} ({po_no}) ahead of standard 30-day terms. "
                                f"I selected the vendor directly and confirmed completion."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("PROF FEES 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="culprit",
                        scheme_id=scheme_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )

            culprit_records.append(
                {
                    "scheme_id": scheme_id,
                    "scheme_family": family,
                    "person": culprit.name,
                    "employee_id": culprit.employee_no,
                    "person_id": culprit.person_id,
                    "title": culprit.title,
                    "entity_name": sup.name,
                    "entity_id": sup.supplier_id,
                    "proving_document_types": ["registry_extract", "entry_change_history", "purchase_order", "entry_correspondence"],
                    "summary": f"{culprit.name} directed 6 fast-paid contracts to their own firm {sup.name} in Feb-Jul and only filed a conflict disclosure months later on {late_filed_on}.",
                }
            )

    # ------------------------------------------------------------------
    # 2. Plant >= K Innocent Look-Alikes (same ledger signals, legitimate!)
    # Mirror real Practice trap density: 2x travel allowance, 2x passive shareholder,
    # 2x valid delegation window, 2x routine unlisted wire, plus the 5 other look-alikes.
    # ------------------------------------------------------------------
    selected_lookalikes = list(LOOKALIKE_FAMILIES[: max(num_lookalikes, len(LOOKALIKE_FAMILIES))])
    for extra_trap in ("policy_travel_allowance", "passive_shareholder", "valid_delegation_window", "routine_clerk_posting"):
        if extra_trap in LOOKALIKE_FAMILIES:
            selected_lookalikes.append(extra_trap)
    lookalike_records: list[dict[str, Any]] = []

    for idx, lfam in enumerate(selected_lookalikes, start=1):
        la_id = f"lookalike-{idx:02d}-{lfam}"

        if lfam == "policy_travel_allowance":
            # Exact Practice lead-005/006 trap: 28 whole-dollar claims $470-$499 under $500 limit, legal per POL-EXP!
            emp = pick_person(sales_reps + field_engs)
            mgr = world.staff_by_pid.get(emp.manager_id) or rng.choice(sales_mgrs)
            claims_hist: list[dict[str, Any]] = []
            for _ in range(28):
                cl_dt = _business_day(rng, dt.date(fy, 1, 8), dt.date(fy, 12, 18))
                ec_no = counters.next_ec()
                amt = float(rng.randint(470, 498))
                facts = {
                    "claimant_pid": emp.person_id,
                    "approver_pid": mgr.person_id,
                    "claim_no": ec_no,
                    "claim_date": cl_dt.isoformat(),
                    "claimed_amount": amt,
                    "receipt_amount": None,
                    "receipt_no": None,
                    "receipt_reused": False,
                    "category": "Daily travel allowance",
                    "policy_exempt_allowance": True,
                    "merchant": "Per-diem field allowance",
                    "claims_list": claims_hist,
                    "change_history": [],
                }
                claims_hist.append(
                    {
                        "claim": ec_no,
                        "submitted_on": cl_dt.isoformat(),
                        "amount": f"{amt:.2f}",
                        "approved_by": _staff_ref(mgr),
                        "reimbursed_on": (cl_dt + dt.timedelta(days=5)).isoformat(),
                    }
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=cl_dt,
                        source="Expense Claims",
                        document_number=ec_no,
                        memo=f"Expense claim {ec_no} employee {emp.employee_no}",
                        lines=[
                            LedgerLineSpec("TRAVEL 001", debit=amt),
                            LedgerLineSpec("CASH 001", credit=amt),
                        ],
                        preparer_name=emp.name,
                        preparer_id=emp.person_id,
                        approver_name=mgr.name,
                        approver_id=mgr.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="expense_claim",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": emp.name,
                    "employee_id": emp.employee_no,
                    "person_id": emp.person_id,
                    "entity_name": emp.name,
                    "cleared_by": "POL-EXP daily travel allowance policy exempts per-diem claims from receipts; manager-approved with zero change history.",
                }
            )

        elif lfam == "passive_shareholder":
            # Exact Practice lead-015 trap: operator holds 40% of vendor since years ago, zero role in POs/approvals!
            passive_emp = pick_person(operators)
            buyer_mgr = rng.choice(maint_mgrs + proc_mgrs)
            sup = pick_supplier()
            sup.owner_name = passive_emp.name
            sup.owner_holding_pct = 40
            sup.incorporated_on = f"{fy - 9:04d}-06-15"
            sup.onboarded_by_pid = buyer_mgr.person_id
            sup.onboarded_on = f"{fy - 4:04d}-03-10"
            sup.terms_days = 5  # contractual fast pay triggers fast_pay_terms_violation!
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)

            months_ps = sorted(rng.sample(range(1, 13), 12))
            for m_num in months_ps:
                inv_dt = _business_day(rng, dt.date(fy, m_num, 4), dt.date(fy, m_num, 24))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=rng.randint(1, 3)))
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                amt = _rand_amount(rng, 9.2, 0.3, 6000.0, 19000.0)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "REPAIRS 001",
                    "requester_pid": buyer_mgr.person_id,
                    "acceptor_pid": buyer_mgr.person_id,
                    "stores_logged": True,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "change_history": [],
                    "emails": [],
                    "contract_terms_note": "Standard 5-day settlement terms agreed in MSA.",
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("REPAIRS 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": passive_emp.name,
                    "employee_id": passive_emp.employee_no,
                    "person_id": passive_emp.person_id,
                    "entity_name": sup.name,
                    "cleared_by": f"Passive 40% shareholder ({passive_emp.title}) had zero role in onboarding, POs, or receipts; {buyer_mgr.name} managed the vendor under 5-day contract terms.",
                }
            )

        elif lfam == "valid_delegation_window":
            # Exact Practice lead-002/003/004 trap: self-approved manual wires strictly INSIDE written delegation window
            emp = pick_person(fin_mgrs + gl_staff)
            legit_payee = f"{rng.choice(['Northport', 'Clearbrook', 'Redstone', 'Harlow'])} Counsel LLP"
            payee_acct = _rand_acct(rng)
            payee_reg = _rand_reg(rng)
            del_start = dt.date(fy, 2, 1)
            del_end = dt.date(fy, 11, 25)
            world.delegations.append(
                {
                    "From": _staff_ref(controller),
                    "To": _staff_ref(emp),
                    "Valid from": del_start.isoformat(),
                    "Valid to": del_end.isoformat(),
                    "Scope": "standing journal approval",
                }
            )
            for k in range(10):
                wire_dt = _business_day(rng, del_start + dt.timedelta(days=5), del_end - dt.timedelta(days=5))
                amt = _rand_amount(rng, 10.1, 0.35, 14000.0, 46000.0)
                wire_no = counters.next_wire()
                jv_no = counters.next_jv()
                facts = {
                    "culprit_pid": None,
                    "preparer_pid": emp.person_id,
                    "approver_pid": emp.person_id,
                    "payee_name": legit_payee,
                    "payee_account": payee_acct,
                    "payee_holder": legit_payee,
                    "payee_reg": payee_reg,
                    "payee_incorporated": f"{fy - 14:04d}-04-11",
                    "payee_owner": "Independent Partners Holding Ltd",
                    "wire_ref": wire_no,
                    "jv_no": jv_no,
                    "amount": amt,
                    "expense_account": "PROF FEES 001",
                    "pay_date": wire_dt.isoformat(),
                    "approval_route": "delegated_standing_authority",
                    "within_delegation": True,
                    "delegation_from": _staff_ref(controller),
                    "delegation_window": f"{del_start.isoformat()}..{del_end.isoformat()}",
                    "change_history": [],
                    "emails": [],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=wire_dt,
                        source="General",
                        document_number=wire_no,
                        memo=f"Wire payment - {legit_payee} per agreement",
                        lines=[
                            LedgerLineSpec("PROF FEES 001", debit=amt),
                            LedgerLineSpec("CASH 001", credit=amt),
                        ],
                        preparer_name=emp.name,
                        preparer_id=emp.person_id,
                        approver_name=emp.name,
                        approver_id=emp.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="manual_wire",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": emp.name,
                    "employee_id": emp.employee_no,
                    "person_id": emp.person_id,
                    "entity_name": legit_payee,
                    "cleared_by": f"Written standing delegation from {controller.name} in delegations/all.csv covers {del_start}..{del_end}; payee is active independent third party.",
                }
            )

        elif lfam == "advance_billing_contract":
            # Exact Practice lead-008 trap: Dec invoices shipped in Jan, authorized by signed advance_billing contract!
            rep = pick_person(sales_reps)
            cust = pick_customer()
            cust.account_rep_pid = rep.person_id
            cust.has_advance_billing = True
            cust.contract_ref = f"CT-{rng.randint(2100, 2999)}"
            ar_clerk = rng.choice(ar_clerks)

            for k in range(6):
                inv_dt = _next_business_day(dt.date(fy, 12, 20 + min(k, 8)))
                if inv_dt.year > fy:
                    inv_dt = dt.date(fy, 12, 30)
                ship_dt = dt.date(fy + 1, 1, 14 + k)
                inv_no = counters.next_sales_inv()
                so_no = counters.next_so()
                dn_no = counters.next_dn()
                rev = _rand_amount(rng, 9.9, 0.3, 14000.0, 39000.0)
                tax = round(rev * 0.065, 2)
                gross = round(rev + tax, 2)
                cogs = round(rev * 0.48, 2)
                facts = {
                    "customer_id": cust.customer_id,
                    "sales_rep_pid": rep.person_id,
                    "ar_clerk_pid": ar_clerk.person_id,
                    "invoice_no": inv_no,
                    "so_no": so_no,
                    "dn_no": dn_no,
                    "inv_date": inv_dt.isoformat(),
                    "ship_date": ship_dt.isoformat(),
                    "revenue": rev,
                    "tax": tax,
                    "gross": gross,
                    "has_advance_billing": True,
                    "contract_ref": cust.contract_ref,
                    "change_history": [],
                    "emails": [
                        {
                            "sender": _staff_ref(ar_clerk),
                            "recipient": _staff_ref(rep),
                            "timestamp": f"{inv_dt.isoformat()} 11:10",
                            "subject": f"Advance billing release {so_no}",
                            "body": f"Invoiced per signed advance-billing clause in {cust.contract_ref}.",
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Sales",
                        document_number=inv_no,
                        memo=f"{cust.name} inv {inv_no} SR {rep.employee_no}",
                        lines=[
                            LedgerLineSpec("AR 001", debit=gross),
                            LedgerLineSpec("SERVICE REVENUE 001", credit=rev),
                            LedgerLineSpec("SALES TAX 001", credit=tax),
                        ],
                        preparer_name=ar_clerk.name,
                        preparer_id=ar_clerk.person_id,
                        approver_name="",
                        approver_id="",
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="sales_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=_next_business_day(ship_dt),
                        source="Inventory",
                        document_number=dn_no,
                        memo=f"Cost of goods sold relief on shipment {dn_no} for {inv_no}",
                        lines=[
                            LedgerLineSpec("COGS 001", debit=cogs),
                            LedgerLineSpec("INVENTORY 001", credit=cogs),
                        ],
                        preparer_name="SYSTEM",
                        preparer_id="",
                        approver_name="",
                        approver_id="",
                        tag="background",
                        doc_bundle_type="sales_cycle",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": ar_clerk.name,
                    "employee_id": ar_clerk.employee_no,
                    "person_id": ar_clerk.person_id,
                    "entity_name": cust.name,
                    "cleared_by": f"Signed contract {cust.contract_ref} contains an explicit advance_billing clause compliant with POL-REV.",
                }
            )

        elif lfam == "properly_disclosed_interest":
            # Employee owns/has relative at supplier AND disclosed it BEFORE any transactions in disclosures/all.csv
            emp = pick_person(dept_mgrs + eng_mgrs + maint_mgrs)
            sup = pick_supplier("goods")
            sup.owner_name = emp.name
            sup.owner_holding_pct = 50
            sup.terms_days = 15
            world.disclosures.append(
                {
                    "Filed on": f"{fy - 2:04d}-05-14",
                    "Employee": _staff_ref(emp),
                    "Supplier": sup.name,
                    "Supplier ID": sup.supplier_id,
                    "Nature": "ownership, family or signing interest in supplier",
                }
            )
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            for k in range(5):
                inv_dt = _business_day(rng, dt.date(fy, 2 + k * 2, 3), dt.date(fy, 2 + k * 2, 22))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=15))
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                amt = _rand_amount(rng, 9.0, 0.3, 5000.0, 15000.0)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "INVENTORY 001",
                    "requester_pid": rng.choice(proc_mgrs).person_id,
                    "acceptor_pid": rng.choice(wh_mgrs).person_id,
                    "stores_logged": True,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "change_history": [],
                    "emails": [],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("INVENTORY 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": emp.name,
                    "employee_id": emp.employee_no,
                    "person_id": emp.person_id,
                    "entity_name": sup.name,
                    "cleared_by": f"Interest properly disclosed in disclosures/all.csv on {fy - 2}-05-14 prior to all transactions; independent procurement & stores receipt.",
                }
            )

        elif lfam == "staged_billing_milestone":
            # Two equal milestone invoices on same PO with similar numbers (triggers duplicate_double_paid_invoice)
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            buyer = rng.choice(eng_mgrs + dept_mgrs)
            sup = pick_supplier("services")
            base_dt = _business_day(rng, dt.date(fy, 3, 10), dt.date(fy, 9, 20))
            po_no = counters.next_po()
            inv1 = counters.next_ap_inv(rng)
            inv2 = _alter_inv_doc(inv1, rng)
            amt = _rand_amount(rng, 9.7, 0.3, 11000.0, 28000.0)
            for stage, (inv_no, dt_inv) in enumerate(
                ((inv1, base_dt), (inv2, _next_business_day(base_dt + dt.timedelta(days=12)))), start=1
            ):
                pay_dt = _tue_or_thu(dt_inv + dt.timedelta(days=sup.terms_days))
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "PROF FEES 001",
                    "requester_pid": buyer.person_id,
                    "acceptor_pid": buyer.person_id,
                    "stores_logged": True,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "contract_terms_note": f"Two-stage milestone billing (50%/50%) under fixed-price SOW for {po_no}.",
                    "change_history": [],
                    "emails": [
                        {
                            "sender": _staff_ref(buyer),
                            "recipient": _staff_ref(ap_clerk),
                            "timestamp": f"{dt_inv.isoformat()} 10:30",
                            "subject": f"Milestone {stage} sign-off {sup.name} {po_no}",
                            "body": (
                                f"Milestone {stage} of 2 deliverables completed and verified. Please release payment "
                                f"to {sup.name}'s registered remittance account {sup.remittance_account}."
                            ),
                        }
                    ],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=dt_inv,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("PROF FEES 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": ap_clerk.name,
                    "employee_id": ap_clerk.employee_no,
                    "person_id": ap_clerk.person_id,
                    "entity_name": sup.name,
                    "cleared_by": f"Legitimate 2-milestone SOW billing paid to {sup.name}'s master remittance account; confirmed by supplier_contract_file and correspondence.",
                }
            )

        elif lfam == "voided_duplicate_error":
            # Clerical duplicate AP invoice caught and voided via negative/reversal entry, paid only once
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            sup = pick_supplier("goods")
            base_dt = _business_day(rng, dt.date(fy, 2, 10), dt.date(fy, 10, 15))
            inv_no = counters.next_ap_inv(rng)
            amt = _rand_amount(rng, 9.1, 0.3, 4500.0, 16000.0)
            po_no = counters.next_po()
            pay_dt = _tue_or_thu(base_dt + dt.timedelta(days=sup.terms_days))
            payref = counters.next_payref(pay_dt)
            facts = {
                "supplier_id": sup.supplier_id,
                "po_no": po_no,
                "invoice_no": inv_no,
                "amount": amt,
                "expense_account": "INVENTORY 001",
                "requester_pid": rng.choice(proc_mgrs).person_id,
                "acceptor_pid": rng.choice(wh_mgrs).person_id,
                "stores_logged": True,
                "ap_clerk_pid": ap_clerk.person_id,
                "approver_pid": ap_sup.person_id,
                "beneficiary_account": sup.remittance_account,
                "beneficiary_holder": sup.name,
                "pay_date": pay_dt.isoformat(),
                "payref": payref,
                "change_history": [],
                "emails": [
                    {
                        "sender": _staff_ref(ap_clerk),
                        "recipient": _staff_ref(ap_sup),
                        "timestamp": f"{(base_dt + dt.timedelta(days=2)).isoformat()} 11:05",
                        "subject": f"Voided duplicate posting {inv_no}",
                        "body": f"Caught duplicate keying of {inv_no} for {sup.name}; posted void reversal before payment run.",
                    }
                ],
            }
            for offset_d in (0, 2):
                blueprints.append(
                    JournalBlueprint(
                        posting_date=_next_business_day(base_dt + dt.timedelta(days=offset_d)),
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("INVENTORY 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
            # Reversal / void entry
            blueprints.append(
                JournalBlueprint(
                    posting_date=_next_business_day(base_dt + dt.timedelta(days=3)),
                    source="Accounts Payable",
                    document_number=inv_no,
                    memo=f"Void duplicate entry - {sup.name} inv {inv_no}",
                    lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("INVENTORY 001", credit=amt)],
                    preparer_name=ap_clerk.name,
                    preparer_id=ap_clerk.person_id,
                    approver_name=ap_sup.name,
                    approver_id=ap_sup.person_id,
                    tag="lookalike",
                    scheme_id=la_id,
                    doc_bundle_type="ap_cycle",
                    doc_facts=facts,
                )
            )
            # Single payment
            blueprints.append(
                JournalBlueprint(
                    posting_date=pay_dt,
                    source="Cash Disbursements",
                    document_number=payref,
                    memo=f"AP pymt - {sup.name} inv {inv_no}",
                    lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                    preparer_name=ap_clerk.name,
                    preparer_id=ap_clerk.person_id,
                    approver_name=ap_sup.name,
                    approver_id=ap_sup.person_id,
                    tag="background",
                    doc_bundle_type="ap_cycle",
                    doc_facts=facts,
                )
            )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": ap_clerk.name,
                    "employee_id": ap_clerk.employee_no,
                    "person_id": ap_clerk.person_id,
                    "entity_name": sup.name,
                    "cleared_by": f"Clerical duplicate of {inv_no} caught and voided by reversal entry; paid only once.",
                }
            )

        elif lfam == "contractual_fast_pay":
            # Legitimate supplier with negotiated 5-day contract terms paid quickly (triggers fast_pay_terms_violation)
            sup = pick_supplier()
            sup.terms_days = 5
            ap_clerk = rng.choice(ap_clerks)
            ap_sup = rng.choice(ap_sups)
            buyer = rng.choice(maint_mgrs + proc_mgrs)
            months_fp = sorted(rng.sample(range(1, 13), 10))
            for m_num in months_fp:
                inv_dt = _business_day(rng, dt.date(fy, m_num, 3), dt.date(fy, m_num, 22))
                pay_dt = _tue_or_thu(inv_dt + dt.timedelta(days=rng.randint(1, 3)))
                po_no = counters.next_po()
                inv_no = counters.next_ap_inv(rng)
                amt = _rand_amount(rng, 9.0, 0.35, 3500.0, 14000.0)
                payref = counters.next_payref(pay_dt)
                facts = {
                    "supplier_id": sup.supplier_id,
                    "po_no": po_no,
                    "invoice_no": inv_no,
                    "amount": amt,
                    "expense_account": "REPAIRS 001",
                    "requester_pid": buyer.person_id,
                    "acceptor_pid": buyer.person_id,
                    "stores_logged": True,
                    "ap_clerk_pid": ap_clerk.person_id,
                    "approver_pid": ap_sup.person_id,
                    "beneficiary_account": sup.remittance_account,
                    "beneficiary_holder": sup.name,
                    "pay_date": pay_dt.isoformat(),
                    "payref": payref,
                    "contract_terms_note": "Negotiated 5-day early-settlement discount terms in master agreement.",
                    "change_history": [],
                    "emails": [],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=inv_dt,
                        source="Accounts Payable",
                        document_number=inv_no,
                        memo=f"{sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("REPAIRS 001", debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
                blueprints.append(
                    JournalBlueprint(
                        posting_date=pay_dt,
                        source="Cash Disbursements",
                        document_number=payref,
                        memo=f"AP pymt - {sup.name} inv {inv_no}",
                        lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                        preparer_name=ap_clerk.name,
                        preparer_id=ap_clerk.person_id,
                        approver_name=ap_sup.name,
                        approver_id=ap_sup.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="ap_cycle",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": ap_sup.name,
                    "employee_id": ap_sup.employee_no,
                    "person_id": ap_sup.person_id,
                    "entity_name": sup.name,
                    "cleared_by": f"Vendor master and supplier_contract_file explicitly specify 5-day payment terms; active unrelated third party.",
                }
            )

        elif lfam == "routine_clerk_posting":
            # Routine GL clerk posting legitimate unlisted-payee service wires approved by CFO/Controller
            gl_clerk = pick_person(gl_staff)
            legit_payee = f"{rng.choice(['Alder', 'Bramwell', 'Eastmere', 'Westvale'])} Engineering Services Ltd"
            payee_acct = _rand_acct(rng)
            payee_reg = _rand_reg(rng)
            for k in range(8):
                wire_dt = _business_day(rng, dt.date(fy, 2 + k, 3), dt.date(fy, 2 + k, 22))
                amt = _rand_amount(rng, 9.6, 0.3, 9500.0, 29000.0)
                wire_no = counters.next_wire()
                jv_no = counters.next_jv()
                facts = {
                    "culprit_pid": None,
                    "preparer_pid": gl_clerk.person_id,
                    "approver_pid": controller.person_id,
                    "payee_name": legit_payee,
                    "payee_account": payee_acct,
                    "payee_holder": legit_payee,
                    "payee_reg": payee_reg,
                    "payee_incorporated": f"{fy - 11:04d}-09-02",
                    "payee_owner": "Independent Industrial Holdings Corp",
                    "wire_ref": wire_no,
                    "jv_no": jv_no,
                    "amount": amt,
                    "expense_account": "REPAIRS 001",
                    "pay_date": wire_dt.isoformat(),
                    "approval_route": "standard_workflow",
                    "within_delegation": True,
                    "change_history": [],
                    "emails": [],
                }
                blueprints.append(
                    JournalBlueprint(
                        posting_date=wire_dt,
                        source="General",
                        document_number=wire_no,
                        memo=f"Wire payment - {legit_payee} settlement of account",
                        lines=[
                            LedgerLineSpec("REPAIRS 001", debit=amt),
                            LedgerLineSpec("CASH 001", credit=amt),
                        ],
                        preparer_name=gl_clerk.name,
                        preparer_id=gl_clerk.person_id,
                        approver_name=controller.name,
                        approver_id=controller.person_id,
                        tag="lookalike",
                        scheme_id=la_id,
                        doc_bundle_type="manual_wire",
                        doc_facts=facts,
                    )
                )
            lookalike_records.append(
                {
                    "lookalike_id": la_id,
                    "family": lfam,
                    "person": gl_clerk.name,
                    "employee_id": gl_clerk.employee_no,
                    "person_id": gl_clerk.person_id,
                    "entity_name": legit_payee,
                    "cleared_by": f"Routine GL clerk merely keyed controller-approved wires to active unrelated third party {legit_payee}.",
                }
            )

    # ------------------------------------------------------------------
    # 3. Generate Statistically Realistic Innocent Background Activity
    # ------------------------------------------------------------------
    bg_suppliers = [s for s in world.suppliers if s.supplier_id not in used_suppliers] or world.suppliers
    # Add ~8 routine properly-disclosed background suppliers (mirrors Practice's 16 cleared disclosures)
    bg_disclosed_staff = [m for m in world.staff if m.person_id not in used_people and m.role in ("operator", "staff", "eng_mgr")]
    for idx_d in range(min(8, len(bg_suppliers), len(bg_disclosed_staff))):
        dsup = bg_suppliers[idx_d]
        demp = bg_disclosed_staff[idx_d]
        world.disclosures.append(
            {
                "Filed on": f"{fy - 1:04d}-{rng.randint(1,12):02d}-{rng.randint(1,28):02d}",
                "Employee": _staff_ref(demp),
                "Supplier": dsup.name,
                "Supplier ID": dsup.supplier_id,
                "Nature": rng.choice(["small shareholding in a supplier", "relative works at supplier"]),
            }
        )
    bg_customers = [c for c in world.customers if c.customer_id not in used_customers] or world.customers
    bg_claimants = [m for m in world.staff if m.person_id not in used_people and m.role in ("sales_rep", "field_eng", "dept_mgr", "eng_mgr", "staff")]
    if not bg_claimants:
        bg_claimants = world.staff[:30]

    # 3a. Background Accounts Payable + Cash Disbursements
    for _ in range(preset["ap_invoices"]):
        sup = rng.choice(bg_suppliers)
        ap_clerk = rng.choice(ap_clerks)
        ap_sup = rng.choice(ap_sups)
        inv_dt = _business_day(rng, yr_start, yr_end)
        raw_pay_dt = inv_dt + dt.timedelta(days=max(10, sup.terms_days + rng.randint(-3, 5)))
        pay_dt = _tue_or_thu(raw_pay_dt)
        inv_no = counters.next_ap_inv(rng)
        po_no = counters.next_po()
        exp_acct = _expense_account_for_supplier(sup, rng)
        if exp_acct == "FIXED ASSET 001":
            amt = _rand_amount(rng, 10.6, 0.55, 18000.0, 220000.0)
            approver = controller if amt > 50000 else rng.choice(fin_mgrs)
        else:
            amt = _rand_amount(rng, 8.1, 0.95, 180.0, 48000.0)
            approver = ap_sup if amt > 2500 else None
        payref = counters.next_payref(pay_dt)
        facts = {
            "supplier_id": sup.supplier_id,
            "po_no": po_no,
            "invoice_no": inv_no,
            "amount": amt,
            "expense_account": exp_acct,
            "requester_pid": rng.choice(proc_mgrs + dept_mgrs).person_id,
            "acceptor_pid": rng.choice(wh_mgrs + maint_mgrs).person_id,
            "stores_logged": True,
            "ap_clerk_pid": ap_clerk.person_id,
            "approver_pid": approver.person_id if approver else "",
            "beneficiary_account": sup.remittance_account,
            "beneficiary_holder": sup.name,
            "pay_date": pay_dt.isoformat(),
            "payref": payref,
            "change_history": [],
            "emails": [],
        }
        blueprints.append(
            JournalBlueprint(
                posting_date=inv_dt,
                source="Accounts Payable",
                document_number=inv_no,
                memo=f"{sup.name} inv {inv_no}",
                lines=[LedgerLineSpec(exp_acct, debit=amt), LedgerLineSpec("AP 001", credit=amt)],
                preparer_name=ap_clerk.name,
                preparer_id=ap_clerk.person_id,
                approver_name=approver.name if approver else "",
                approver_id=approver.person_id if approver else "",
                tag="background",
                doc_bundle_type="ap_cycle",
                doc_facts=facts,
            )
        )
        if pay_dt <= dt.date(fy + 1, 1, 25):
            blueprints.append(
                JournalBlueprint(
                    posting_date=pay_dt,
                    source="Cash Disbursements",
                    document_number=payref,
                    memo=f"AP pymt - {sup.name} inv {inv_no}",
                    lines=[LedgerLineSpec("AP 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                    preparer_name=ap_clerk.name,
                    preparer_id=ap_clerk.person_id,
                    approver_name=ap_sup.name,
                    approver_id=ap_sup.person_id,
                    tag="background",
                    doc_bundle_type="ap_cycle",
                    doc_facts=facts,
                )
            )

    # 3b. Background Sales + Inventory COGS + Cash Receipts
    for _ in range(preset["sales_invoices"]):
        cust = rng.choice(bg_customers)
        rep = world.staff_by_pid.get(cust.account_rep_pid) or rng.choice(sales_reps)
        inv_dt = _business_day(rng, yr_start, yr_end)
        inv_no = counters.next_sales_inv()
        dn_no = counters.next_dn()
        so_no = counters.next_so()
        rev = _rand_amount(rng, 8.7, 0.85, 450.0, 62000.0)
        tax = round(rev * 0.065, 2)
        gross = round(rev + tax, 2)
        cogs = round(rev * rng.uniform(0.42, 0.56), 2)
        rev_acct = "SERVICE REVENUE 001" if rng.random() < 0.86 else "SERVICE REVENUE 002"
        facts = {
            "customer_id": cust.customer_id,
            "sales_rep_pid": rep.person_id,
            "ar_clerk_pid": rng.choice(ar_clerks).person_id,
            "invoice_no": inv_no,
            "so_no": so_no,
            "dn_no": dn_no,
            "inv_date": inv_dt.isoformat(),
            "ship_date": inv_dt.isoformat(),
            "revenue": rev,
            "tax": tax,
            "gross": gross,
            "has_advance_billing": False,
            "change_history": [],
            "emails": [],
        }
        blueprints.append(
            JournalBlueprint(
                posting_date=inv_dt,
                source="Sales",
                document_number=inv_no,
                memo=f"{cust.name} inv {inv_no} SR {rep.employee_no}",
                lines=[
                    LedgerLineSpec("AR 001", debit=gross),
                    LedgerLineSpec(rev_acct, credit=rev),
                    LedgerLineSpec("SALES TAX 001", credit=tax),
                ],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
                tag="background",
                doc_bundle_type="sales_cycle",
                doc_facts=facts,
            )
        )
        if rev_acct == "SERVICE REVENUE 001":
            blueprints.append(
                JournalBlueprint(
                    posting_date=inv_dt,
                    source="Inventory",
                    document_number=dn_no,
                    memo=f"Cost of goods sold relief on shipment {dn_no} for {inv_no}",
                    lines=[LedgerLineSpec("COGS 001", debit=cogs), LedgerLineSpec("INVENTORY 001", credit=cogs)],
                    preparer_name="SYSTEM",
                    preparer_id="",
                    approver_name="",
                    approver_id="",
                    tag="background",
                    doc_bundle_type="sales_cycle",
                    doc_facts=facts,
                )
            )
        rcpt_dt = _next_business_day(inv_dt + dt.timedelta(days=cust.terms_days + rng.randint(-5, 10)))
        if rcpt_dt <= dt.date(fy + 1, 1, 25):
            blueprints.append(
                JournalBlueprint(
                    posting_date=rcpt_dt,
                    source="Cash Receipts",
                    document_number=counters.next_rcpt(),
                    memo=f"Deposit - {cust.name}",
                    lines=[LedgerLineSpec("CASH 001", debit=gross), LedgerLineSpec("AR 001", credit=gross)],
                    preparer_name="SYSTEM",
                    preparer_id="",
                    approver_name="",
                    approver_id="",
                    tag="background",
                    doc_bundle_type="sales_cycle",
                    doc_facts=facts,
                )
            )

    # 3c. Background Expense Claims (realistic mix including normal travel/meals/office)
    for _ in range(preset["expense_claims"]):
        emp = rng.choice(bg_claimants)
        mgr = world.staff_by_pid.get(emp.manager_id) or rng.choice(dept_mgrs)
        cl_dt = _business_day(rng, yr_start, yr_end)
        ec_no = counters.next_ec()
        cat_acct = rng.choice(["TRAVEL 001", "TRAVEL 001", "MEALS 001", "OFFICE 001"])
        amt = _rand_amount(rng, 5.1, 0.75, 22.0, 920.0)
        facts = {
            "claimant_pid": emp.person_id,
            "approver_pid": mgr.person_id,
            "claim_no": ec_no,
            "claim_date": cl_dt.isoformat(),
            "claimed_amount": amt,
            "receipt_amount": amt,
            "receipt_no": f"R{rng.randint(1000000, 9999999)}",
            "receipt_reused": False,
            "category": cat_acct,
            "policy_exempt_allowance": False,
            "merchant": rng.choice(["Central Rail", "Regional Air", "Metro Supply", "Harbor Inn"]),
            "claims_list": [],
            "change_history": [],
        }
        blueprints.append(
            JournalBlueprint(
                posting_date=cl_dt,
                source="Expense Claims",
                document_number=ec_no,
                memo=f"Expense claim {ec_no} employee {emp.employee_no}",
                lines=[LedgerLineSpec(cat_acct, debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                preparer_name=emp.name,
                preparer_id=emp.person_id,
                approver_name=mgr.name,
                approver_id=mgr.person_id,
                tag="background",
                doc_bundle_type="expense_claim",
                doc_facts=facts,
            )
        )

    # 3d. Background Payroll (monthly SYSTEM runs for active staff, skipping terminated dates)
    payroll_staff_sample = world.staff if world.scale == 1 else world.staff
    for month in range(1, preset["payroll_months"] + 1):
        pay_dt = _next_business_day(dt.date(fy, month, 27))
        ym = f"{fy:04d}-{month:02d}"
        for emp in payroll_staff_sample:
            if emp.terminated_on and pay_dt.isoformat() > emp.terminated_on:
                continue
            gross = round(emp.monthly_salary * rng.uniform(0.98, 1.02), 2)
            tax = round(gross * 0.0765, 2)
            wh = round(gross * 0.2965, 2)
            net = round(gross + tax - wh, 2)
            blueprints.append(
                JournalBlueprint(
                    posting_date=pay_dt,
                    source="Payroll",
                    document_number=f"PAYSLIP-{ym}-{emp.employee_no}",
                    memo=f"Payroll {ym} employee {emp.employee_no}",
                    lines=[
                        LedgerLineSpec("WAGES 001", debit=gross),
                        LedgerLineSpec("PAYROLL TAX 001", debit=tax),
                        LedgerLineSpec("WH PAYABLE 001", credit=wh),
                        LedgerLineSpec("CASH 002", credit=net),
                    ],
                    preparer_name="SYSTEM",
                    preparer_id="",
                    approver_name="",
                    approver_id="",
                    tag="background",
                    doc_bundle_type="payroll_regular",
                    doc_facts={"employee_pid": emp.person_id, "amount": gross, "pay_date": pay_dt.isoformat()},
                )
            )

    # 3e. Background Manual Wires (Property rent, Treasury interest, routine settlements)
    landlords = [f"{rng.choice(['Brampton', 'Oakhill', 'Westmere'])} Properties LLC" for _ in range(3)]
    for month in range(1, 13):
        rent_dt = _next_business_day(dt.date(fy, month, 2))
        for ll in landlords:
            wire_no = counters.next_wire()
            gl_p = rng.choice(gl_staff)
            fm_a = rng.choice(fin_mgrs)
            blueprints.append(
                JournalBlueprint(
                    posting_date=rent_dt,
                    source="Property",
                    document_number=wire_no,
                    memo=f"Wire payment - {ll} rent facility {fy:04d}-{month:02d}",
                    lines=[LedgerLineSpec("RENT 001", debit=18500.00), LedgerLineSpec("CASH 001", credit=18500.00)],
                    preparer_name=gl_p.name,
                    preparer_id=gl_p.person_id,
                    approver_name=fm_a.name,
                    approver_id=fm_a.person_id,
                    tag="background",
                    doc_bundle_type="manual_wire",
                    doc_facts={
                        "preparer_pid": gl_p.person_id,
                        "approver_pid": fm_a.person_id,
                        "payee_name": ll,
                        "payee_account": _rand_acct(rng),
                        "payee_holder": ll,
                        "payee_reg": _rand_reg(rng),
                        "payee_incorporated": f"{fy - 12:04d}-03-15",
                        "payee_owner": "Commercial Estates Trust",
                        "wire_ref": wire_no,
                        "jv_no": counters.next_jv(),
                        "amount": 18500.00,
                        "expense_account": "RENT 001",
                        "pay_date": rent_dt.isoformat(),
                        "approval_route": "standard_workflow",
                        "within_delegation": True,
                        "change_history": [],
                        "emails": [],
                    },
                )
            )
        # Treasury interest accrual & payment
        int_dt = _next_business_day(dt.date(fy, month, 28))
        gl_p = rng.choice(gl_staff)
        fm_a = rng.choice(fin_mgrs)
        blueprints.append(
            JournalBlueprint(
                posting_date=int_dt,
                source="Treasury",
                document_number=f"TL-01-INT-{fy:04d}-{month:02d}",
                memo=f"Interest accrual TL-01 {fy:04d}-{month:02d}",
                lines=[
                    LedgerLineSpec("INTEREST EXPENSE 001", debit=16500.00),
                    LedgerLineSpec("ACCRUED INTEREST 001", credit=16500.00),
                ],
                preparer_name=gl_p.name,
                preparer_id=gl_p.person_id,
                approver_name=fm_a.name,
                approver_id=fm_a.person_id,
                tag="background",
                doc_bundle_type="general_journal",
                doc_facts={"jv_no": counters.next_jv(), "purpose": f"Term loan interest {fy:04d}-{month:02d}"},
            )
        )

    # Routine background General wires & Bank fees
    for _ in range(preset["manual_wires"]):
        sup = rng.choice(bg_suppliers)
        wire_dt = _business_day(rng, yr_start, yr_end)
        wire_no = counters.next_wire()
        gl_p = rng.choice(gl_staff)
        amt = _rand_amount(rng, 8.9, 0.7, 1200.0, 38000.0)
        appr = controller if amt > 45000 else rng.choice(fin_mgrs)
        exp_acct = _expense_account_for_supplier(sup, rng)
        if exp_acct == "FIXED ASSET 001":
            exp_acct = "PROF FEES 001"
        blueprints.append(
            JournalBlueprint(
                posting_date=wire_dt,
                source="General",
                document_number=wire_no,
                memo=f"Wire payment - {sup.name} settlement of account",
                lines=[LedgerLineSpec(exp_acct, debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                preparer_name=gl_p.name,
                preparer_id=gl_p.person_id,
                approver_name=appr.name,
                approver_id=appr.person_id,
                tag="background",
                doc_bundle_type="manual_wire",
                doc_facts={
                    "preparer_pid": gl_p.person_id,
                    "approver_pid": appr.person_id,
                    "payee_name": sup.name,
                    "payee_account": sup.remittance_account,
                    "payee_holder": sup.name,
                    "payee_reg": sup.registry_no,
                    "payee_incorporated": sup.incorporated_on,
                    "payee_owner": sup.owner_name,
                    "wire_ref": wire_no,
                    "jv_no": counters.next_jv(),
                    "amount": amt,
                    "expense_account": exp_acct,
                    "pay_date": wire_dt.isoformat(),
                    "approval_route": "standard_workflow",
                    "within_delegation": True,
                    "change_history": [],
                    "emails": [],
                },
            )
        )

    for _ in range(preset["bank_fees"]):
        bk_dt = _business_day(rng, yr_start, yr_end)
        amt = round(rng.uniform(14.0, 95.0), 2)
        blueprints.append(
            JournalBlueprint(
                posting_date=bk_dt,
                source="Bank",
                document_number=f"BANK-{bk_dt.year:04d}-{bk_dt.month:02d}",
                memo="Bank service charge",
                lines=[LedgerLineSpec("BANK FEES 001", debit=amt), LedgerLineSpec("CASH 001", credit=amt)],
                preparer_name="SYSTEM",
                preparer_id="",
                approver_name="",
                approver_id="",
                tag="background",
                doc_bundle_type="general_journal",
                doc_facts={"jv_no": counters.next_jv(), "purpose": "Bank service charge"},
            )
        )

    # Normal small quarterly stock count variances on other sites (benign baseline)
    for q_idx, (m_num, day_num) in enumerate(((3, 31), (6, 30), (9, 30), (12, 30)), start=1):
        adj_dt = _next_business_day(dt.date(fy, m_num, day_num))
        if adj_dt.year > fy:
            adj_dt = dt.date(fy, 12, 30)
        for site_id in ("SITE-03", "SITE-04"):
            amt = round(rng.uniform(85.0, 620.0), 2)
            sc_doc = f"SC-{fy}-Q{q_idx}-{site_id}"
            gl_p = rng.choice(gl_staff)
            fm_a = rng.choice(fin_mgrs)
            blueprints.append(
                JournalBlueprint(
                    posting_date=adj_dt,
                    source="Inventory",
                    document_number=sc_doc,
                    memo=f"Stock count adjustment {sc_doc}",
                    lines=[LedgerLineSpec("INVENTORY ADJ 001", debit=amt), LedgerLineSpec("INVENTORY 001", credit=amt)],
                    preparer_name=gl_p.name,
                    preparer_id=gl_p.person_id,
                    approver_name=fm_a.name,
                    approver_id=fm_a.person_id,
                    tag="background",
                    doc_bundle_type="inventory_adj",
                    doc_facts={
                        "culprit_pid": None,
                        "gl_clerk_pid": gl_p.person_id,
                        "approver_pid": fm_a.person_id,
                        "site_id": site_id,
                        "sc_doc": sc_doc,
                        "jv_no": counters.next_jv(),
                        "amount": amt,
                        "adj_date": adj_dt.isoformat(),
                        "is_fraud": False,
                        "change_history": [],
                        "emails": [],
                    },
                )
            )

    # Assign random tiebreakers for artifact-free chronological interleaving
    for bp in blueprints:
        bp.sort_jitter = rng.random()

    truth_draft = {
        "culprits": culprit_records,
        "lookalikes": lookalike_records,
    }
    return blueprints, truth_draft
