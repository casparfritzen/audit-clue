"""Verify a ClickHouse partition against a complete entry from the selected local ledger.

The local side is parsed in Python by `forensics.ch_engine.read_ledger_file` (same header,
NULL and date rules as the case database), so the drill compares the warehouse against the
ledger file itself and not against another ClickHouse copy.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from forensics.ch_engine import read_ledger_file
from forensics.store.config import validate_database_name

_CENT = Decimal("0.01")


def _cents(value: float | None) -> Decimal:
    """Round an amount to the warehouse's Decimal(18, 2), half away from zero."""
    return Decimal(repr(float(value or 0))).quantize(_CENT, rounding=ROUND_HALF_UP)


def _sort_key(row: tuple) -> tuple:
    """Order rows by every column like `ORDER BY ALL`, with NULLs last."""
    return tuple((value is None, value if value is not None else 0) for value in row)


def _expected_rows(dataset: str, case_dir: Path) -> tuple[str, list[tuple]]:
    """Pick the verification entry and build its lines in the warehouse column order."""
    columns, rows, _ = read_ledger_file(case_dir / "ledger.csv.gz")
    col = {name: i for i, name in enumerate(columns)}
    entries = [r[col["Entry number"]] for r in rows if r[col["Entry number"]] is not None]
    prepared = [r[col["Entry number"]] for r in rows
                if r[col["Entry number"]] is not None and r[col["Preparer ID"]] is not None]
    entry = min(prepared) if prepared else (min(entries) if entries else None)
    if not entry:
        raise ValueError("Case ledger has no verification entry")

    def text(row: list[Any], name: str) -> str:
        """Column value or an empty string, like `coalesce(x, '')`."""
        value = row[col[name]]
        return "" if value is None else value

    expected = [
        (
            dataset, text(r, "Company"), text(r, "Company code"), r[col["Entry number"]],
            int(r[col["Line"]] or 0), text(r, "Line ID"), r[col["Posting date"]],
            text(r, "Source"), text(r, "Document number"), text(r, "Memo"), text(r, "Account"),
            _cents(r[col["Debit"]]), _cents(r[col["Credit"]]),
            text(r, "Preparer ID"), text(r, "Approver ID"),
        )
        for r in rows
        if r[col["Entry number"]] == entry
    ]
    return entry, sorted(expected, key=_sort_key)


def verify_case_drill(client: Any, db: str, dataset: str, case_dir: Path) -> dict[str, Any]:
    """Compare company, date, document, amounts and actors for every line of one case entry."""
    db = validate_database_name(db)
    entry, expected = _expected_rows(dataset, Path(case_dir))
    if not any(row[1] or row[2] for row in expected):
        raise ValueError("Case ledger has no company identity for its verification entry")
    actual = client.query(
        f"""SELECT dataset, company, company_code, entry_number, line, line_id, posting_date,
                   source, document_number, memo, account, debit, credit, preparer_id, approver_id
            FROM {db}.ledger WHERE dataset = {{ds:String}} AND entry_number = {{eno:String}}
            ORDER BY ALL""",
        parameters={"ds": dataset, "eno": entry},
    ).result_rows
    if [tuple(row) for row in actual] != expected:
        raise ValueError(f"Warehouse entry content differs from local case for {dataset}/{entry}")
    return {"drill_entry": entry, "drill_lines": len(expected)}
