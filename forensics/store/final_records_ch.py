"""Load the CSV record tables outside the standard ingest and verify the whole bundle."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from pathlib import Path
from time import perf_counter
from typing import Any

from evals.clickhouse_ingest import _drop_dataset_partition
from forensics.store.config import DEFAULT_DATABASE, validate_database_name
from forensics.store.schema import get_store_client

# Paths and column identifiers are fixed. Supplemental values retain their source text,
# including dates and amounts, since the CSV formats vary across record types.
SUPPLEMENTAL_TABLES = {
    "chart_of_accounts": ("chart_of_accounts/all.csv", ("account", "name")),
    "loan_statements": (
        "loan_statement/*.csv",
        ("date", "journal_entry", "type", "period", "due_on", "amount", "principal_balance"),
    ),
    "rent_schedules": ("rent_schedule/*.csv", ("period", "paid_on", "amount", "journal_entry")),
    "share_register": ("share_register/all.csv", ("holder", "class", "shares", "par_value", "paid_in", "acquired_on")),
    "tax_filings": ("tax_filings/all.csv", ("filed_on", "tax", "period", "tax_authority", "amount", "journal_entry")),
    "records_index": ("index.csv", ("path", "kind", "subject_ids", "title")),
}
STANDARD_RECORDS = {
    "staff": "company/staff-directory.csv",
    "suppliers": "company/supplier-list.csv",
    "customers": "company/customer-list.csv",
    "disclosures": "disclosures/all.csv",
    "delegations": "delegations/all.csv",
    "authority_matrix": "company/authority-matrix.csv",
    "access_rights": "company/access-rights.csv",
    "item_master": "item_master/list.csv",
    "opening_items": "opening_items/all.csv",
    "trial_balance": "trial_balance/*.csv",
}
TRIAL_BALANCE_TOTALS = frozenset({"Total debits", "Total credits", "Net of closing balances"})


def read_rows(
    path: Path, *, preamble: bool = True, two_column_totals: frozenset[str] = frozenset(),
) -> tuple[list[str], list[list[str]]]:
    """Read the header and data of a Cortea record CSV, validating its row widths."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file)
        if preamble:
            for row in reader:
                if not row:
                    break
        header = next(reader, [])
        rows = [row for row in reader if row]
    if not header or any(
        len(row) != len(header) and not (len(row) == 2 and row[0] in two_column_totals)
        for row in rows
    ):
        raise ValueError(f"Invalid CSV structure in {path.name}")
    return header, rows


def read_supplemental_tables(case_dir: Path, dataset: str) -> dict[str, list[list[Any]]]:
    """Read all supplemental CSV families before writing any of their partitions."""
    records_dir = case_dir / "records"
    tables: dict[str, list[list[Any]]] = {}
    for table, (pattern, columns) in SUPPLEMENTAL_TABLES.items():
        paths = sorted(records_dir.glob(pattern))
        if not paths:
            raise FileNotFoundError(f"Missing records/{pattern}")
        tables[table] = []
        for path in paths:
            header, rows = read_rows(path, preamble=pattern != "index.csv")
            if tuple(name.strip().lower().replace(" ", "_") for name in header) != columns:
                raise ValueError(f"Unexpected CSV header in {path.relative_to(records_dir)}")
            source_path = path.relative_to(records_dir).as_posix()
            tables[table].extend([dataset, source_path, number, *row] for number, row in enumerate(rows, 1))
    return tables


def standard_source_counts(case_dir: Path) -> dict[str, int]:
    """Count the CSV ledger and the standard record families for cloud readback."""
    records_dir = case_dir / "records"
    for folder in ("access_rights", "authority_matrix"):
        if read_rows(records_dir / f"{folder}/all.csv") != read_rows(records_dir / STANDARD_RECORDS[folder]):
            raise ValueError(f"The two CSV copies of {folder} differ")
    counts = {}
    for table, pattern in STANDARD_RECORDS.items():
        paths = sorted(records_dir.glob(pattern))
        if not paths:
            raise FileNotFoundError(f"Missing records/{pattern}")
        totals = TRIAL_BALANCE_TOTALS if table == "trial_balance" else frozenset()
        counts[table] = sum(len(read_rows(path, two_column_totals=totals)[1]) for path in paths)
    with gzip.open(case_dir / "ledger.csv.gz", "rt", encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file)
        next(reader)
        counts["ledger"] = sum(1 for row in reader if row)
    return counts


def load_supplemental_table(client: Any, db: str, dataset: str, table: str, rows: list[list[Any]]) -> None:
    """Replace one supplemental partition using its allowlisted schema."""
    _, columns = SUPPLEMENTAL_TABLES[table]
    db = validate_database_name(db)
    fields = ",\n".join(f"`{column}` String" for column in columns)
    client.command(f"""
        CREATE TABLE IF NOT EXISTS {db}.{table} (
            dataset LowCardinality(String),
            source_path String,
            source_row UInt32,
            {fields}
        )
        ENGINE = MergeTree
        PARTITION BY dataset
        ORDER BY (dataset, source_path, source_row)
    """)
    _drop_dataset_partition(client, db, table, dataset)
    if rows:
        client.insert(f"{db}.{table}", rows, column_names=["dataset", "source_path", "source_row", *columns])


def verify_counts(client: Any, db: str, dataset: str, source_counts: dict[str, int]) -> dict[str, dict[str, int]]:
    """Read counts from each partition and fail if any differ from its CSV sources."""
    db = validate_database_name(db)
    counts = {}
    for table, source in source_counts.items():
        cloud = client.query(
            f"SELECT count() FROM {db}.{{table:Identifier}} WHERE dataset = {{ds:String}}",
            parameters={"table": table, "ds": dataset},
        ).first_row[0]
        counts[table] = {"source": source, "clickhouse": cloud}
    differences = {table: counts[table] for table in counts if counts[table]["source"] != counts[table]["clickhouse"]}
    if differences:
        raise RuntimeError(f"ClickHouse row counts differ from CSV sources: {differences}")
    return counts


def main() -> int:
    """Load supplemental records and verify counts for every CSV-backed table."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-dir", type=Path, required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--database", default=DEFAULT_DATABASE)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    db = validate_database_name(args.database)
    client = get_store_client()
    tables = read_supplemental_tables(args.case_dir, args.dataset)
    source_counts = standard_source_counts(args.case_dir)
    source_counts.update({table: len(rows) for table, rows in tables.items()})
    started = perf_counter()
    if not args.verify_only:
        for table, rows in tables.items():
            load_supplemental_table(client, db, args.dataset, table, rows)
    load_seconds = perf_counter() - started
    counts = verify_counts(client, db, args.dataset, source_counts)
    print(json.dumps({"load_seconds": round(load_seconds, 3), "counts": counts}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
