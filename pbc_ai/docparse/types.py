"""Core typed records and field-normalization helpers for Cortea PBC document parsers.

Overview:
    Defines immutable dataclasses for every structured Cortea PBC document type
    together with deterministic normalizers for people (`PersonRef`), monetary
    amounts (`Decimal`), calendar dates (`date`), timestamps (`datetime`),
    account identifiers (`str`), and empty/placeholder markers.

Use Cases:
    - Providing strongly typed, zero-LLM document records to downstream fact
      extraction (`facts.py`), forensic signal analysis (`signals.py`), and
      accusation gating.
    - Guaranteeing no raw values are guessed or silently dropped via explicit
      `parse_status` (`full` | `partial` | `failed`) and `unparsed_fragments`.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

EMPTY_VALUE_MARKERS: frozenset[str] = frozenset(
    {
        "",
        "-",
        "--",
        "—",
        "none",
        "none recorded",
        "n/a",
        "na",
        "null",
        "unknown",
    }
)

_PERSON_ID_RE = re.compile(r"\b(p-\d{4,6})\b", re.IGNORECASE)
_ACCOUNT_RE = re.compile(r"\b(ACCT-[A-Za-z0-9\-]{6,})\b", re.IGNORECASE)
_ENTITY_ID_PAREN_RE = re.compile(r"^(.+?)\s*\(([a-z]+-\d+)\)\s*$", re.IGNORECASE)
_PAREN_CONTENT_RE = re.compile(r"\s*\(([^)]*)\)\s*")
_CURRENCY_PREFIX_RE = re.compile(r"^(USD|EUR|GBP|CAD|AUD|CHF|\$|€|£)\s*", re.IGNORECASE)
_DECIMAL_TOKEN_RE = re.compile(r"^-?\d[\d,]*(?:\.\d+)?$")

_DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%Y/%m/%d",
)

_DATETIME_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
)


def clean_text(value: Any) -> str:
    """Collapse internal whitespace and strip leading/trailing spaces."""
    return re.sub(r"\s+", " ", str(value or "")).strip()


def is_empty_marker(value: Any) -> bool:
    """Return True if a field value is blank or a standard placeholder like 'None recorded' or '-'."""
    return clean_text(value).lower() in EMPTY_VALUE_MARKERS


def optional_str(value: Any) -> str | None:
    """Return cleaned string or None if blank/placeholder."""
    cleaned = clean_text(value)
    return None if cleaned.lower() in EMPTY_VALUE_MARKERS else cleaned


def parse_bool_yes_no(value: Any) -> bool | None:
    """Parse 'yes'/'no' (or prefix like 'yes - ask for page 2') into a boolean."""
    cleaned = clean_text(value).lower()
    if not cleaned or cleaned in EMPTY_VALUE_MARKERS:
        return None
    if cleaned == "yes" or cleaned.startswith("yes ") or cleaned.startswith("yes-"):
        return True
    if cleaned == "no" or cleaned.startswith("no ") or cleaned.startswith("no-"):
        return False
    return None


def parse_int(value: Any) -> int | None:
    """Parse an integer string (commas allowed) without guessing."""
    cleaned = optional_str(value)
    if cleaned is None:
        return None
    compact = cleaned.replace(",", "")
    if re.fullmatch(r"-?\d+", compact):
        return int(compact)
    return None


def parse_decimal(value: Any) -> Decimal | None:
    """Parse a monetary or numeric string into Decimal, stripping currency prefixes and commas."""
    cleaned = optional_str(value)
    if cleaned is None:
        return None
    stripped = _CURRENCY_PREFIX_RE.sub("", cleaned).strip()
    if not _DECIMAL_TOKEN_RE.match(stripped):
        return None
    try:
        return Decimal(stripped.replace(",", ""))
    except InvalidOperation:
        return None


def parse_currency_and_decimal(value: Any) -> tuple[str | None, Decimal | None]:
    """Parse a monetary string like 'USD 12,229.04' into (currency_code, Decimal)."""
    cleaned = optional_str(value)
    if cleaned is None:
        return None, None
    currency: str | None = None
    m = _CURRENCY_PREFIX_RE.match(cleaned)
    if m:
        raw_cur = m.group(1).upper()
        currency = {"$": "USD", "€": "EUR", "£": "GBP"}.get(raw_cur, raw_cur)
        cleaned = cleaned[m.end() :].strip()
    return currency, parse_decimal(cleaned)


def parse_date(value: Any) -> date | None:
    """Parse ISO, US slash, or prose month dates into a calendar `date`."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    cleaned = optional_str(value)
    if cleaned is None:
        return None
    # Handle leading ISO date inside a timestamp like '2025-01-22 10:40'
    iso_m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:\s+\d{2}:\d{2}(?::\d{2})?)?$", cleaned)
    if iso_m:
        try:
            return date.fromisoformat(iso_m.group(1))
        except ValueError:
            return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def parse_datetime(value: Any) -> datetime | None:
    """Parse a timestamp string into `datetime` (returns None if date-only or unparseable)."""
    if isinstance(value, datetime):
        return value
    cleaned = optional_str(value)
    if cleaned is None:
        return None
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def parse_account(value: Any) -> str | None:
    """Extract and normalize a bank account identifier as a string."""
    cleaned = optional_str(value)
    if cleaned is None:
        return None
    m = _ACCOUNT_RE.search(cleaned)
    if m:
        return m.group(1).upper()
    return cleaned


