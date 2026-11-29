"""Regression test for a balanced case with transformed identifiers and controls."""

from __future__ import annotations

import csv
import gzip
from decimal import Decimal
from pathlib import Path

from forensics.case_schema import LEDGER_FIELDS
from forensics.records_parser import load_records
from forensics.tests.make_variant import make_variant


def test_case_variant_preserves_posting_balance(tmp_path: Path) -> None:
    """Scale the case controls and both sides while preserving balanced entries."""
    source = tmp_path / "original"
    records = source / "records"
    records.mkdir(parents=True)
    (records / "index.csv").write_text("path,kind,title\ncontrol.txt,policy,Expense policy\n")
    (records / "control.txt").write_text("Second approval from\nUSD 500.00\n")
    with gzip.open(source / "ledger.csv.gz", "wt", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(LEDGER_FIELDS))
        writer.writeheader()
        posting_year = 2025
        shared = {
            "Entry number": f"GJ-{posting_year}-1", "Source": "Accounts Payable",
            "Posting date": f"02/03/{posting_year}", "Company": "Example Export Ltd.",
        }
        writer.writerow({**shared, "Account": "Service A", "Debit": "21.00"})
        writer.writerow({**shared, "Account": "Service B", "Debit": "23.00"})
        writer.writerow({**shared, "Account": "Payables", "Credit": "44.00"})

    variant = tmp_path / "variant"
    summary = make_variant(source, variant)
    assert summary["amount_adjusted_entries"] == 1
    assert load_records(str(variant))["policies"]["expense_second_approval_limit"] == 750.0
    with gzip.open(variant / "ledger.csv.gz", "rt", newline="") as stream:
        next(stream)
        next(stream)
        rows = list(csv.DictReader(stream))
    assert {row["TRANSACTION.ID"] for row in rows} == {"BATCH-2053-1"}
    assert {row["POSTING.DAY"] for row in rows} == {"2053-02-03"}
    assert sum(Decimal(row["DEBIT.AMOUNT"] or "0") for row in rows) == sum(
        Decimal(row["CREDIT.AMOUNT"] or "0") for row in rows
    )
