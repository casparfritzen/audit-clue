"""Per-seed foreign chart-of-accounts, journal, ID, policy, date, and currency conventions.

Overview:
    Decouples the ``patterns`` generator from the Practice company's fixed 40-account
    chart, 11 journal names, ID prefixes, policy codes, date format, currency, and
    column names. Provides four realistic foreign accounting conventions selected
    deterministically by seed (plus ``practice`` mode for reproducing legacy cases):
    1. ``us_gaap_4digit`` — 4-digit US numeric class chart (1xxx-7xxx), site inventory
       sub-accounts (46 accounts), 11 US ERP journal names, ``%Y-%m-%d``, ``CAD``.
    2. ``skr04_german_numeric`` — German SKR04-inspired numeric layout (0xxx-7xxx),
       43 accounts, 10 consolidated journals, ``%d.%m.%Y``, ``EUR``, IBAN bank IDs.
    3. ``segmented_entity_dept`` — Entity-department-account segmented codes
       (``EE-DDD-AAAAA``), site/dept sub-accounts (49 accounts), 12 split journals,
       ``%Y/%m/%d``, ``AUD``.
    4. ``uk_mnemonic_compact`` — Compact UK/IFRS mnemonic chart (37 accounts, fewer
       than Practice), 10 UK ledger journals, ``%d/%m/%Y``, ``GBP``, UK IBANs.

Use Cases:
    - Called by ``company.py`` to attach a ``ChartProfile`` to ``CompanyWorld``.
    - Used by ``processes.py``, ``schemes.py``, ``generate.py``, ``records_writer.py``,
      ``pbc_documents.py``, ``routine_renderer.py``, and ``validate.py`` to guarantee
      100% consistent chart, journal, ID, policy, date, and currency usage across the
      ledger, corporate records, and PBC documents.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import Any

from forensics.gym.generators.patterns.config import (
    CHART_OF_ACCOUNTS,
    CONTROL_PROFILES,
    LEDGER_COLUMNS,
)

FOREIGN_CONVENTION_KEYS: tuple[str, ...] = (
    "us_gaap_4digit",
    "skr04_german_numeric",
    "segmented_entity_dept",
    "uk_mnemonic_compact",
)

PRACTICE_ACCOUNT_CODES: frozenset[str] = frozenset(code for code, _ in CHART_OF_ACCOUNTS)
PRACTICE_ACCOUNT_NAMES: frozenset[str] = frozenset(name.casefold() for _, name in CHART_OF_ACCOUNTS)
PRACTICE_JOURNAL_NAMES: frozenset[str] = frozenset(
    {
        "Accounts Payable",
        "Bank",
        "Cash Disbursements",
        "Cash Receipts",
        "Expense Claims",
        "General",
        "Inventory",
        "Payroll",
        "Property",
        "Sales",
        "Treasury",
    }
)
PRACTICE_POLICY_CODES: frozenset[str] = frozenset({"POL-DOA", "POL-EXP", "POL-PAY", "POL-PROC", "POL-REV"})

# Synonym sets for optional ``--columns foreign`` ledger header renaming/reordering.
# Every synonym aligns with ``forensics.case_schema.LEDGER_FIELDS``.
FOREIGN_COLUMN_SETS: tuple[dict[str, str], ...] = (
    {
        "Entry number": "Journal Entry ID",
        "Line": "Line Number",
        "Line ID": "Posting Line ID",
        "Parent line ID": "Parent Posting ID",
        "Posting date": "Booking Date",
        "Source": "Journal Name",
        "Document number": "Voucher Reference",
        "Memo": "Narrative",
        "Account": "GL Account",
        "Debit": "Debit Amount",
        "Credit": "Credit Amount",
        "Preparer": "Prepared By",
        "Approver": "Authorized By",
        "Status": "Posting Status",
        "Company": "Legal Entity",
        "Company code": "Entity Code",
        "Preparer ID": "Created By ID",
        "Approver ID": "Approved By ID",
    },
    {
        "Entry number": "Transaction ID",
        "Line": "Line Sequence",
        "Line ID": "Journal Line ID",
        "Parent line ID": "Parent Journal Line ID",
        "Posting date": "Book Date",
        "Source": "Journal Source",
        "Document number": "Document Reference",
        "Memo": "Posting Text",
        "Account": "Account Code",
        "Debit": "Debits",
        "Credit": "Credits",
        "Preparer": "Posted By",
        "Approver": "Approved By",
        "Status": "Posting Status",
        "Company": "Organization",
        "Company code": "Organization Code",
        "Preparer ID": "Poster ID",
        "Approver ID": "Authorizer ID",
    },
    {
        "Entry number": "Entry ID",
        "Line": "Line Number",
        "Line ID": "Posting Line ID",
        "Parent line ID": "Parent Posting ID",
        "Posting date": "Transaction Date",
        "Source": "Ledger Source",
        "Document number": "Reference Number",
        "Memo": "Line Description",
        "Account": "Ledger Account",
        "Debit": "Debit Amount",
        "Credit": "Credit Amount",
        "Preparer": "Created By",
        "Approver": "Approved By",
        "Status": "Posting Status",
        "Company": "Company Name",
        "Company code": "Entity Code",
        "Preparer ID": "Prepared By ID",
        "Approver ID": "Approved By ID",
    },
    {
        "Entry number": "Journal Entry Number",
        "Line": "Line Sequence",
        "Line ID": "Journal Line ID",
        "Parent line ID": "Parent Journal Line ID",
        "Posting date": "Date Posted",
        "Source": "Book",
        "Document number": "Document ID",
        "Memo": "Description",
        "Account": "Account Number",
        "Debit": "Debits",
        "Credit": "Credits",
        "Preparer": "Prepared By",
        "Approver": "Authorized By",
        "Status": "Posting Status",
        "Company": "Organisation",
        "Company code": "Organization Code",
        "Preparer ID": "Poster ID",
        "Approver ID": "Authorizer ID",
    },
)


@dataclass(frozen=True)
class IdStyle:
    """Case-specific identifier prefixes, separators, and formatters."""

    entry_prefix: str
    entry_sep: str
    entry_width: int
    line_prefix: str
    line_sep: str
    line_width: int
    person_prefix: str
    person_sep: str
    person_width: int
    emp_no_prefix: str
    emp_no_digits: int
    bank_style: str  # "practice", "bk_num", "iban_de", "ba_seg", "iban_gb"
    reg_prefix: str
    reg_ext_prefix: str
    supplier_prefix: str
    customer_prefix: str
    site_prefix: str
    parcel_prefix: str
    lease_prefix: str
    term_loan_id: str
    rcf_id: str
    prop_purchase_id: str
    board_res_prefix: str
    cap_event_prefix: str
    ins_policy_prefix: str
    org_doc_no: str
    item_prefix: str
    sales_inv_prefix: str
    credit_note_prefix: str
    delivery_note_prefix: str
    receipt_prefix: str
    expense_claim_prefix: str
    wire_prefix: str
    payref_prefix: str
    payref_sep: str
    payslip_prefix: str
    payslip_sep: str
    po_prefix: str
    so_prefix: str
    cpo_prefix: str
    jv_prefix: str
    sc_prefix: str
    rev_prefix: str
    fa_prefix: str
    sn_prefix: str
    bank_stmt_prefix: str
    transfer_prefix: str
    meeting_board_prefix: str
    meeting_mgmt_prefix: str

    def entry_no(self, year: int, idx: int) -> str:
        """Format a sequential ledger entry number."""
        return f"{self.entry_prefix}{self.entry_sep}{year}{self.entry_sep}{idx:0{self.entry_width}d}"

    def line_id(self, seq: int) -> str:
        """Format a sequential ledger line identifier."""
        return f"{self.line_prefix}{self.line_sep}{seq:0{self.line_width}d}"

    def person_id(self, idx: int) -> str:
        """Format a staff directory ``Person ID``."""
        return f"{self.person_prefix}{self.person_sep}{idx:0{self.person_width}d}"

    def ghost_person_id(self) -> str:
        """Format an unlisted leaver ``Person ID`` matching this case's shape."""
        return self.person_id(999)

    def emp_no(self, rng: random.Random, used: set[str]) -> str:
        """Allocate a unique ``Employee no`` matching this case's shape."""
        lo = 10 ** (self.emp_no_digits - 1) + (5000 if self.emp_no_digits >= 5 else 100)
        hi = (10**self.emp_no_digits) - 1000
        if hi <= lo:
            lo = 10 ** (self.emp_no_digits - 1)
            hi = (10**self.emp_no_digits) - 1
        while True:
            cand = f"{self.emp_no_prefix}{rng.randint(lo, hi)}"
            if cand not in used:
                used.add(cand)
                return cand

    def ghost_emp_no(self, rng: random.Random, used: set[str]) -> str:
        """Allocate an unlisted employee number disjoint from active staff."""
        return self.emp_no(rng, used)

    def bank_acct(self, rng: random.Random) -> str:
        """Generate a filename-safe bank account identifier."""
        if self.bank_style == "practice":
            return f"ACCT-{rng.randint(100000000000, 999999999999)}"
        if self.bank_style == "bk_num":
            return f"BK-{rng.randint(1000000000, 9999999999)}"
        if self.bank_style == "iban_de":
            return f"DE{rng.randint(10, 99)}3704{rng.randint(10000000000000, 99999999999999)}"
        if self.bank_style == "ba_seg":
            return f"BA-{rng.randint(1000, 9999)}-{rng.randint(10000000, 99999999)}"
        # iban_gb
        return f"GB{rng.randint(10, 99)}BARC{rng.randint(10000000000000, 99999999999999)}"

    def deterministic_bank_acct(self, seed_int: int) -> str:
        """Generate a deterministic filename-safe bank account identifier from ``seed_int``."""
        local_rng = random.Random(seed_int * 2654435761 + 17)
        return self.bank_acct(local_rng)

    def reg_no(self, rng: random.Random, ext: bool = False) -> str:
        """Generate a corporate registration number."""
        pref = self.reg_ext_prefix if ext else self.reg_prefix
        return f"{pref}-{rng.randint(10000000, 99999999)}"

    def supplier_id(self, idx: int) -> str:
        """Format a supplier master ID."""
        return f"{self.supplier_prefix}{idx:05d}"

    def customer_id(self, idx: int) -> str:
        """Format a customer master ID."""
        return f"{self.customer_prefix}{idx:06d}"

    def site_id(self, idx: int) -> str:
        """Format a site code."""
        return f"{self.site_prefix}{idx:02d}"

    def parcel_id(self, rng: random.Random) -> str:
        """Generate a land parcel identifier."""
        return f"{self.parcel_prefix}{rng.randint(100000, 999999)}"

    def lease_id(self, idx: int) -> str:
        """Format a lease schedule identifier."""
        return f"{self.lease_prefix}{idx:02d}"

    def item_code(self, idx: int) -> str:
        """Format an item master SKU code."""
        width = 3 if self.item_prefix == "P-" else 4
        return f"{self.item_prefix}{idx:0{width}d}"

    def ins_policy_no(self, rng: random.Random) -> str:
        """Generate an insurance policy schedule reference."""
        return f"{self.ins_policy_prefix}{rng.randint(100000, 999999)}"

    def board_res_id(self, fy: int, seq: int) -> str:
        """Format a board resolution reference."""
        sep = "_" if self.board_res_prefix.endswith("_") else "-"
        return f"{self.board_res_prefix}{fy}{sep}{seq:02d}"

    def cap_event_id(self, fy: int, seq: int = 1) -> str:
        """Format a dividend/capital event reference."""
        sep = "_" if self.cap_event_prefix.endswith("_") else "-"
        return f"{self.cap_event_prefix}{fy}{sep}{seq:02d}"

    def payslip_no(self, ym: str, emp_no: str) -> str:
        """Format a monthly payroll slip document number."""
        return f"{self.payslip_prefix}{self.payslip_sep}{ym}{self.payslip_sep}{emp_no}"

    def payref_no(self, run_no: int, seq: int) -> str:
        """Format a payment-run disbursement reference."""
        return f"{self.payref_prefix}{self.payref_sep}{run_no:04d}{self.payref_sep}{seq:05d}"

    def is_payref(self, doc_no: str) -> bool:
        """Return True if ``doc_no`` matches this case's payment-run prefix."""
        return doc_no.startswith(f"{self.payref_prefix}{self.payref_sep}")

    def parse_payref_run(self, payref: str) -> int | None:
        """Extract the integer payment run number from a payment-run reference."""
        parts = re.split(r"[-_.]", payref)
        if len(parts) >= 2 and parts[1].isdigit():
            return int(parts[1])
        return None

    def sc_doc_no(self, yr: int, tag: str, site_id: str) -> str:
        """Format a stock-count adjustment document reference."""
        sep = "_" if self.sc_prefix.endswith("_") else "-"
        return f"{self.sc_prefix}{yr}{sep}{tag}{sep}{site_id}"

    def fa_no(self, sfx: str) -> str:
        """Format a fixed asset register tag from an entry suffix."""
        return f"{self.fa_prefix}{int(sfx):07d}"

    def sn_no(self, num: int) -> str:
        """Format a fixed asset serial number."""
        return f"{self.sn_prefix}{num}"

    def cpo_no(self, num: int) -> str:
        """Format a customer purchase order reference."""
        return f"{self.cpo_prefix}{num}"

    def jv_no_from_sfx(self, sfx: str) -> str:
        """Format a deterministic journal voucher reference from an entry suffix."""
        return f"{self.jv_prefix}{int(sfx):06d}"

    def meeting_board_id(self, fy: int, q: int) -> str:
        """Format a quarterly board meeting minutes ID."""
        sep = "_" if self.meeting_board_prefix.endswith("_") else "-"
        return f"{self.meeting_board_prefix}{fy}{sep}{q}"

    def meeting_mgmt_id(self, fy: int, m: int) -> str:
        """Format a monthly management meeting minutes ID."""
        sep = "_" if self.meeting_mgmt_prefix.endswith("_") else "-"
        return f"{self.meeting_mgmt_prefix}{fy}{sep}{m:02d}"

    def seq_token_regex(self) -> re.Pattern[str]:
        """Compile a regex matching all renumbered internal ERP document tokens for this case."""
        parts = [
            rf"{re.escape(self.receipt_prefix)}\d{{5}}",
            rf"{re.escape(self.delivery_note_prefix)}\d{{5}}",
            rf"{re.escape(self.expense_claim_prefix)}\d{{4,5}}",
            rf"{re.escape(self.wire_prefix)}\d{{4,5}}",
            rf"{re.escape(self.payref_prefix)}{re.escape(self.payref_sep)}\d{{4}}{re.escape(self.payref_sep)}\d{{5}}",
            rf"{re.escape(self.credit_note_prefix)}\d{{5}}",
            rf"{re.escape(self.sales_inv_prefix)}\d{{5}}",
        ]
        return re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(parts) + r")(?![A-Za-z0-9_])")