def parse_entity_with_id(value: Any) -> tuple[str | None, str | None]:
    """Split 'Company Name (supplier-00023)' into (entity_name, entity_id)."""
    cleaned = optional_str(value)
    if cleaned is None:
        return None, None
    m = _ENTITY_ID_PAREN_RE.match(cleaned)
    if m:
        return m.group(1).strip(), m.group(2).strip().lower()
    return cleaned, None


@dataclass(frozen=True)
class PersonRef:
    """Normalized reference to a person extracted from a PBC document."""

    name: str
    person_id: str | None = None
    employee_id: str | None = None
    raw: str = ""

    def normalized_key(self) -> str:
        """Return a stable lowercase identity key preferring person_id over full name."""
        if self.person_id:
            return self.person_id.lower()
        return clean_text(self.name).lower()

    def matches(self, other: PersonRef) -> bool:
        """Return True if two PersonRef instances refer to the same person without surname-only guessing."""
        if self.person_id and other.person_id:
            return self.person_id.lower() == other.person_id.lower()
        if self.employee_id and other.employee_id:
            return self.employee_id.strip() == other.employee_id.strip()
        n1 = clean_text(self.name).lower()
        n2 = clean_text(other.name).lower()
        return bool(n1 and n2 and len(n1.split()) >= 2 and n1 == n2)


def parse_person(
    raw: Any,
    *,
    person_id: str | None = None,
    employee_id: str | None = None,
) -> PersonRef | None:
    """Normalize a person field like 'Full Name (p-00019)' into `PersonRef`."""
    cleaned = optional_str(raw)
    pid = optional_str(person_id)
    emp_id = optional_str(employee_id)

    if cleaned is None and pid is None:
        return None

    extracted_pid = pid
    name = cleaned or ""
    if cleaned:
        m_pid = _PERSON_ID_RE.search(cleaned)
        if m_pid and not extracted_pid:
            extracted_pid = m_pid.group(1).lower()
        # Strip parenthetical person/employee IDs from display name
        name = clean_text(_PAREN_CONTENT_RE.sub(" ", cleaned))

    if extracted_pid:
        extracted_pid = extracted_pid.lower()

    if not name and extracted_pid:
        name = extracted_pid
    if not name or is_empty_marker(name):
        return None
    return PersonRef(name=name, person_id=extracted_pid, employee_id=emp_id, raw=cleaned or name)


# ---------------------------------------------------------------------------
# Generic line / sub-record dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChangeEvent:
    """Single row from an `entry_change_history` table."""

    changed_at: datetime | None
    changed_at_raw: str
    changed_by: PersonRef | None
    record: str | None
    record_type: str | None
    field_name: str | None
    old_value: str | None
    new_value: str | None


@dataclass(frozen=True)
class HrAction:
    """Single row from an HR actions table (personnel file or change history)."""

    action: str
    effective_on: date | None
    amount: Decimal | None
    approved_by: PersonRef | None = None
    reference: str | None = None


@dataclass(frozen=True)
class BankStatementLine:
    """Single transaction row from a `bank_statement` CSV."""

    tx_date: date | None
    journal_entry: str | None
    description: str | None
    paid_out: Decimal | None
    paid_in: Decimal | None
    balance: Decimal | None
    counterparty: str | None
    account: str | None


