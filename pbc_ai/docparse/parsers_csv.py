"""Exact deterministic parsers for all CSV-formatted Cortea PBC document types.

Overview:
    Parses all 10 multi-occurrence CSV document types (`entry_change_history`,
    `bank_statement`, `journal_voucher`, `vendor_master`, `vendor_change_history`,
    `customer_master`, `expense_claims_list`, `bonus_plan_statement`,
    `dispatch_record`, `incentive_statement`) plus the singleton `stock_movements`.
    Every parser is column-order-independent, tolerates missing optional fields,
    never guesses, and returns any unrecognized metadata keys or extra sections
    in `unparsed_fragments`.

Use Cases:
    - Extracting authoritative change-history events, bank statement transfers,
      supplier/customer master remittance accounts, journal voucher approvals,
      and sales incentive/dispatch records with zero LLM involvement.
"""

from __future__ import annotations

from typing import Any

from .html_utils import CsvSectionTable, parse_csv_sections
from .types import (
    BankStatement,
    BankStatementLine,
    BonusPlanRow,
    BonusPlanStatement,
    ChangeEvent,
    CreditedInvoiceRow,
    CustomerMaster,
    DispatchLine,
    DispatchRecord,
    EntryChangeHistory,
    ExpenseClaimSummaryRow,
    ExpenseClaimsList,
    HrAction,
    IncentivePeriodRow,
    IncentiveStatement,
    JournalLine,
    JournalVoucher,
    StockMovementLine,
    StockMovements,
    VendorBankChange,
    VendorChangeHistory,
    VendorMaster,
    is_empty_marker,
    optional_str,
    parse_account,
    parse_bool_yes_no,
    parse_date,
    parse_datetime,
    parse_decimal,
    parse_int,
    parse_person,
)


def _check_extra_meta(meta: dict[str, str], known: set[str], unparsed: list[str]) -> None:
    """Append any unexpected metadata key-value pairs to `unparsed`."""
    for k, v in meta.items():
        if k not in known:
            unparsed.append(f"Unknown CSV meta '{k}': {v}")


def _check_extra_cols(table: CsvSectionTable, known: set[str], unparsed: list[str]) -> None:
    """Append any unexpected column headers to `unparsed`."""
    for h in table.headers:
        if h not in known:
            unparsed.append(f"Unknown CSV column '{h}'")


def _is_placeholder_row(row: dict[str, str]) -> bool:
    """Return True if every cell in a CSV row is a placeholder ('None recorded', '-', or blank)."""
    return all(is_empty_marker(v) for v in row.values())


