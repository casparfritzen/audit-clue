"""Verify a ClickHouse partition against a complete entry from the selected local ledger."""

from pathlib import Path
from typing import Any

import duckdb

from forensics.sql_engine import load_ledger_table
from forensics.store.config import validate_database_name


def verify_case_drill(client: Any, db: str, dataset: str, case_dir: Path) -> dict[str, Any]:
    """Compare company, date, document, amounts and actors for every line of one case entry."""
    db = validate_database_name(db)
    with duckdb.connect() as source:
        load_ledger_table(source, case_dir / "ledger.csv.gz")
        entry = source.execute("""
            SELECT coalesce(min("Entry number") FILTER (WHERE "Preparer ID" IS NOT NULL),
                            min("Entry number")) FROM ledger
        """).fetchone()[0]
        if not entry:
            raise ValueError("Case ledger has no verification entry")
        expected = source.execute("""
            SELECT ?, coalesce(Company,''), coalesce("Company code",''), "Entry number",
                   coalesce(cast(Line AS INTEGER),0), coalesce("Line ID",''), "Posting date",
                   coalesce(Source,''), coalesce("Document number",''), coalesce(Memo,''),
                   coalesce(Account,''), cast(coalesce(Debit,0) AS DECIMAL(18,2)),
                   cast(coalesce(Credit,0) AS DECIMAL(18,2)), coalesce("Preparer ID",''),
                   coalesce("Approver ID",'')
            FROM ledger WHERE "Entry number" = ? ORDER BY ALL
        """, [dataset, entry]).fetchall()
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