@dataclass(frozen=True)
class JournalLine:
    """Single debit/credit posting line from a `journal_voucher` CSV."""

    account: str
    debit: Decimal | None
    credit: Decimal | None


@dataclass(frozen=True)
class VendorBankChange:
    """Single bank-change notice row from a `vendor_change_history` CSV."""

    effective_on: date | None
    new_remittance_account: str | None
    reason_given: str | None


@dataclass(frozen=True)
class ExpenseClaimSummaryRow:
    """Single row from an `expense_claims_list` CSV."""

    claim_id: str | None
    submitted_on: date | None
    amount: Decimal | None
    approved_by: PersonRef | None
    reimbursed_on: date | None
    journal_entry: str | None


@dataclass(frozen=True)
class BonusPlanRow:
    """Single row from a `bonus_plan_statement` CSV."""

    plan: str | None
    period: str | None
    target: Decimal | None
    booked: Decimal | None
    payout: Decimal | None
    paid_in: str | None


@dataclass(frozen=True)
class DispatchLine:
    """Single shipment row from a `dispatch_record` CSV."""

    delivery_note: str | None
    shipped_on: date | None
    carrier: str | None
    site: str | None
    journal_entry: str | None


@dataclass(frozen=True)
class IncentivePeriodRow:
    """Single period summary row from an `incentive_statement` CSV."""

    period: str | None
    prior_year_booked: Decimal | None
    target: Decimal | None
    booked: Decimal | None
    payout: Decimal | None
    paid_in: str | None
    credited_after_period: Decimal | None
    clawback_due: Decimal | None
    clawback_period: str | None


@dataclass(frozen=True)
class CreditedInvoiceRow:
    """Single post-period credit note row from an `incentive_statement` CSV."""

    period: str | None
    invoice: str | None
    net_amount: Decimal | None
    credit_note_journal: str | None
    credited_on: date | None


@dataclass(frozen=True)
class CorrespondenceMessage:
    """Single archived email message from an `entry_correspondence` HTML."""

    sender: PersonRef | None
    sent_at: datetime | None
    sent_at_raw: str
    recipients: tuple[PersonRef, ...]
    subject: str
    body: str


@dataclass(frozen=True)
class RegistryOwner:
    """Shareholder / member / partner entry in a `registry_extract`."""

    name: PersonRef
    holding: str | None
    holding_percent: Decimal | None
    since: date | None


@dataclass(frozen=True)
class RegistryOfficer:
    """Director / manager / officer entry in a `registry_extract`."""

    name: PersonRef
    role: str | None
    appointed_on: date | None


@dataclass(frozen=True)
class ClaimLine:
    """Line item in an expense `claim_form`."""

    line_no: int | None
    category: str | None
    merchant: str | None
    expense_date: date | None
    claimed: Decimal | None
    note: str | None


@dataclass(frozen=True)
class HouseholdContact:
    """Emergency/household contact row in a `personnel_file`."""

    contact: PersonRef
    relationship: str | None
    address: str | None


@dataclass(frozen=True)
class ReceiptLine:
    """Line item in an `expense_receipt`."""

    description: str
    amount: Decimal | None


@dataclass(frozen=True)
class ContractSummary:
    """Row from the summary table of a customer or supplier contract file."""

    reference: str | None
    contract_type: str | None
    signed_on: date | None
    term_start: date | None
    term_end: date | None
    contract_value: Decimal | None


@dataclass(frozen=True)
class ContractClauseBlock:
    """Detailed clause section from a customer or supplier contract file."""

    heading: str
    clauses: dict[str, str]
    signers: dict[str, PersonRef]


@dataclass(frozen=True)
class LaterAdjustment:
    """Later adjustment table row on an `ap_voucher`."""

    description: str | None
    journal_entry: str | None
    posted_on: date | None
    amount: Decimal | None


@dataclass(frozen=True)
class StoresLogEntry:
    """Stores log row on a `goods_receipt`."""

    entry_id: str | None
    logged_by: PersonRef | None
    bay: str | None
    carrier: str | None
    site: str | None


@dataclass(frozen=True)
class GoodsItemLine:
    """Item logged by stores on a `goods_receipt`."""

    item: str | None
    description: str | None
    quantity: str | None


@dataclass(frozen=True)
class OrderLineItem:
    """Line item on purchase orders, supplier invoices, customer invoices, or sales orders."""

    item: str | None
    description: str | None
    quantity: str | None
    unit_price: Decimal | None
    amount: Decimal | None