@dataclass
class ChartProfile:
    """Complete per-seed chart of accounts, journals, IDs, policies, dates, currency, and columns."""

    mode: str  # "foreign" or "practice"
    convention: str  # "us_gaap_4digit", "skr04_german_numeric", "segmented_entity_dept", "uk_mnemonic_compact", "practice"
    accounts: tuple[tuple[str, str], ...]
    code_to_name: dict[str, str]
    canonical_to_code: dict[str, str]
    site_subaccounts: dict[tuple[str, int], str]
    code_to_canonicals: dict[str, tuple[str, ...]]
    ledger_acct_fmt: str
    tb_acct_fmt: str
    journal_map: dict[str, str]
    inventory_adj_journal: str
    date_format: str
    currency_code: str
    currency_symbol: str
    ids: IdStyle
    policy_codes: dict[str, str]
    policy_wording: dict[str, str]
    control_profile: dict[str, Any]
    columns_mode: str  # "contract" or "foreign"
    ledger_columns: tuple[str, ...]
    canonical_to_ledger_col: dict[str, str]

    @property
    def is_foreign(self) -> bool:
        """Return True when this case uses a non-Practice chart convention."""
        return self.mode != "practice"

    @property
    def distinct_journals(self) -> list[str]:
        """Sorted list of distinct journal names emitted by this case."""
        names = set(self.journal_map.values())
        names.add(self.inventory_adj_journal)
        return sorted(names)

    def resolve_code(self, canonical_code: str, site_idx: int | None = None) -> str:
        """Map an internal canonical account key (e.g. ``'AP 001'``) to this case's account code."""
        if canonical_code in self.code_to_name and canonical_code not in self.canonical_to_code:
            return canonical_code
        if site_idx is not None and (canonical_code, site_idx) in self.site_subaccounts:
            return self.site_subaccounts[(canonical_code, site_idx)]
        if site_idx is not None and site_idx >= 3 and (canonical_code, 3) in self.site_subaccounts:
            return self.site_subaccounts[(canonical_code, 3)]
        return self.canonical_to_code.get(canonical_code, canonical_code)

    def ledger_account(self, code: str) -> str:
        """Format a case account code into the full ledger ``Account`` cell value."""
        name = self.code_to_name.get(code, "")
        if not name and code in self.canonical_to_code:
            code = self.canonical_to_code[code]
            name = self.code_to_name.get(code, "")
        return self.ledger_acct_fmt.format(code=code, name=name).strip()

    def tb_account(self, code: str) -> str:
        """Format a case account code into the trial balance / journal voucher ``Account`` string."""
        name = self.code_to_name.get(code, "")
        if not name and code in self.canonical_to_code:
            code = self.canonical_to_code[code]
            name = self.code_to_name.get(code, "")
        return self.tb_acct_fmt.format(code=code, name=name).strip()

    def account_name(self, code: str) -> str:
        """Return the plain human name for a case account code."""
        if code in self.code_to_name:
            return self.code_to_name[code]
        mapped = self.canonical_to_code.get(code, code)
        return self.code_to_name.get(mapped, code)

    def account_name_for_canonical(self, canonical_code: str, site_idx: int | None = None) -> str:
        """Return the plain human name for a canonical account key."""
        return self.account_name(self.resolve_code(canonical_code, site_idx=site_idx))

    def parse_ledger_account(self, ledger_val: str) -> str:
        """Extract this case's exact account code from a ledger ``Account`` string."""
        text = ledger_val.strip()
        if text in self.code_to_name:
            return text
        if text.startswith("Source account "):
            text = text[len("Source account ") :]
        for code in sorted(self.code_to_name, key=len, reverse=True):
            if text == code or text.startswith(code + " ") or text.startswith(code + ":") or text.startswith(code + " -"):
                return code
        return text

    def is_canonical(self, case_code: str, *canonicals: str) -> bool:
        """Return True if ``case_code`` belongs to any of the supplied canonical roles."""
        if case_code in canonicals:
            return True
        mapped = self.code_to_canonicals.get(case_code, ())
        return any(c in mapped for c in canonicals)

    def resolve_journal(self, canonical_source: str, doc_no: str = "") -> str:
        """Map a canonical journal name to this case's journal ``Source`` label."""
        if canonical_source == "Inventory" and doc_no.startswith(self.ids.sc_prefix):
            return self.inventory_adj_journal
        return self.journal_map.get(canonical_source, canonical_source)

    def reverse_journal(self, case_source: str, doc_no: str = "", memo: str = "") -> str:
        """Map a case journal ``Source`` label back to a canonical journal for ``routine_renderer``."""
        if case_source in PRACTICE_JOURNAL_NAMES and not self.is_foreign:
            return case_source
        if case_source == self.inventory_adj_journal and self.inventory_adj_journal != self.journal_map["Inventory"]:
            return "Inventory"
        matches = [canon for canon, lbl in self.journal_map.items() if lbl == case_source]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            # Disambiguate merged journals (e.g., Bank + Treasury -> "Financing Journals" or "Bank Book")
            if "Bank" in matches and "Treasury" in matches:
                if doc_no.startswith(self.ids.bank_stmt_prefix) or doc_no.startswith(self.ids.transfer_prefix):
                    return "Bank"
                return "Treasury"
            if "Property" in matches and "General" in matches:
                if "rent " in memo.lower() or "purchase of " in memo.lower():
                    return "Property"
                return "General"
            return matches[0]
        return case_source

    def format_money(self, amount: float, *, with_commas: bool = True) -> str:
        """Format a monetary amount with this case's currency code."""
        num = f"{amount:,.2f}" if with_commas else f"{amount:.2f}"
        return f"{self.currency_code} {num}"

    def build_policy_specs(self, fy: int, control: dict[str, Any]) -> list[tuple[str, str, str, list[tuple[str, str]]]]:
        """Build the 5 corporate policy specs with case-specific codes, wording, currency, and limits."""
        eff_dt = f"{fy - 1}-01-01"
        days = control["payment_run_days"]
        run_days_str = " and ".join(days) if len(days) == 2 else ", ".join(days)
        terms_days = int(control.get("standard_terms_days", 30))
        cur = self.currency_code
        p = self.policy_codes
        w = self.policy_wording

        if not self.is_foreign:
            return [
                (
                    "POL-DOA",
                    "company/policy-doa.pdf",
                    "Delegation of authority policy",
                    [
                        ("Policy", "POL-DOA"),
                        ("Effective", eff_dt),
                        ("Owner", "Chief financial officer"),
                        ("Basis", "approval limits per role in authority_matrix"),
                        ("Journals", "approved in the workflow; outside it only under a written delegation"),
                        ("Period end", "the controller delegates journal approval to the ledger team for the close"),
                    ],
                ),
                (
                    "POL-EXP",
                    "company/policy-exp.pdf",
                    "Travel and expenses policy",
                    [
                        ("Policy", "POL-EXP"),
                        ("Effective", eff_dt),
                        ("Owner", "Financial controller"),
                        ("Second approval from", f"USD {control['expense_second_approval']:.2f}"),
                        ("Receipt required from", f"USD {control['expense_receipt_from']:.2f}"),
                        ("Daily allowance", "per travel policy without receipt"),
                        ("Reimbursement", "paid to employee payroll account unless registered"),
                    ],
                ),
                (
                    "POL-PAY",
                    "company/policy-pay.pdf",
                    "Payments and bank details policy",
                    [
                        ("Policy", "POL-PAY"),
                        ("Effective", eff_dt),
                        ("Owner", "Treasury manager"),
                        ("Supplier bank changes", "written notice on the supplier record, entered by supplier maintenance"),
                        ("Payment runs", run_days_str),
                        ("Payroll bank changes", "signed form from the employee"),
                        ("Duplicate check", "system blocks duplicate supplier invoices unless overridden with reason"),
                    ],
                ),
                (
                    "POL-PROC",
                    "company/policy-proc.pdf",
                    "Procurement policy",
                    [
                        ("Policy", "POL-PROC"),
                        ("Effective", eff_dt),
                        ("Owner", "Procurement director"),
                        ("Purchase order required", "Yes"),
                        ("Three way match", "invoice, order and goods receipt for goods"),
                        ("New supplier", "requested by the business, set up by supplier maintenance"),
                        ("Interests", "employees must declare any outside interest in a supplier on the register"),
                    ],
                ),
                (
                    "POL-REV",
                    "company/policy-rev.pdf",
                    "Revenue recognition policy",
                    [
                        ("Policy", "POL-REV"),
                        ("Effective", eff_dt),
                        ("Owner", "Financial controller"),
                        ("Goods", "on shipment"),
                        ("Bill and hold", "only under a signed customer agreement"),
                        ("Advance billing", "only under contract"),
                        ("Release without shipment", "prohibited absent signed advance-billing or bill-and-hold contract"),
                    ],
                ),
            ]

        return [
            (
                p["doa"],
                f"company/policy-{p['doa'].lower()}.pdf",
                w["doa_title"],
                [
                    ("Policy", p["doa"]),
                    ("Effective", eff_dt),
                    ("Owner", "Chief financial officer"),
                    ("Basis", w["doa_basis"]),
                    ("Journals", w["doa_journals"]),
                    ("Period end", w["doa_close"]),
                ],
            ),
            (
                p["exp"],
                f"company/policy-{p['exp'].lower()}.pdf",
                w["exp_title"],
                [
                    ("Policy", p["exp"]),
                    ("Effective", eff_dt),
                    ("Owner", "Financial controller"),
                    (w["exp_second_label"], f"{cur} {control['expense_second_approval']:.2f}"),
                    (w["exp_receipt_label"], f"{cur} {control['expense_receipt_from']:.2f}"),
                    (w["exp_allowance_label"], w["exp_allowance_text"]),
                    ("Reimbursement", w["exp_reimb_text"]),
                ],
            ),
            (
                p["pay"],
                f"company/policy-{p['pay'].lower()}.pdf",
                w["pay_title"],
                [
                    ("Policy", p["pay"]),
                    ("Effective", eff_dt),
                    ("Owner", "Treasury manager"),
                    ("Supplier bank changes", w["pay_bank_text"]),
                    (w["pay_run_label"], run_days_str),
                    (w["pay_terms_label"], f"net {terms_days} days"),
                    ("Payroll bank changes", w["pay_payroll_text"]),
                    ("Duplicate check", w["pay_dup_text"]),
                ],
            ),
            (
                p["proc"],
                f"company/policy-{p['proc'].lower()}.pdf",
                w["proc_title"],
                [
                    ("Policy", p["proc"]),
                    ("Effective", eff_dt),
                    ("Owner", "Procurement director"),
                    ("Purchase order required", "Yes"),
                    ("Three way match", w["proc_match_text"]),
                    ("New supplier", w["proc_onboard_text"]),
                    ("Interests", w["proc_interest_text"]),
                ],
            ),
            (
                p["rev"],
                f"company/policy-{p['rev'].lower()}.pdf",
                w["rev_title"],
                [
                    ("Policy", p["rev"]),
                    ("Effective", eff_dt),
                    ("Owner", "Financial controller"),
                    ("Goods", w["rev_goods_text"]),
                    ("Bill and hold", w["rev_bh_text"]),
                    ("Advance billing", w["rev_adv_text"]),
                    ("Release without shipment", w["rev_release_text"]),
                ],
            ),
        ]


