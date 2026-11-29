"""Regression coverage for cash and revenue checks around period close."""

from datetime import date
from contextlib import contextmanager
from types import SimpleNamespace

from forensics.detectors import _detect_revenue_cutoff_and_billing_holds
from forensics.ledger_roles import resolve_ledger_roles
from forensics.round_trips import find_round_trip_candidates
from forensics.tests.ch_ledger import ledger_session, requires_clickhouse

pytestmark = requires_clickhouse

COLUMNS = {
    "Entry number": "String", "Posting date": "Date", "Source": "String", "Account": "String",
    "Debit": "Float64", "Credit": "Float64", "Document number": "String", "Memo": "String",
    "Preparer": "String", "Preparer ID": "String", "Approver": "String", "Approver ID": "String",
}


@contextmanager
def _ledger(rows):
    """Open a ClickHouse session with the columns and role functions used by both period-close checks."""
    with ledger_session(COLUMNS, [(*row, "", "") for row in rows]) as con:
        resolve_ledger_roles(con, [])
        yield con


def test_round_trip_joins_three_posting_legs_across_journal_names():
    """A cash-funded sale is visible even though the outflow touched no covenant account."""
    with _ledger([
            ("A", "2030-09-24", "Nominal", "Operating bank", 0, 50000, "1", "", "Bookkeeper", "A1"),
            ("A", "2030-09-24", "Nominal", "Consulting", 50000, 0, "1", "", "Bookkeeper", "A1"),
            ("B", "2030-09-25", "Sales ledger", "Debtors control", 50000, 0, "2", "", "SYSTEM", ""),
            ("B", "2030-09-25", "Sales ledger", "Turnover", 0, 40000, "2", "", "SYSTEM", ""),
            ("B", "2030-09-25", "Sales ledger", "Output VAT", 0, 10000, "2", "", "SYSTEM", ""),
            ("C", "2030-09-26", "Receipts", "Operating bank", 50000, 0, "3", "", "SYSTEM", ""),
            ("C", "2030-09-26", "Receipts", "Debtors control", 0, 50000, "3", "", "SYSTEM", ""),
        ]) as con:
        assert find_round_trip_candidates(con) == [("A", "A1", "", 50000, "B", "C")]


def test_system_invoice_has_cutoff_signal_only_with_linked_late_dispatch():
    """Use the posting and shipment dates even when billing was system-posted."""
    with _ledger([
            ("A", "2030-12-31", "Sales", "Revenue", 0, 10000, "I_1", "Example inv I_1 SR UK10", "SYSTEM", ""),
            ("B", "2030-12-31", "Sales", "Revenue", 0, 10000, "I_2", "Service inv I_2 SR UK10", "SYSTEM", ""),
            ("C", "2031-01-03", "Warehouse Shipments", "Cost of goods", 3000, 0, "D_1", "Shipment for i_1", "SYSTEM", ""),
            ("C", "2031-01-03", "Warehouse Shipments", "Inventory", 0, 3000, "D_1", "Shipment for i_1", "SYSTEM", ""),
        ]) as con:
        ctx = SimpleNamespace(cutoff_window_start=date(2030, 12, 17), fiscal_year_end=date(2030, 12, 31),
                              post_year_end_start=date(2031, 1, 1), customers_by_name={}, person_dict=lambda *_: None)
        leads, _ = _detect_revenue_cutoff_and_billing_holds(ctx, con)
    assert [lead.diagnostic_transaction_ids for lead in leads] == [["A"]]