@dataclass(frozen=True)
class AssetItemRow:
    """Row from an `asset_record` fixed asset register table."""

    asset: str | None
    cost: Decimal | None
    in_service: date | None
    life_months: int | None
    serial: str | None


@dataclass(frozen=True)
class StockCountLine:
    """Row from a `stock_count_sheet` table."""

    item: str | None
    description: str | None
    book_quantity: Decimal | None
    counted_quantity: Decimal | None
    unit_cost: Decimal | None
    variance: Decimal | None


@dataclass(frozen=True)
class StockMovementLine:
    """Row from a `stock_movements` CSV."""

    tx_date: date | None
    movement: str | None
    site: str | None
    item: str | None
    quantity: Decimal | None
    document: str | None
    journal_entry: str | None


# ---------------------------------------------------------------------------
# Document-level typed records (one per document type)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EntryChangeHistory:
    """Parsed `entry_change_history` CSV document."""

    journal_entry: str | None
    records: tuple[str, ...]
    further_changes: bool | None
    supplier_onboarded_on: date | None
    supplier_onboarded_by: PersonRef | None
    changes: tuple[ChangeEvent, ...]
    hr_actions: tuple[HrAction, ...]


@dataclass(frozen=True)
class BankStatement:
    """Parsed `bank_statement` CSV document."""

    bank_name: str | None
    period: str | None
    account: str | None
    period_from: date | None
    period_to: date | None
    filter_expr: str | None
    items_shown: str | None
    opening_balance: Decimal | None
    lines: tuple[BankStatementLine, ...]


@dataclass(frozen=True)
class JournalVoucher:
    """Parsed `journal_voucher` CSV document."""

    voucher: str | None
    posting_date: date | None
    journal_entry: str | None
    journal_type: str | None
    purpose: str | None
    reason: str | None
    prepared_by: PersonRef | None
    approved_by: PersonRef | None
    approval_route: str | None
    approval_recorded_by: PersonRef | None
    reverses_entry: str | None
    lines: tuple[JournalLine, ...]
    total_debit: Decimal | None
    total_credit: Decimal | None


@dataclass(frozen=True)
class VendorMaster:
    """Parsed `vendor_master` CSV document."""

    supplier_id: str | None
    name: str | None
    remittance_account: str | None
    category: str | None
    registry_no: str | None
    registered_address: str | None
    invoicing_address: str | None
    onboarded_on: date | None
    terms_days: int | None
    delivery_terms: str | None


@dataclass(frozen=True)
class VendorChangeHistory:
    """Parsed `vendor_change_history` CSV document."""

    supplier_id: str | None
    supplier_name: str | None
    onboarded_on: date | None
    changes: tuple[VendorBankChange, ...]


@dataclass(frozen=True)
class CustomerMaster:
    """Parsed `customer_master` CSV document."""

    customer_id: str | None
    name: str | None
    bank_account: str | None
    terms_days: int | None
    registry_no: str | None
    registered_address: str | None
    billing_address: str | None
    delivery_terms: str | None
    account_rep: PersonRef | None


@dataclass(frozen=True)
class ExpenseClaimsList:
    """Parsed `expense_claims_list` CSV document."""

    employee: PersonRef | None
    page: int | None
    further_pages: bool | None
    claims: tuple[ExpenseClaimSummaryRow, ...]


@dataclass(frozen=True)
class BonusPlanStatement:
    """Parsed `bonus_plan_statement` CSV document."""

    employee: PersonRef | None
    title: str | None
    department: str | None
    rows: tuple[BonusPlanRow, ...]


@dataclass(frozen=True)
class DispatchRecord:
    """Parsed `dispatch_record` CSV document."""

    sales_order: str | None
    customer_invoice: str | None
    order_type: str | None
    shipments: tuple[DispatchLine, ...]


@dataclass(frozen=True)
class IncentiveStatement:
    """Parsed `incentive_statement` CSV document."""

    employee: PersonRef | None
    title: str | None
    department: str | None
    periods: tuple[IncentivePeriodRow, ...]
    credited_invoices: tuple[CreditedInvoiceRow, ...]