def _build_columns(columns_mode: str, convention_idx: int, seed: int) -> tuple[tuple[str, ...], dict[str, str]]:
    """Build output ledger column names and order (contract 18 or foreign synonyms)."""
    if columns_mode != "foreign":
        return LEDGER_COLUMNS, {c: c for c in LEDGER_COLUMNS}
    syn_map = FOREIGN_COLUMN_SETS[convention_idx % len(FOREIGN_COLUMN_SETS)]
    ordered_canon = list(LEDGER_COLUMNS)
    rng = random.Random(seed * 4099 + 13)
    rng.shuffle(ordered_canon)
    return tuple(syn_map[c] for c in ordered_canon), dict(syn_map)


def _invert_canonical_map(
    canonical_to_code: dict[str, str],
    site_subaccounts: dict[tuple[str, int], str],
) -> dict[str, tuple[str, ...]]:
    """Build reverse index from case account code to all canonical keys mapped to it."""
    rev: dict[str, list[str]] = {}
    for canon, code in canonical_to_code.items():
        rev.setdefault(code, []).append(canon)
    for (canon, _site_idx), code in site_subaccounts.items():
        lst = rev.setdefault(code, [])
        if canon not in lst:
            lst.append(canon)
    return {k: tuple(v) for k, v in rev.items()}