def parse_entry_change_history(csv_text: str) -> tuple[EntryChangeHistory, list[str]]:
    """Parse an `entry_change_history` CSV including optional HR actions table."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    known_meta = {
        "record",
        "source",
        "journal entry",
        "records",
        "further changes",
        "supplier onboarded on",
        "supplier onboarded by",
    }
    _check_extra_meta(meta, known_meta, unparsed)

    records_raw = optional_str(meta.get("records"))
    records = tuple(p.strip() for p in records_raw.split(",") if p.strip()) if records_raw else ()

    changes: list[ChangeEvent] = []
    hr_actions: list[HrAction] = []

    for tbl in tables:
        hdrs = set(tbl.headers)
        if {"changed at", "changed by", "field"}.issubset(hdrs):
            _check_extra_cols(
                tbl,
                {"changed at", "changed by", "record", "record type", "field", "old value", "new value"},
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                changes.append(
                    ChangeEvent(
                        changed_at=parse_datetime(row.get("changed at")),
                        changed_at_raw=row.get("changed at", "").strip(),
                        changed_by=parse_person(row.get("changed by")),
                        record=optional_str(row.get("record")),
                        record_type=optional_str(row.get("record type")),
                        field_name=optional_str(row.get("field")),
                        old_value=optional_str(row.get("old value")),
                        new_value=optional_str(row.get("new value")),
                    )
                )
        elif "hr action" in hdrs:
            _check_extra_cols(
                tbl,
                {"hr action", "effective on", "amount", "approved by", "reference"},
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                act = optional_str(row.get("hr action"))
                if not act:
                    continue
                hr_actions.append(
                    HrAction(
                        action=act,
                        effective_on=parse_date(row.get("effective on")),
                        amount=parse_decimal(row.get("amount")),
                        approved_by=parse_person(row.get("approved by")),
                        reference=optional_str(row.get("reference")),
                    )
                )
        else:
            unparsed.append(f"Unexpected CSV table section: {tbl.title or tbl.headers}")

    rec = EntryChangeHistory(
        journal_entry=optional_str(meta.get("journal entry")),
        records=records,
        further_changes=parse_bool_yes_no(meta.get("further changes")),
        supplier_onboarded_on=parse_date(meta.get("supplier onboarded on")),
        supplier_onboarded_by=parse_person(meta.get("supplier onboarded by")),
        changes=tuple(changes),
        hr_actions=tuple(hr_actions),
    )
    return rec, unparsed


def parse_bank_statement(csv_text: str) -> tuple[BankStatement, list[str]]:
    """Parse a `bank_statement` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    known_meta = {
        "record",
        "source",
        "period",
        "account",
        "period from",
        "period to",
        "filter",
        "items shown",
        "opening balance",
    }
    _check_extra_meta(meta, known_meta, unparsed)

    lines: list[BankStatementLine] = []
    for tbl in tables:
        if {"date", "journal entry", "description"}.issubset(set(tbl.headers)):
            _check_extra_cols(
                tbl,
                {"date", "journal entry", "description", "paid out", "paid in", "balance", "counterparty", "account"},
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                lines.append(
                    BankStatementLine(
                        tx_date=parse_date(row.get("date")),
                        journal_entry=optional_str(row.get("journal entry")),
                        description=optional_str(row.get("description")),
                        paid_out=parse_decimal(row.get("paid out")),
                        paid_in=parse_decimal(row.get("paid in")),
                        balance=parse_decimal(row.get("balance")),
                        counterparty=optional_str(row.get("counterparty")),
                        account=parse_account(row.get("account")),
                    )
                )
        else:
            unparsed.append(f"Unexpected bank_statement table: {tbl.headers}")

    rec = BankStatement(
        bank_name=optional_str(meta.get("source")),
        period=optional_str(meta.get("period")),
        account=parse_account(meta.get("account")),
        period_from=parse_date(meta.get("period from")),
        period_to=parse_date(meta.get("period to")),
        filter_expr=optional_str(meta.get("filter")),
        items_shown=optional_str(meta.get("items shown")),
        opening_balance=parse_decimal(meta.get("opening balance")),
        lines=tuple(lines),
    )
    return rec, unparsed


def parse_journal_voucher(csv_text: str) -> tuple[JournalVoucher, list[str]]:
    """Parse a `journal_voucher` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    known_meta = {
        "record",
        "source",
        "voucher",
        "posting date",
        "journal entry",
        "journal type",
        "purpose",
        "reason",
        "prepared by",
        "approved by",
        "approval route",
        "approval recorded by",
        "reverses entry",
    }
    _check_extra_meta(meta, known_meta, unparsed)

    lines: list[JournalLine] = []
    total_debit = None
    total_credit = None
    for tbl in tables:
        if {"account", "debit", "credit"}.issubset(set(tbl.headers)):
            _check_extra_cols(tbl, {"account", "debit", "credit"}, unparsed)
            for row in tbl.rows:
                acct = optional_str(row.get("account"))
                if not acct:
                    continue
                if acct.lower() == "total":
                    total_debit = parse_decimal(row.get("debit"))
                    total_credit = parse_decimal(row.get("credit"))
                    continue
                lines.append(
                    JournalLine(
                        account=acct,
                        debit=parse_decimal(row.get("debit")),
                        credit=parse_decimal(row.get("credit")),
                    )
                )
        else:
            unparsed.append(f"Unexpected journal_voucher table: {tbl.headers}")

    rec = JournalVoucher(
        voucher=optional_str(meta.get("voucher")),
        posting_date=parse_date(meta.get("posting date")),
        journal_entry=optional_str(meta.get("journal entry")),
        journal_type=optional_str(meta.get("journal type")),
        purpose=optional_str(meta.get("purpose")),
        reason=optional_str(meta.get("reason")),
        prepared_by=parse_person(meta.get("prepared by")),
        approved_by=parse_person(meta.get("approved by")),
        approval_route=optional_str(meta.get("approval route")),
        approval_recorded_by=parse_person(meta.get("approval recorded by")),
        reverses_entry=optional_str(meta.get("reverses entry")),
        lines=tuple(lines),
        total_debit=total_debit,
        total_credit=total_credit,
    )
    return rec, unparsed


def parse_vendor_master(csv_text: str) -> tuple[VendorMaster, list[str]]:
    """Parse a `vendor_master` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(meta, {"record", "source", "number"}, unparsed)

    row: dict[str, str] = {}
    for tbl in tables:
        if "supplier id" in set(tbl.headers):
            _check_extra_cols(
                tbl,
                {
                    "supplier id",
                    "name",
                    "remittance account",
                    "category",
                    "registry no",
                    "registered address",
                    "invoicing address",
                    "onboarded on",
                    "terms (days)",
                    "delivery terms",
                },
                unparsed,
            )
            if tbl.rows:
                row = tbl.rows[0]
                if len(tbl.rows) > 1:
                    unparsed.append(f"vendor_master has {len(tbl.rows)} rows; parsed first row")
        else:
            unparsed.append(f"Unexpected vendor_master table: {tbl.headers}")

    rec = VendorMaster(
        supplier_id=optional_str(row.get("supplier id") or meta.get("number")),
        name=optional_str(row.get("name")),
        remittance_account=parse_account(row.get("remittance account")),
        category=optional_str(row.get("category")),
        registry_no=optional_str(row.get("registry no")),
        registered_address=optional_str(row.get("registered address")),
        invoicing_address=optional_str(row.get("invoicing address")),
        onboarded_on=parse_date(row.get("onboarded on")),
        terms_days=parse_int(row.get("terms (days)")),
        delivery_terms=optional_str(row.get("delivery terms")),
    )
    return rec, unparsed


def parse_vendor_change_history(csv_text: str) -> tuple[VendorChangeHistory, list[str]]:
    """Parse a `vendor_change_history` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(meta, {"record", "source", "supplier id", "supplier", "onboarded on"}, unparsed)

    changes: list[VendorBankChange] = []
    for tbl in tables:
        if "new remittance account" in set(tbl.headers):
            _check_extra_cols(tbl, {"effective on", "new remittance account", "reason given"}, unparsed)
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                changes.append(
                    VendorBankChange(
                        effective_on=parse_date(row.get("effective on")),
                        new_remittance_account=parse_account(row.get("new remittance account")),
                        reason_given=optional_str(row.get("reason given")),
                    )
                )
        else:
            unparsed.append(f"Unexpected vendor_change_history table: {tbl.headers}")

    rec = VendorChangeHistory(
        supplier_id=optional_str(meta.get("supplier id")),
        supplier_name=optional_str(meta.get("supplier")),
        onboarded_on=parse_date(meta.get("onboarded on")),
        changes=tuple(changes),
    )
    return rec, unparsed


def parse_customer_master(csv_text: str) -> tuple[CustomerMaster, list[str]]:
    """Parse a `customer_master` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(meta, {"record", "source", "number"}, unparsed)

    row: dict[str, str] = {}
    for tbl in tables:
        if "customer id" in set(tbl.headers):
            _check_extra_cols(
                tbl,
                {
                    "customer id",
                    "name",
                    "bank account",
                    "terms (days)",
                    "registry no",
                    "registered address",
                    "billing address",
                    "delivery terms",
                    "account rep",
                },
                unparsed,
            )
            if tbl.rows:
                row = tbl.rows[0]
        else:
            unparsed.append(f"Unexpected customer_master table: {tbl.headers}")

    rec = CustomerMaster(
        customer_id=optional_str(row.get("customer id") or meta.get("number")),
        name=optional_str(row.get("name")),
        bank_account=parse_account(row.get("bank account")),
        terms_days=parse_int(row.get("terms (days)")),
        registry_no=optional_str(row.get("registry no")),
        registered_address=optional_str(row.get("registered address")),
        billing_address=optional_str(row.get("billing address")),
        delivery_terms=optional_str(row.get("delivery terms")),
        account_rep=parse_person(row.get("account rep")),
    )
    return rec, unparsed


def parse_expense_claims_list(csv_text: str) -> tuple[ExpenseClaimsList, list[str]]:
    """Parse an `expense_claims_list` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(
        meta,
        {"record", "source", "employee number", "name", "person id", "page", "further pages"},
        unparsed,
    )

    employee = parse_person(
        meta.get("name"),
        person_id=meta.get("person id"),
        employee_id=meta.get("employee number"),
    )

    claims: list[ExpenseClaimSummaryRow] = []
    for tbl in tables:
        if "claim" in set(tbl.headers):
            _check_extra_cols(
                tbl,
                {"claim", "submitted on", "amount", "approved by", "reimbursed on", "journal entry"},
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                claims.append(
                    ExpenseClaimSummaryRow(
                        claim_id=optional_str(row.get("claim")),
                        submitted_on=parse_date(row.get("submitted on")),
                        amount=parse_decimal(row.get("amount")),
                        approved_by=parse_person(row.get("approved by")),
                        reimbursed_on=parse_date(row.get("reimbursed on")),
                        journal_entry=optional_str(row.get("journal entry")),
                    )
                )
        else:
            unparsed.append(f"Unexpected expense_claims_list table: {tbl.headers}")

    rec = ExpenseClaimsList(
        employee=employee,
        page=parse_int(meta.get("page")),
        further_pages=parse_bool_yes_no(meta.get("further pages")),
        claims=tuple(claims),
    )
    return rec, unparsed


def parse_bonus_plan_statement(csv_text: str) -> tuple[BonusPlanStatement, list[str]]:
    """Parse a `bonus_plan_statement` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(
        meta,
        {"record", "source", "employee number", "employee", "person id", "title", "department"},
        unparsed,
    )
    employee = parse_person(
        meta.get("employee"),
        person_id=meta.get("person id"),
        employee_id=meta.get("employee number"),
    )

    rows_out: list[BonusPlanRow] = []
    for tbl in tables:
        if "plan" in set(tbl.headers):
            _check_extra_cols(tbl, {"plan", "period", "target", "booked", "payout", "paid in"}, unparsed)
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                rows_out.append(
                    BonusPlanRow(
                        plan=optional_str(row.get("plan")),
                        period=optional_str(row.get("period")),
                        target=parse_decimal(row.get("target")),
                        booked=parse_decimal(row.get("booked")),
                        payout=parse_decimal(row.get("payout")),
                        paid_in=optional_str(row.get("paid in")),
                    )
                )
        else:
            unparsed.append(f"Unexpected bonus_plan_statement table: {tbl.headers}")

    rec = BonusPlanStatement(
        employee=employee,
        title=optional_str(meta.get("title")),
        department=optional_str(meta.get("department")),
        rows=tuple(rows_out),
    )
    return rec, unparsed


def parse_dispatch_record(csv_text: str) -> tuple[DispatchRecord, list[str]]:
    """Parse a `dispatch_record` CSV document."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(meta, {"record", "source", "sales order", "customer invoice", "order type"}, unparsed)

    shipments: list[DispatchLine] = []
    for tbl in tables:
        if "delivery note" in set(tbl.headers):
            _check_extra_cols(tbl, {"delivery note", "shipped on", "carrier", "site", "journal entry"}, unparsed)
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                shipments.append(
                    DispatchLine(
                        delivery_note=optional_str(row.get("delivery note")),
                        shipped_on=parse_date(row.get("shipped on")),
                        carrier=optional_str(row.get("carrier")),
                        site=optional_str(row.get("site")),
                        journal_entry=optional_str(row.get("journal entry")),
                    )
                )
        else:
            unparsed.append(f"Unexpected dispatch_record table: {tbl.headers}")

    rec = DispatchRecord(
        sales_order=optional_str(meta.get("sales order")),
        customer_invoice=optional_str(meta.get("customer invoice")),
        order_type=optional_str(meta.get("order type")),
        shipments=tuple(shipments),
    )
    return rec, unparsed


def parse_incentive_statement(csv_text: str) -> tuple[IncentiveStatement, list[str]]:
    """Parse an `incentive_statement` CSV document with period summary and credited invoices tables."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(
        meta,
        {"record", "source", "employee number", "employee", "person id", "title", "department"},
        unparsed,
    )
    employee = parse_person(
        meta.get("employee"),
        person_id=meta.get("person id"),
        employee_id=meta.get("employee number"),
    )

    periods: list[IncentivePeriodRow] = []
    credited: list[CreditedInvoiceRow] = []
    for tbl in tables:
        hdrs = set(tbl.headers)
        if "clawback due" in hdrs or "prior year booked" in hdrs:
            _check_extra_cols(
                tbl,
                {
                    "period",
                    "prior year booked",
                    "target",
                    "booked",
                    "payout",
                    "paid in",
                    "credited after the period",
                    "clawback due",
                    "clawback period",
                },
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                periods.append(
                    IncentivePeriodRow(
                        period=optional_str(row.get("period")),
                        prior_year_booked=parse_decimal(row.get("prior year booked")),
                        target=parse_decimal(row.get("target")),
                        booked=parse_decimal(row.get("booked")),
                        payout=parse_decimal(row.get("payout")),
                        paid_in=optional_str(row.get("paid in")),
                        credited_after_period=parse_decimal(row.get("credited after the period")),
                        clawback_due=parse_decimal(row.get("clawback due")),
                        clawback_period=optional_str(row.get("clawback period")),
                    )
                )
        elif "credit note journal" in hdrs or "credited on" in hdrs:
            _check_extra_cols(
                tbl,
                {"period", "invoice", "net amount", "credit note journal", "credited on"},
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                credited.append(
                    CreditedInvoiceRow(
                        period=optional_str(row.get("period")),
                        invoice=optional_str(row.get("invoice")),
                        net_amount=parse_decimal(row.get("net amount")),
                        credit_note_journal=optional_str(row.get("credit note journal")),
                        credited_on=parse_date(row.get("credited on")),
                    )
                )
        else:
            unparsed.append(f"Unexpected incentive_statement table: {tbl.title or tbl.headers}")

    rec = IncentiveStatement(
        employee=employee,
        title=optional_str(meta.get("title")),
        department=optional_str(meta.get("department")),
        periods=tuple(periods),
        credited_invoices=tuple(credited),
    )
    return rec, unparsed


def parse_stock_movements(csv_text: str) -> tuple[StockMovements, list[str]]:
    """Parse a `stock_movements` CSV document (singleton type)."""
    meta, tables, unparsed = parse_csv_sections(csv_text)
    _check_extra_meta(
        meta,
        {"record", "source", "period", "period from", "period to", "filter", "page", "further pages"},
        unparsed,
    )
    lines: list[StockMovementLine] = []
    for tbl in tables:
        if {"date", "movement", "item"}.issubset(set(tbl.headers)):
            _check_extra_cols(
                tbl,
                {"date", "movement", "site", "item", "quantity", "document", "journal entry"},
                unparsed,
            )
            for row in tbl.rows:
                if _is_placeholder_row(row):
                    continue
                lines.append(
                    StockMovementLine(
                        tx_date=parse_date(row.get("date")),
                        movement=optional_str(row.get("movement")),
                        site=optional_str(row.get("site")),
                        item=optional_str(row.get("item")),
                        quantity=parse_decimal(row.get("quantity")),
                        document=optional_str(row.get("document")),
                        journal_entry=optional_str(row.get("journal entry")),
                    )
                )
        else:
            unparsed.append(f"Unexpected stock_movements table: {tbl.headers}")

    rec = StockMovements(
        period=optional_str(meta.get("period")),
        period_from=parse_date(meta.get("period from")),
        period_to=parse_date(meta.get("period to")),
        filter_expr=optional_str(meta.get("filter")),
        page=parse_int(meta.get("page")),
        further_pages=parse_bool_yes_no(meta.get("further pages")),
        lines=tuple(lines),
    )
    return rec, unparsed


CSV_PARSERS: dict[str, Any] = {
    "entry_change_history": parse_entry_change_history,
    "bank_statement": parse_bank_statement,
    "journal_voucher": parse_journal_voucher,
    "vendor_master": parse_vendor_master,
    "vendor_change_history": parse_vendor_change_history,
    "customer_master": parse_customer_master,
    "expense_claims_list": parse_expense_claims_list,
    "bonus_plan_statement": parse_bonus_plan_statement,
    "dispatch_record": parse_dispatch_record,
    "incentive_statement": parse_incentive_statement,
    "stock_movements": parse_stock_movements,
}