@dataclass(frozen=True)
class EntryCorrespondence:
    """Parsed `entry_correspondence` HTML document."""

    journal_entry: str | None
    mail_archive_search: tuple[str, ...]
    messages_found: int | None
    further_messages: bool | None
    messages: tuple[CorrespondenceMessage, ...]


@dataclass(frozen=True)
class PayeeSetup:
    """Parsed `payee_setup` HTML document."""

    account: str | None
    payee_name: str | None
    address: str | None
    set_up_from: str | None
    first_paid_on: date | None
    first_payment: str | None
    entered_by: PersonRef | None


@dataclass(frozen=True)
class AccountHolder:
    """Parsed `account_holder` HTML document."""

    account: str | None
    holder_name: str | None
    holder_person: PersonRef | None
    holder_address: str | None
    bank: str | None


@dataclass(frozen=True)
class RegistryExtract:
    """Parsed `registry_extract` HTML or PDF document."""

    registrar: str | None
    registration_number: str | None
    entity: str | None
    legal_form: str | None
    jurisdiction: str | None
    incorporated_on: date | None
    status: str | None
    registered_address: str | None
    owners: tuple[RegistryOwner, ...]
    officers: tuple[RegistryOfficer, ...]


@dataclass(frozen=True)
class ApprovalRecord:
    """Parsed `approval_record` HTML document."""

    journal_entry: str | None
    decided_on: date | None
    approved_by: PersonRef | None
    items_shown: tuple[str, ...]


@dataclass(frozen=True)
class ClaimForm:
    """Parsed `claim_form` HTML document."""

    claim_id: str | None
    submitted_on: date | None
    claimant: PersonRef | None
    department: str | None
    approved_by: PersonRef | None
    reimbursed_on: date | None
    reimbursed_to_account: str | None
    later_adjustments: str | None
    lines: tuple[ClaimLine, ...]
    total_claimed: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class PersonnelFile:
    """Parsed `personnel_file` HTML document."""

    employee: PersonRef | None
    title: str | None
    department: str | None
    role: str | None
    site: str | None
    manager: PersonRef | None
    hire_date: date | None
    leave_date: date | None
    approval_limit: Decimal | None
    home_address: str | None
    payroll_account: str | None
    expense_reimbursement_account: str | None
    monthly_gross_pay: Decimal | None
    contacts: tuple[HouseholdContact, ...]
    hr_actions: tuple[HrAction, ...]


@dataclass(frozen=True)
class ExpenseReceipt:
    """Parsed `expense_receipt` HTML or PDF document."""

    merchant_name: str | None
    merchant_address: str | None
    receipt_no: str | None
    receipt_date: date | None
    paid_by: str | None
    lines: tuple[ReceiptLine, ...]
    tax: Decimal | None
    total: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class ContractFile:
    """Parsed customer `contract_file` or `supplier_contract_file` HTML/PDF document."""

    party_kind: Literal["customer", "supplier"]
    party_id: str | None
    company_name: str | None
    counterparty_name: str | None
    contracts: tuple[ContractSummary, ...]
    clause_blocks: tuple[ContractClauseBlock, ...]


@dataclass(frozen=True)
class WireInstruction:
    """Parsed `wire_instruction` HTML or PDF document."""

    wire_reference: str | None
    value_date: date | None
    amount: Decimal | None
    currency: str | None
    bank_to: str | None
    journal_entry: str | None
    voucher: str | None
    debit_account: str | None
    beneficiary_name: str | None
    beneficiary_account: str | None
    beneficiary_bank: str | None
    purpose: str | None
    prepared_by: PersonRef | None
    approved_by: PersonRef | None


@dataclass(frozen=True)
class ApVoucher:
    """Parsed `ap_voucher` HTML document."""

    journal_entry: str | None
    invoice_date: date | None
    supplier_name: str | None
    supplier_id: str | None
    supplier_invoice: str | None
    purchase_order: str | None
    invoice_amount: Decimal | None
    duplicate_check_result: str | None
    duplicate_check_overridden_by: PersonRef | None
    later_adjustments: tuple[LaterAdjustment, ...]


@dataclass(frozen=True)
class GoodsReceipt:
    """Parsed `goods_receipt` HTML document."""

    purchase_order: str | None
    accepted_on: date | None
    supplier_name: str | None
    category: str | None
    accepted_by: PersonRef | None
    stores_logs: tuple[StoresLogEntry, ...]
    items_logged: tuple[GoodsItemLine, ...]