def _practice_id_style() -> IdStyle:
    return IdStyle(
        entry_prefix="GJ",
        entry_sep="-",
        entry_width=7,
        line_prefix="JEL",
        line_sep="-",
        line_width=8,
        person_prefix="p",
        person_sep="-",
        person_width=5,
        emp_no_prefix="",
        emp_no_digits=6,
        bank_style="practice",
        reg_prefix="REG",
        reg_ext_prefix="REGX",
        supplier_prefix="supplier-",
        customer_prefix="customer-",
        site_prefix="SITE-",
        parcel_prefix="PARCEL-",
        lease_prefix="LS-",
        term_loan_id="TL-01",
        rcf_id="RCF-01",
        prop_purchase_id="PT-01",
        board_res_prefix="BR-",
        cap_event_prefix="CE-",
        ins_policy_prefix="POL-",
        org_doc_no="ORG-01",
        item_prefix="P-",
        sales_inv_prefix="INV-",
        credit_note_prefix="CN-",
        delivery_note_prefix="DN-",
        receipt_prefix="RCPT-",
        expense_claim_prefix="EC-",
        wire_prefix="WIRE-",
        payref_prefix="PAYREF",
        payref_sep="-",
        payslip_prefix="PAYSLIP",
        payslip_sep="-",
        po_prefix="PO-",
        so_prefix="SO-",
        cpo_prefix="CPO-",
        jv_prefix="JV-",
        sc_prefix="SC-",
        rev_prefix="REV-",
        fa_prefix="FA-",
        sn_prefix="SN-",
        bank_stmt_prefix="BANK-",
        transfer_prefix="TRF-",
        meeting_board_prefix="BM-",
        meeting_mgmt_prefix="MM-",
    )