@dataclass(frozen=True)
class PaymentConfirmation:
    """Parsed `payment_confirmation` HTML or PDF document."""

    bank_name: str | None
    amount_debited: Decimal | None
    currency: str | None
    reference: str | None
    value_date: date | None
    account_holder: str | None
    debited_account: str | None
    beneficiary_name: str | None
    beneficiary_account: str | None
    beneficiary_bank: str | None


@dataclass(frozen=True)
class PaymentInstruction:
    """Parsed `payment_instruction` HTML document."""

    payment_reference: str | None
    payment_date: date | None
    journal_entry: str | None
    payment_run: str | None
    supplier_name: str | None
    supplier_id: str | None
    supplier_invoice: str | None
    purchase_order: str | None
    beneficiary_account: str | None
    account_keyed_manually_by: PersonRef | None
    amount: Decimal | None


@dataclass(frozen=True)
class PurchaseOrder:
    """Parsed `purchase_order` HTML or PDF document."""

    po_number: str | None
    order_date: date | None
    supplier_name: str | None
    supplier_id: str | None
    supplier_registry_no: str | None
    ship_to: str | None
    category: str | None
    requested_by: PersonRef | None
    payment_terms: str | None
    delivery_terms: str | None
    lines: tuple[OrderLineItem, ...]
    order_total: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class SupplierInvoice:
    """Parsed `supplier_invoice` HTML or PDF document."""

    supplier_name: str | None
    supplier_registry_no: str | None
    invoice_no: str | None
    invoice_date: date | None
    bill_to: str | None
    purchase_order: str | None
    payment_terms: str | None
    lines: tuple[OrderLineItem, ...]
    total_due: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class CustomerInvoice:
    """Parsed `customer_invoice` HTML or PDF document."""

    invoice_no: str | None
    invoice_date: date | None
    bill_to: str | None
    customer_id: str | None
    sales_order: str | None
    customer_order_ref: str | None
    payment_terms: str | None
    delivery_terms: str | None
    lines: tuple[OrderLineItem, ...]
    net_amount: Decimal | None
    sales_tax: Decimal | None
    total_amount: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class SalesOrder:
    """Parsed `sales_order` HTML document."""

    sales_order: str | None
    customer_name: str | None
    customer_id: str | None
    customer_order_ref: str | None
    order_type: str | None
    sales_rep: PersonRef | None
    billing_release_overridden_by: PersonRef | None
    lines: tuple[OrderLineItem, ...]
    net_order_value: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class AssetRecord:
    """Parsed `asset_record` HTML document (singleton type)."""

    purchase_order: str | None
    supplier_invoice: str | None
    assets: tuple[AssetItemRow, ...]


@dataclass(frozen=True)
class CreditNote:
    """Parsed `credit_note` HTML document (singleton type)."""

    credit_note_no: str | None
    credit_date: date | None
    bill_to: str | None
    customer_id: str | None
    customer_invoice: str | None
    reason: str | None
    lines: tuple[ReceiptLine, ...]
    amount_credited: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class StockCountSheet:
    """Parsed `stock_count_sheet` HTML document (singleton type)."""

    count_id: str | None
    counted_on: date | None
    site: str | None
    counted_by: PersonRef | None
    adjustment_journal: str | None
    lines: tuple[StockCountLine, ...]
    net_variance: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class StockMovements:
    """Parsed `stock_movements` CSV document (singleton type)."""

    period: str | None
    period_from: date | None
    period_to: date | None
    filter_expr: str | None
    page: int | None
    further_pages: bool | None
    lines: tuple[StockMovementLine, ...]


ParseStatus = Literal["full", "partial", "failed"]


@dataclass
class ParsedDocument:
    """Envelope returned by `parse_document()` with status and unparsed fragments."""

    doc_type: str
    document_id: str
    filename: str
    mime_type: str
    transaction_id: str | None
    parse_status: ParseStatus
    record: Any = None
    unparsed_fragments: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize ParsedDocument to JSON-friendly primitives."""
        rec_dict = asdict(self.record) if self.record is not None else None
        return {
            "doc_type": self.doc_type,
            "document_id": self.document_id,
            "filename": self.filename,
            "mime_type": self.mime_type,
            "transaction_id": self.transaction_id,
            "parse_status": self.parse_status,
            "record": rec_dict,
            "unparsed_fragments": list(self.unparsed_fragments),
            "error": self.error,
        }