def build_chart_profile(
    seed: int,
    chart: str = "foreign",
    columns: str = "contract",
) -> ChartProfile:
    """Construct the deterministic ``ChartProfile`` for ``seed``, ``chart``, and ``columns``."""
    chart_norm = chart.strip().lower()
    columns_norm = columns.strip().lower()
    if columns_norm not in ("contract", "foreign"):
        raise ValueError(f"Unsupported --columns {columns!r}; expected 'contract' or 'foreign'.")

    if chart_norm == "practice":
        canon_map = {code: code for code, _ in CHART_OF_ACCOUNTS}
        code_to_name = dict(CHART_OF_ACCOUNTS)
        journal_map = {j: j for j in sorted(PRACTICE_JOURNAL_NAMES)}
        control = dict(CONTROL_PROFILES[(seed * 5 + 2) % len(CONTROL_PROFILES)])
        control.setdefault("standard_terms_days", 30)
        control.setdefault("terms_pool", (5, 10, 15, 15, 30, 30, 30, 45))
        cols, col_map = _build_columns(columns_norm, 0, seed)
        return ChartProfile(
            mode="practice",
            convention="practice",
            accounts=CHART_OF_ACCOUNTS,
            code_to_name=code_to_name,
            canonical_to_code=canon_map,
            site_subaccounts={},
            code_to_canonicals={code: (code,) for code in canon_map},
            ledger_acct_fmt="Source account {code} {name}",
            tb_acct_fmt="{code} {name}",
            journal_map=journal_map,
            inventory_adj_journal="Inventory",
            date_format="%m/%d/%Y",
            currency_code="USD",
            currency_symbol="$",
            ids=_practice_id_style(),
            policy_codes={"doa": "POL-DOA", "exp": "POL-EXP", "pay": "POL-PAY", "proc": "POL-PROC", "rev": "POL-REV"},
            policy_wording={},
            control_profile=control,
            columns_mode=columns_norm,
            ledger_columns=cols,
            canonical_to_ledger_col=col_map,
        )

    if chart_norm == "foreign":
        conv_idx = (seed - 101) % len(FOREIGN_CONVENTION_KEYS)
        convention = FOREIGN_CONVENTION_KEYS[conv_idx]
    elif chart_norm in FOREIGN_CONVENTION_KEYS:
        convention = chart_norm
        conv_idx = FOREIGN_CONVENTION_KEYS.index(convention)
    else:
        raise ValueError(
            f"Unsupported --chart {chart!r}; expected 'foreign', 'practice', or one of {FOREIGN_CONVENTION_KEYS}."
        )

    cols, col_map = _build_columns(columns_norm, conv_idx, seed)

    if convention == "us_gaap_4digit":
        accounts: tuple[tuple[str, str], ...] = (
            ("1010", "Operating bank balance"),
            ("1020", "Payroll disbursement bank"),
            ("1110", "Trade receivables"),
            ("1150", "Prepaid vendor deposits"),
            ("1210", "Merchandise stock - main warehouse"),
            ("1211", "Merchandise stock - plant A"),
            ("1212", "Merchandise stock - plant B"),
            ("1213", "Merchandise stock - regional depot"),
            ("1510", "Freehold land parcels"),
            ("1520", "Owned commercial buildings"),
            ("1530", "Capital equipment and machinery"),
            ("1590", "Accumulated depreciation reserve"),
            ("2010", "Trade payables"),
            ("2110", "Accrued operating liabilities"),
            ("2120", "Accrued purchases"),
            ("2130", "Accrued facility interest"),
            ("2210", "Employee tax withholdings"),
            ("2220", "Output sales tax liability"),
            ("2310", "Declared dividends payable"),
            ("2510", "Senior term loan"),
            ("2520", "Working capital credit facility"),
            ("3010", "Common stock"),
            ("3020", "Paid-in capital surplus"),
            ("3100", "Accumulated retained profits"),
            ("4010", "Net sales of goods"),
            ("4020", "Field installation revenue"),
            ("5010", "Direct cost of sales"),
            ("5090", "Inventory variance adjustments"),
            ("6010", "Salaries and wages"),
            ("6020", "Employer payroll contributions"),
            ("6110", "Facility lease expense"),
            ("6120", "Commercial insurance premiums"),
            ("6130", "Real estate tax"),
            ("6140", "Power and municipal utilities"),
            ("6210", "Equipment repairs and upkeep"),
            ("6220", "Outbound freight and shipping"),
            ("6310", "Business travel costs"),
            ("6320", "Client meals and hospitality"),
            ("6330", "Office consumables and IT"),
            ("6340", "Legal and advisory fees"),
            ("6350", "Brand marketing and events"),
            ("6410", "Fixed asset depreciation"),
            ("6420", "Software subscriptions"),
            ("6490", "Banking service fees"),
            ("7010", "Bank deposit interest"),
            ("7110", "Debt finance costs"),
        )
        canonical_to_code = {
            "CASH 001": "1010",
            "CASH 002": "1020",
            "AR 001": "1110",
            "INVENTORY 001": "1210",
            "LAND 001": "1510",
            "BUILDINGS 001": "1520",
            "FIXED ASSET 001": "1530",
            "ACCUM DEPR 001": "1590",
            "AP 001": "2010",
            "ACCRUED 001": "2110",
            "ACCRUED INTEREST 001": "2130",
            "WH PAYABLE 001": "2210",
            "SALES TAX 001": "2220",
            "DIVIDENDS PAYABLE 001": "2310",
            "LOAN 001": "2510",
            "LOAN 002": "2520",
            "SHARE CAPITAL 001": "3010",
            "SHARE PREMIUM 001": "3020",
            "CAPITAL 001": "3100",
            "SERVICE REVENUE 001": "4010",
            "SERVICE REVENUE 002": "4020",
            "COGS 001": "5010",
            "INVENTORY ADJ 001": "5090",
            "WAGES 001": "6010",
            "PAYROLL TAX 001": "6020",
            "RENT 001": "6110",
            "INSURANCE 001": "6120",
            "PROPERTY TAX 001": "6130",
            "UTILITIES 001": "6140",
            "REPAIRS 001": "6210",
            "FREIGHT 001": "6220",
            "TRAVEL 001": "6310",
            "MEALS 001": "6320",
            "OFFICE 001": "6330",
            "PROF FEES 001": "6340",
            "MARKETING 001": "6350",
            "DEPR EXPENSE 001": "6410",
            "BANK FEES 001": "6490",
            "INTEREST 001": "7010",
            "INTEREST EXPENSE 001": "7110",
        }
        site_subaccounts = {
            ("INVENTORY 001", 1): "1211",
            ("INVENTORY 001", 2): "1212",
            ("INVENTORY 001", 3): "1213",
        }
        journal_map = {
            "Accounts Payable": "Vendor Bills",
            "Cash Disbursements": "Outgoing Payments",
            "Cash Receipts": "Customer Receipts",
            "Expense Claims": "Staff Expenses",
            "General": "General Ledger",
            "Inventory": "Warehouse Movements",
            "Payroll": "Pay Run",
            "Property": "Fixed Assets",
            "Sales": "Customer Invoices",
            "Treasury": "Cash Management",
            "Bank": "Bank Feed",
        }
        ids = IdStyle(
            entry_prefix="JE",
            entry_sep="-",
            entry_width=6,
            line_prefix="LN",
            line_sep="-",
            line_width=8,
            person_prefix="USR",
            person_sep="-",
            person_width=5,
            emp_no_prefix="",
            emp_no_digits=5,
            bank_style="bk_num",
            reg_prefix="CO",
            reg_ext_prefix="EXT",
            supplier_prefix="VND-",
            customer_prefix="CLI-",
            site_prefix="LOC-",
            parcel_prefix="LOT-",
            lease_prefix="LSE-",
            term_loan_id="TERM-01",
            rcf_id="REV-FAC-01",
            prop_purchase_id="ACQ-01",
            board_res_prefix="RES-",
            cap_event_prefix="DIV-",
            ins_policy_prefix="INS-",
            org_doc_no="MANUAL-01",
            item_prefix="SKU-",
            sales_inv_prefix="SINV-",
            credit_note_prefix="CRN-",
            delivery_note_prefix="SHP-",
            receipt_prefix="REC-",
            expense_claim_prefix="EXP-",
            wire_prefix="WTR-",
            payref_prefix="PRUN",
            payref_sep="-",
            payslip_prefix="PS",
            payslip_sep="-",
            po_prefix="PUR-",
            so_prefix="ORD-",
            cpo_prefix="CUSTPO-",
            jv_prefix="VCH-",
            sc_prefix="CNT-",
            rev_prefix="VOID-",
            fa_prefix="AST-",
            sn_prefix="SER-",
            bank_stmt_prefix="STMT-",
            transfer_prefix="XFER-",
            meeting_board_prefix="BOD-",
            meeting_mgmt_prefix="EXCO-",
        )
        control = {
            "name": "strict_us",
            "limit_mult": 0.8,
            "expense_second_approval": 450.0,
            "expense_receipt_from": 50.0,
            "payment_run_days": ("Monday", "Thursday"),
            "payment_weekdays": (0, 3),
            "standing_delegations": 6,
            "standard_terms_days": 30,
            "terms_pool": (15, 30, 30, 45),
        }
        policy_codes = {"doa": "FIN-101", "exp": "FIN-102", "pay": "FIN-103", "proc": "FIN-104", "rev": "FIN-105"}
        policy_wording = {
            "doa_title": "Signing authority standard",
            "doa_basis": "role spending ceilings defined in authority_matrix",
            "doa_journals": "workflow sign-off required; manual bypass requires active written delegation",
            "doa_close": "controller may delegate close postings to finance staff in writing",
            "exp_title": "Employee travel and expense standard",
            "exp_second_label": "Dual approval threshold",
            "exp_receipt_label": "Receipt threshold",
            "exp_allowance_label": "Per diem",
            "exp_allowance_text": "per diem allowance per travel guide; no receipt required",
            "exp_reimb_text": "settled to payroll bank details on file unless updated",
            "pay_title": "Vendor disbursements and banking control",
            "pay_bank_text": "signed vendor change letter validated by supplier maintenance",
            "pay_run_label": "Disbursement days",
            "pay_terms_label": "Standard settlement terms",
            "pay_payroll_text": "employee-signed banking instruction verified by HR",
            "pay_dup_text": "duplicate vendor bills blocked unless supervisor overrides with justification",
            "proc_title": "Purchasing and vendor governance standard",
            "proc_match_text": "three-way match across purchase order, delivery receipt, and bill",
            "proc_onboard_text": "business request reviewed and entered by vendor master team",
            "proc_interest_text": "staff must disclose supplier financial or family ties on the conflicts register",
            "rev_title": "Revenue cutoff and billing standard",
            "rev_goods_text": "recognized upon physical dispatch and title transfer",
            "rev_bh_text": "permitted solely with executed customer bill-and-hold agreement",
            "rev_adv_text": "permitted solely under executed milestone billing contract",
            "rev_release_text": "manual billing-hold release without shipment is prohibited absent contract",
        }
        return ChartProfile(
            mode="foreign",
            convention=convention,
            accounts=accounts,
            code_to_name=dict(accounts),
            canonical_to_code=canonical_to_code,
            site_subaccounts=site_subaccounts,
            code_to_canonicals=_invert_canonical_map(canonical_to_code, site_subaccounts),
            ledger_acct_fmt="{code} - {name}",
            tb_acct_fmt="{code} {name}",
            journal_map=journal_map,
            inventory_adj_journal=journal_map["Inventory"],
            date_format="%Y-%m-%d",
            currency_code="CAD",
            currency_symbol="C$",
            ids=ids,
            policy_codes=policy_codes,
            policy_wording=policy_wording,
            control_profile=control,
            columns_mode=columns_norm,
            ledger_columns=cols,
            canonical_to_ledger_col=col_map,
        )

    if convention == "skr04_german_numeric":
        accounts = (
            ("0200", "Freehold land"),
            ("0240", "Commercial buildings"),
            ("0420", "Plant and machinery"),
            ("0490", "Accumulated asset depreciation"),
            ("1010", "Stock on hand"),
            ("1200", "Trade debtors"),
            ("1360", "Advance payments to vendors"),
            ("1800", "Operating bank account"),
            ("1810", "Payroll clearing bank"),
            ("2000", "Subscribed ordinary shares"),
            ("2050", "Capital reserve premium"),
            ("2900", "Unappropriated profit carried forward"),
            ("2970", "Approved dividends payable"),
            ("3150", "Long-term bank borrowings"),
            ("3160", "Revolving bank credit line"),
            ("3300", "Trade creditors"),
            ("3410", "Accrued purchases and liabilities"),
            ("3420", "Accrued loan interest"),
            ("3720", "Withholding tax and PAYE payable"),
            ("3806", "Output VAT payable"),
            ("4000", "Product turnover"),
            ("4400", "Technical service turnover"),
            ("5000", "Cost of sales"),
            ("5880", "Stock count adjustments"),
            ("6010", "Staff salaries"),
            ("6110", "Social security contributions"),
            ("6220", "Scheduled depreciation charge"),
            ("6310", "Premises rent"),
            ("6400", "Corporate insurance premiums"),
            ("6470", "Machinery maintenance and repairs"),
            ("6560", "Freight and haulage"),
            ("6600", "Trade fairs and advertising"),
            ("6650", "Employee travel expenses"),
            ("6660", "Hospitality and catering"),
            ("6805", "Office stationery and supplies"),
            ("6825", "Audit legal and consulting"),
            ("6855", "Bank account fees"),
            ("6890", "Energy water and utilities"),
            ("6910", "Municipal real estate tax"),
            ("6980", "General administrative sundries"),
            ("7100", "Interest earned on deposits"),
            ("7310", "Facility interest charges"),
            ("7320", "Commitment fees on credit line"),
        )
        canonical_to_code = {
            "LAND 001": "0200",
            "BUILDINGS 001": "0240",
            "FIXED ASSET 001": "0420",
            "ACCUM DEPR 001": "0490",
            "INVENTORY 001": "1010",
            "AR 001": "1200",
            "CASH 001": "1800",
            "CASH 002": "1810",
            "SHARE CAPITAL 001": "2000",
            "SHARE PREMIUM 001": "2050",
            "CAPITAL 001": "2900",
            "DIVIDENDS PAYABLE 001": "2970",
            "LOAN 001": "3150",
            "LOAN 002": "3160",
            "AP 001": "3300",
            "ACCRUED 001": "3410",
            "ACCRUED INTEREST 001": "3420",
            "WH PAYABLE 001": "3720",
            "SALES TAX 001": "3806",
            "SERVICE REVENUE 001": "4000",
            "SERVICE REVENUE 002": "4400",
            "COGS 001": "5000",
            "INVENTORY ADJ 001": "5880",
            "WAGES 001": "6010",
            "PAYROLL TAX 001": "6110",
            "DEPR EXPENSE 001": "6220",
            "RENT 001": "6310",
            "INSURANCE 001": "6400",
            "REPAIRS 001": "6470",
            "FREIGHT 001": "6560",
            "MARKETING 001": "6600",
            "TRAVEL 001": "6650",
            "MEALS 001": "6660",
            "OFFICE 001": "6805",
            "PROF FEES 001": "6825",
            "BANK FEES 001": "6855",
            "UTILITIES 001": "6890",
            "PROPERTY TAX 001": "6910",
            "INTEREST 001": "7100",
            "INTEREST EXPENSE 001": "7310",
        }
        journal_map = {
            "Accounts Payable": "Supplier Invoices",
            "Cash Disbursements": "Payment Runs",
            "Cash Receipts": "Incoming Payments",
            "Expense Claims": "Expense Reports",
            "General": "Manual Journals",
            "Inventory": "Stock Movements",
            "Payroll": "Salary Journal",
            "Property": "Asset Register",
            "Sales": "Sales Billing",
            "Treasury": "Financing Journals",
            "Bank": "Financing Journals",  # Consolidated into 10 journals total
        }
        ids = IdStyle(
            entry_prefix="BU",
            entry_sep="-",
            entry_width=7,
            line_prefix="POS",
            line_sep="-",
            line_width=8,
            person_prefix="MIT",
            person_sep="-",
            person_width=5,
            emp_no_prefix="MA",
            emp_no_digits=5,
            bank_style="iban_de",
            reg_prefix="HRB",
            reg_ext_prefix="HRA",
            supplier_prefix="KRED-",
            customer_prefix="DEB-",
            site_prefix="WRK-",
            parcel_prefix="FLUR-",
            lease_prefix="MIET-",
            term_loan_id="DAR-01",
            rcf_id="KKL-01",
            prop_purchase_id="KAUF-01",
            board_res_prefix="BES-",
            cap_event_prefix="AUS-",
            ins_policy_prefix="VERS-",
            org_doc_no="HANDBUCH-01",
            item_prefix="ART-",
            sales_inv_prefix="RE-",
            credit_note_prefix="GS-",
            delivery_note_prefix="LFS-",
            receipt_prefix="EIN-",
            expense_claim_prefix="SPES-",
            wire_prefix="UEB-",
            payref_prefix="ZLAUF",
            payref_sep="-",
            payslip_prefix="LOHN",
            payslip_sep="-",
            po_prefix="BEST-",
            so_prefix="AUFT-",
            cpo_prefix="KDB-",
            jv_prefix="BEL-",
            sc_prefix="INVZ-",
            rev_prefix="STOR-",
            fa_prefix="ANL-",
            sn_prefix="SNR-",
            bank_stmt_prefix="KTO-",
            transfer_prefix="UMB-",
            meeting_board_prefix="AR-",
            meeting_mgmt_prefix="GF-",
        )
        control = {
            "name": "moderate_eu",
            "limit_mult": 1.2,
            "expense_second_approval": 600.0,
            "expense_receipt_from": 75.0,
            "payment_run_days": ("Wednesday", "Friday"),
            "payment_weekdays": (2, 4),
            "standing_delegations": 8,
            "standard_terms_days": 45,
            "terms_pool": (14, 30, 45, 60),
        }
        policy_codes = {"doa": "GOV-01", "exp": "GOV-02", "pay": "GOV-03", "proc": "GOV-04", "rev": "GOV-05"}
        policy_wording = {
            "doa_title": "Authority and signing directive",
            "doa_basis": "approval limits governed by authority_matrix",
            "doa_journals": "all postings require system workflow approval unless covered by written delegation",
            "doa_close": "controller delegates close journal sign-off to accounting team during month-end",
            "exp_title": "Business travel and expense directive",
            "exp_second_label": "Second approval threshold",
            "exp_receipt_label": "Receipt required above",
            "exp_allowance_label": "Daily allowance",
            "exp_allowance_text": "daily allowance per travel schedule without receipt",
            "exp_reimb_text": "transferred to registered payroll IBAN on file",
            "pay_title": "Treasury and disbursement directive",
            "pay_bank_text": "written vendor IBAN confirmation recorded by master-data team",
            "pay_run_label": "Payment schedule",
            "pay_terms_label": "Payment terms",
            "pay_payroll_text": "signed employee bank mandate verified by HR",
            "pay_dup_text": "automated duplicate invoice control active unless overridden with documented reason",
            "proc_title": "Procurement and supplier directive",
            "proc_match_text": "goods bills require matching order and warehouse receipt",
            "proc_onboard_text": "requested by operations and activated by procurement master data",
            "proc_interest_text": "outside ownership or family ties with suppliers must be declared on the register",
            "rev_title": "Sales recognition directive",
            "rev_goods_text": "booked on goods dispatch and customer delivery",
            "rev_bh_text": "requires signed bill-and-hold letter from customer",
            "rev_adv_text": "requires signed advance-billing schedule",
            "rev_release_text": "billing-hold override without dispatch is forbidden unless under contract",
        }
        return ChartProfile(
            mode="foreign",
            convention=convention,
            accounts=accounts,
            code_to_name=dict(accounts),
            canonical_to_code=canonical_to_code,
            site_subaccounts={},
            code_to_canonicals=_invert_canonical_map(canonical_to_code, {}),
            ledger_acct_fmt="{code} {name}",
            tb_acct_fmt="{code} {name}",
            journal_map=journal_map,
            inventory_adj_journal=journal_map["Inventory"],
            date_format="%d.%m.%Y",
            currency_code="EUR",
            currency_symbol="€",
            ids=ids,
            policy_codes=policy_codes,
            policy_wording=policy_wording,
            control_profile=control,
            columns_mode=columns_norm,
            ledger_columns=cols,
            canonical_to_ledger_col=col_map,
        )

    if convention == "segmented_entity_dept":
        ee = f"{(seed % 80) + 10}"
        accounts = (
            (f"{ee}-200-10100", "Operating bank"),
            (f"{ee}-400-10200", "Payroll funding bank"),
            (f"{ee}-300-11100", "Customer trade receivables"),
            (f"{ee}-200-11500", "Prepaid insurance and rent"),
            (f"{ee}-300-12100", "Consumable stores - HQ"),
            (f"{ee}-310-12100", "Consumable stores - plant 1"),
            (f"{ee}-320-12100", "Consumable stores - plant 2"),
            (f"{ee}-330-12100", "Consumable stores - regional"),
            (f"{ee}-100-15000", "Land holdings"),
            (f"{ee}-100-15100", "Owned buildings"),
            (f"{ee}-100-15200", "Machinery and equipment"),
            (f"{ee}-100-15900", "Accumulated plant depreciation"),
            (f"{ee}-200-20100", "Vendor trade payables"),
            (f"{ee}-200-21100", "Accrued supplier costs"),
            (f"{ee}-200-21200", "Accrued debt interest"),
            (f"{ee}-200-21900", "Goods received not invoiced"),
            (f"{ee}-400-22100", "Payroll tax withholdings"),
            (f"{ee}-200-22200", "GST payable"),
            (f"{ee}-000-23100", "Unpaid shareholder dividends"),
            (f"{ee}-200-25100", "Facility principal - term loan"),
            (f"{ee}-200-25200", "Facility principal - revolving line"),
            (f"{ee}-000-30100", "Ordinary shares issued"),
            (f"{ee}-000-30200", "Share issue premium"),
            (f"{ee}-000-31000", "Accumulated earnings"),
            (f"{ee}-300-40100", "Net sales - hardware"),
            (f"{ee}-300-40200", "Sales income - commissioning"),
            (f"{ee}-300-50100", "Direct cost of goods"),
            (f"{ee}-310-50900", "Stock variance write-offs"),
            (f"{ee}-400-60100", "Employee compensation"),
            (f"{ee}-400-60200", "Employer superannuation and payroll levy"),
            (f"{ee}-100-61100", "Occupancy expense - HQ"),
            (f"{ee}-110-61100", "Occupancy expense - branch sites"),
            (f"{ee}-200-61200", "Insured premiums"),
            (f"{ee}-100-61300", "Council and real estate tax"),
            (f"{ee}-100-61400", "Site electricity and water"),
            (f"{ee}-410-62100", "Plant servicing and repairs"),
            (f"{ee}-420-62100", "Facility upkeep and repairs"),
            (f"{ee}-300-62200", "Logistics and carriage"),
            (f"{ee}-300-63100", "Domestic and field travel"),
            (f"{ee}-300-63200", "Business meals and entertaining"),
            (f"{ee}-000-63300", "Workplace supplies and admin"),
            (f"{ee}-200-63400", "External advisory and legal"),
            (f"{ee}-300-63500", "Campaigns and promotions"),
            (f"{ee}-000-63600", "Training and recruitment"),
            (f"{ee}-000-63700", "Telecommunications"),
            (f"{ee}-100-64100", "Monthly asset depreciation"),
            (f"{ee}-200-64900", "Bank transaction fees"),
            (f"{ee}-200-70100", "Treasury interest received"),
            (f"{ee}-200-71100", "Borrowing finance costs"),
        )
        canonical_to_code = {
            "CASH 001": f"{ee}-200-10100",
            "CASH 002": f"{ee}-400-10200",
            "AR 001": f"{ee}-300-11100",
            "INVENTORY 001": f"{ee}-300-12100",
            "LAND 001": f"{ee}-100-15000",
            "BUILDINGS 001": f"{ee}-100-15100",
            "FIXED ASSET 001": f"{ee}-100-15200",
            "ACCUM DEPR 001": f"{ee}-100-15900",
            "AP 001": f"{ee}-200-20100",
            "ACCRUED 001": f"{ee}-200-21100",
            "ACCRUED INTEREST 001": f"{ee}-200-21200",
            "WH PAYABLE 001": f"{ee}-400-22100",
            "SALES TAX 001": f"{ee}-200-22200",
            "DIVIDENDS PAYABLE 001": f"{ee}-000-23100",
            "LOAN 001": f"{ee}-200-25100",
            "LOAN 002": f"{ee}-200-25200",
            "SHARE CAPITAL 001": f"{ee}-000-30100",
            "SHARE PREMIUM 001": f"{ee}-000-30200",
            "CAPITAL 001": f"{ee}-000-31000",
            "SERVICE REVENUE 001": f"{ee}-300-40100",
            "SERVICE REVENUE 002": f"{ee}-300-40200",
            "COGS 001": f"{ee}-300-50100",
            "INVENTORY ADJ 001": f"{ee}-310-50900",
            "WAGES 001": f"{ee}-400-60100",
            "PAYROLL TAX 001": f"{ee}-400-60200",
            "RENT 001": f"{ee}-100-61100",
            "INSURANCE 001": f"{ee}-200-61200",
            "PROPERTY TAX 001": f"{ee}-100-61300",
            "UTILITIES 001": f"{ee}-100-61400",
            "REPAIRS 001": f"{ee}-410-62100",
            "FREIGHT 001": f"{ee}-300-62200",
            "TRAVEL 001": f"{ee}-300-63100",
            "MEALS 001": f"{ee}-300-63200",
            "OFFICE 001": f"{ee}-000-63300",
            "PROF FEES 001": f"{ee}-200-63400",
            "MARKETING 001": f"{ee}-300-63500",
            "DEPR EXPENSE 001": f"{ee}-100-64100",
            "BANK FEES 001": f"{ee}-200-64900",
            "INTEREST 001": f"{ee}-200-70100",
            "INTEREST EXPENSE 001": f"{ee}-200-71100",
        }
        site_subaccounts = {
            ("INVENTORY 001", 1): f"{ee}-310-12100",
            ("INVENTORY 001", 2): f"{ee}-320-12100",
            ("INVENTORY 001", 3): f"{ee}-330-12100",
            ("RENT 001", 1): f"{ee}-110-61100",
            ("RENT 001", 2): f"{ee}-110-61100",
            ("RENT 001", 3): f"{ee}-110-61100",
            ("REPAIRS 001", 1): f"{ee}-420-62100",
            ("REPAIRS 001", 3): f"{ee}-420-62100",
        }
        journal_map = {
            "Accounts Payable": "Purchase Invoices",
            "Cash Disbursements": "Supplier Payments",
            "Cash Receipts": "Collections",
            "Expense Claims": "Employee Reimbursements",
            "General": "Journal Entries",
            "Inventory": "Warehouse Shipments",
            "Payroll": "Wages Journal",
            "Property": "Capital Assets",
            "Sales": "Order Billing",
            "Treasury": "Treasury Desk",
            "Bank": "Bank Statements",
        }
        ids = IdStyle(
            entry_prefix="DOC",
            entry_sep=".",
            entry_width=7,
            line_prefix="ROW",
            line_sep=".",
            line_width=8,
            person_prefix="HR",
            person_sep=".",
            person_width=5,
            emp_no_prefix="",
            emp_no_digits=7,
            bank_style="ba_seg",
            reg_prefix="ACN",
            reg_ext_prefix="ABN",
            supplier_prefix="SUP.",
            customer_prefix="CUS.",
            site_prefix="FAC-",
            parcel_prefix="TRCT-",
            lease_prefix="AGR-",
            term_loan_id="FAC-TL1",
            rcf_id="FAC-RC1",
            prop_purchase_id="DEED-01",
            board_res_prefix="MIN-",
            cap_event_prefix="CAP-",
            ins_policy_prefix="COV-",
            org_doc_no="CHARTER-01",
            item_prefix="MAT-",
            sales_inv_prefix="ARINV-",
            credit_note_prefix="ARCN-",
            delivery_note_prefix="SHIP-",
            receipt_prefix="CRCP-",
            expense_claim_prefix="EXR-",
            wire_prefix="EFT-",
            payref_prefix="BATCH",
            payref_sep="-",
            payslip_prefix="PAY",
            payslip_sep="-",
            po_prefix="REQ-",
            so_prefix="SORD-",
            cpo_prefix="BPO-",
            jv_prefix="JRN-",
            sc_prefix="CYCL-",
            rev_prefix="CANC-",
            fa_prefix="EQP-",
            sn_prefix="TAG-",
            bank_stmt_prefix="BNK-",
            transfer_prefix="FND-",
            meeting_board_prefix="DIR-",
            meeting_mgmt_prefix="OPS-",
        )
        control = {
            "name": "lax_au",
            "limit_mult": 1.5,
            "expense_second_approval": 750.0,
            "expense_receipt_from": 65.0,
            "payment_run_days": ("Monday", "Wednesday", "Friday"),
            "payment_weekdays": (0, 2, 4),
            "standing_delegations": 12,
            "standard_terms_days": 20,
            "terms_pool": (10, 20, 30, 45),
        }
        policy_codes = {"doa": "SOP-A1", "exp": "SOP-E2", "pay": "SOP-P3", "proc": "SOP-S4", "rev": "SOP-R5"}
        policy_wording = {
            "doa_title": "Delegated expenditure authority SOP",
            "doa_basis": "role-based approval ceilings in authority_matrix",
            "doa_journals": "workflow approval mandatory except under an active written delegation",
            "doa_close": "controller delegates period-end close approvals to GL accountants",
            "exp_title": "Staff expense reimbursement SOP",
            "exp_second_label": "Second approval at",
            "exp_receipt_label": "Receipt required at",
            "exp_allowance_label": "Per diem",
            "exp_allowance_text": "per diem rate per corporate travel schedule; no receipt required",
            "exp_reimb_text": "credited to staff payroll bank account on record",
            "pay_title": "Electronic disbursements and banking SOP",
            "pay_bank_text": "verified supplier bank change form keyed by vendor master team",
            "pay_run_label": "Payment runs",
            "pay_terms_label": "Payment terms",
            "pay_payroll_text": "signed employee payroll bank amendment",
            "pay_dup_text": "ERP blocks duplicate bills unless explicitly overridden with documented reason",
            "proc_title": "Supplier onboarding and purchasing SOP",
            "proc_match_text": "three-way verification of requisition, receipt, and invoice",
            "proc_onboard_text": "business request vetted and activated by procurement",
            "proc_interest_text": "all outside supplier interests must be registered on disclosures",
            "rev_title": "Order billing and cutoff SOP",
            "rev_goods_text": "recognized on shipment confirmation",
            "rev_bh_text": "requires executed customer bill-and-hold instruction",
            "rev_adv_text": "requires executed advance-billing contract",
            "rev_release_text": "releasing billing hold prior to shipment is barred without contract",
        }
        return ChartProfile(
            mode="foreign",
            convention=convention,
            accounts=accounts,
            code_to_name=dict(accounts),
            canonical_to_code=canonical_to_code,
            site_subaccounts=site_subaccounts,
            code_to_canonicals=_invert_canonical_map(canonical_to_code, site_subaccounts),
            ledger_acct_fmt="{code} {name}",
            tb_acct_fmt="{code} {name}",
            journal_map=journal_map,
            inventory_adj_journal="Warehouse Adjustments",  # 12th journal!
            date_format="%Y/%m/%d",
            currency_code="AUD",
            currency_symbol="A$",
            ids=ids,
            policy_codes=policy_codes,
            policy_wording=policy_wording,
            control_profile=control,
            columns_mode=columns_norm,
            ledger_columns=cols,
            canonical_to_ledger_col=col_map,
        )

    # Convention 4: uk_mnemonic_compact (37 accounts, UK mnemonic codes & vocabulary, 10 journals)
    accounts = (
        ("BNK-OP", "Current bank account"),
        ("BNK-PY", "Wages clearing bank"),
        ("DBT-CT", "Debtors control"),
        ("STK-OH", "Stock on hand"),
        ("LND-FH", "Freehold land"),
        ("BLD-CM", "Commercial premises"),
        ("PLT-MC", "Plant and machinery"),
        ("DEP-AC", "Accumulated asset depreciation"),
        ("CRD-CT", "Creditors control"),
        ("ACC-PR", "Accrued purchases"),
        ("ACC-IN", "Accrued finance charges"),
        ("PYE-CT", "PAYE and national insurance"),
        ("VAT-OT", "Output VAT control"),
        ("DIV-PY", "Proposed dividends"),
        ("LON-TM", "Term borrowings"),
        ("LON-RC", "Credit facility drawings"),
        ("EQ-SHC", "Ordinary shares"),
        ("EQ-SHP", "Share premium reserve"),
        ("EQ-RET", "Retained profits"),
        ("TRN-SL", "Turnover"),
        ("COS-DR", "Direct cost of sales"),
        ("STK-VR", "Stock variance"),
        ("STF-CS", "Staff costs"),
        ("STF-NI", "Employer payroll levy"),
        ("DEP-CH", "Depreciation charge"),
        ("PRM-RN", "Premises rent"),
        ("PRM-IN", "Commercial insurance"),
        ("PRM-RT", "Business rates and real estate tax"),
        ("MNT-RP", "Plant maintenance"),
        ("LOG-CG", "Carriage and haulage"),
        ("TRV-SB", "Travel and subsistence"),
        ("ADM-GN", "General office and utilities"),
        ("PRO-LG", "Legal and professional advisers"),
        ("MKT-PR", "Sales promotion"),
        ("BNK-TF", "Bank tariffs"),
        ("FIN-IN", "Deposit interest receivable"),
        ("FIN-CS", "Finance costs"),
    )
    canonical_to_code = {
        "CASH 001": "BNK-OP",
        "CASH 002": "BNK-PY",
        "AR 001": "DBT-CT",
        "INVENTORY 001": "STK-OH",
        "LAND 001": "LND-FH",
        "BUILDINGS 001": "BLD-CM",
        "FIXED ASSET 001": "PLT-MC",
        "ACCUM DEPR 001": "DEP-AC",
        "AP 001": "CRD-CT",
        "ACCRUED 001": "ACC-PR",
        "ACCRUED INTEREST 001": "ACC-IN",
        "WH PAYABLE 001": "PYE-CT",
        "SALES TAX 001": "VAT-OT",
        "DIVIDENDS PAYABLE 001": "DIV-PY",
        "LOAN 001": "LON-TM",
        "LOAN 002": "LON-RC",
        "SHARE CAPITAL 001": "EQ-SHC",
        "SHARE PREMIUM 001": "EQ-SHP",
        "CAPITAL 001": "EQ-RET",
        "SERVICE REVENUE 001": "TRN-SL",
        "SERVICE REVENUE 002": "TRN-SL",  # Collapsed into single Turnover account
        "COGS 001": "COS-DR",
        "INVENTORY ADJ 001": "STK-VR",
        "WAGES 001": "STF-CS",
        "PAYROLL TAX 001": "STF-NI",
        "DEPR EXPENSE 001": "DEP-CH",
        "RENT 001": "PRM-RN",
        "INSURANCE 001": "PRM-IN",
        "PROPERTY TAX 001": "PRM-RT",
        "REPAIRS 001": "MNT-RP",
        "FREIGHT 001": "LOG-CG",
        "TRAVEL 001": "TRV-SB",
        "MEALS 001": "TRV-SB",  # Collapsed into Travel and subsistence
        "OFFICE 001": "ADM-GN",
        "UTILITIES 001": "ADM-GN",  # Collapsed into General office and utilities
        "PROF FEES 001": "PRO-LG",
        "MARKETING 001": "MKT-PR",
        "BANK FEES 001": "BNK-TF",
        "INTEREST 001": "FIN-IN",
        "INTEREST EXPENSE 001": "FIN-CS",
    }
    journal_map = {
        "Accounts Payable": "Purchase Ledger",
        "Cash Disbursements": "Payments",
        "Cash Receipts": "Receipts",
        "Expense Claims": "Staff Claims",
        "General": "Nominal",
        "Inventory": "Stock",
        "Payroll": "Payroll Journal",
        "Property": "Fixed Assets",
        "Sales": "Sales Ledger",
        "Treasury": "Bank Book",
        "Bank": "Bank Book",  # Consolidated into 10 UK journals
    }
    ids = IdStyle(
        entry_prefix="NL",
        entry_sep="_",
        entry_width=6,
        line_prefix="NLN",
        line_sep="_",
        line_width=8,
        person_prefix="STF",
        person_sep="_",
        person_width=5,
        emp_no_prefix="UK",
        emp_no_digits=5,
        bank_style="iban_gb",
        reg_prefix="CRN",
        reg_ext_prefix="CRX",
        supplier_prefix="CRED_",
        customer_prefix="DEBT_",
        site_prefix="DEPOT_",
        parcel_prefix="TITLE_",
        lease_prefix="TEN_",
        term_loan_id="LOAN_A",
        rcf_id="RCF_A",
        prop_purchase_id="COMP_01",
        board_res_prefix="BRD_",
        cap_event_prefix="DIST_",
        ins_policy_prefix="UND_",
        org_doc_no="GOVDOC_01",
        item_prefix="ITM_",
        sales_inv_prefix="SLI_",
        credit_note_prefix="CRN_",
        delivery_note_prefix="GDN_",
        receipt_prefix="CRT_",
        expense_claim_prefix="CLM_",
        wire_prefix="CHAPS_",
        payref_prefix="BACS",
        payref_sep="_",
        payslip_prefix="SLIP",
        payslip_sep="_",
        po_prefix="PORD_",
        so_prefix="SORD_",
        cpo_prefix="CPO_",
        jv_prefix="NJV_",
        sc_prefix="STK_",
        rev_prefix="REVJ_",
        fa_prefix="FXA_",
        sn_prefix="SRN_",
        bank_stmt_prefix="BKS_",
        transfer_prefix="PFN_",
        meeting_board_prefix="BMTG_",
        meeting_mgmt_prefix="MMTG_",
    )
    control = {
        "name": "strict_uk",
        "limit_mult": 0.9,
        "expense_second_approval": 350.0,
        "expense_receipt_from": 40.0,
        "payment_run_days": ("Tuesday", "Friday"),
        "payment_weekdays": (1, 4),
        "standing_delegations": 7,
        "standard_terms_days": 28,
        "terms_pool": (14, 28, 30, 45),
    }
    policy_codes = {"doa": "CP-001", "exp": "CP-002", "pay": "CP-003", "proc": "CP-004", "rev": "CP-005"}
    policy_wording = {
        "doa_title": "Authorisation limits policy",
        "doa_basis": "spending limits by role per authority_matrix",
        "doa_journals": "nominal journals approved inside workflow unless written delegation is active",
        "doa_close": "financial controller delegates close journal authorisation to ledger accountants",
        "exp_title": "Staff expenses and subsistence policy",
        "exp_second_label": "Second approval above",
        "exp_receipt_label": "Receipt required from",
        "exp_allowance_label": "Daily allowance",
        "exp_allowance_text": "daily allowance under subsistence guide without receipt",
        "exp_reimb_text": "paid to employee payroll account unless amended",
        "pay_title": "BACS and supplier banking policy",
        "pay_bank_text": "written creditor bank notice keyed by ledger maintenance",
        "pay_run_label": "Payment schedule",
        "pay_terms_label": "Standard settlement terms",
        "pay_payroll_text": "signed employee instruction held by payroll",
        "pay_dup_text": "purchase ledger blocks duplicate invoices unless overridden with reason",
        "proc_title": "Creditor onboarding and purchasing policy",
        "proc_match_text": "purchase order, goods delivery note, and creditor invoice matched",
        "proc_onboard_text": "requested by operations and set up by supplier master control",
        "proc_interest_text": "staff must register any outside interest in a creditor on disclosures",
        "rev_title": "Turnover recognition policy",
        "rev_goods_text": "recognised on dispatch of goods",
        "rev_bh_text": "only under signed customer bill-and-hold terms",
        "rev_adv_text": "only under signed advance-billing schedule",
        "rev_release_text": "release of billing hold without dispatch prohibited absent contract",
    }
    return ChartProfile(
        mode="foreign",
        convention=convention,
        accounts=accounts,
        code_to_name=dict(accounts),
        canonical_to_code=canonical_to_code,
        site_subaccounts={},
        code_to_canonicals=_invert_canonical_map(canonical_to_code, {}),
        ledger_acct_fmt="{code}: {name}",
        tb_acct_fmt="{code} {name}",
        journal_map=journal_map,
        inventory_adj_journal=journal_map["Inventory"],
        date_format="%d/%m/%Y",
        currency_code="GBP",
        currency_symbol="£",
        ids=ids,
        policy_codes=policy_codes,
        policy_wording=policy_wording,
        control_profile=control,
        columns_mode=columns_norm,
        ledger_columns=cols,
        canonical_to_ledger_col=col_map,
    )
