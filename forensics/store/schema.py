"""Idempotent ClickHouse MergeTree DDL and client helpers for the Audit Clue pipeline store.

Overview:
    Defines and creates the four pipeline-store tables in database `audit_clue`:
    `cases`, `pipeline_runs`, `lead_decisions`, and `truth`. Reuses the shared
    connection helper from `evals.clickhouse_ingest` without altering any existing
    ledger or corporate records tables.

Use Cases:
    - Initializing the ClickHouse pipeline store idempotently (`python -m forensics.store.schema`).
    - Safely dropping a single dataset or run partition before re-ingesting so every load
      is idempotent without disturbing other datasets or runs.
"""

from __future__ import annotations

import argparse
from typing import Any

from evals.clickhouse_ingest import ensure_schema as ensure_ingest_schema
from evals.clickhouse_ingest import get_clickhouse_client
from forensics.store.config import (
    ALL_KNOWN_TABLES,
    DEFAULT_DATABASE,
    STORE_TABLES,
    validate_database_name,
    validate_partition_key,
    validate_table_name,
)

# Typed MergeTree DDL for the four store tables (100% ClickHouse Cloud compatible).
STORE_TABLE_DDLS: dict[str, str] = {
    "cases": """
        CREATE TABLE IF NOT EXISTS {db}.cases (
            dataset_id LowCardinality(String),
            generator LowCardinality(String),
            seed Int64,
            role LowCardinality(String),
            company String,
            fiscal_year UInt16,
            ledger_lines UInt64,
            planted_culprits UInt32,
            planted_lookalikes UInt32,
            created_at DateTime64(3, 'UTC')
        )
        ENGINE = MergeTree()
        PARTITION BY dataset_id
        ORDER BY (dataset_id, created_at)
    """,
    "pipeline_runs": """
        CREATE TABLE IF NOT EXISTS {db}.pipeline_runs (
            run_id String,
            started_at DateTime64(3, 'UTC'),
            git_commit String,
            branch LowCardinality(String),
            label String,
            dataset_id LowCardinality(String),
            generator LowCardinality(String),
            seed Int64,
            culprits_found UInt32,
            planted UInt32,
            wrong_accusations UInt32,
            document_units UInt32,
            precision Float64,
            recall Float64,
            units_per_culprit Nullable(Float64),
            runtime_seconds Float64,
            kept LowCardinality(String)
        )
        ENGINE = MergeTree()
        PARTITION BY run_id
        ORDER BY (started_at, run_id, dataset_id)
    """,
    "lead_decisions": """
        CREATE TABLE IF NOT EXISTS {db}.lead_decisions (
            run_id String,
            dataset_id LowCardinality(String),
            lead_id String,
            scheme_type LowCardinality(String),
            entity String,
            rank UInt32,
            entries_requested Array(String),
            units_spent UInt32,
            verdict LowCardinality(String),
            gate_rule LowCardinality(String),
            gate_reason String,
            accused_person String,
            accused_employee_id String,
            outcome LowCardinality(String),
            confidence Nullable(Float64)
        )
        ENGINE = MergeTree()
        PARTITION BY run_id
        ORDER BY (run_id, dataset_id, rank, lead_id)
    """,
    "truth": """
        CREATE TABLE IF NOT EXISTS {db}.truth (
            dataset_id LowCardinality(String),
            person String,
            employee_id String,
            kind LowCardinality(String),
            family LowCardinality(String),
            entry_numbers Array(String)
        )
        ENGINE = MergeTree()
        PARTITION BY dataset_id
        ORDER BY (dataset_id, kind, family, employee_id, person)
    """,
}

# Fixed column lists per store table for safe, explicit inserts.
STORE_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "cases": (
        "dataset_id",
        "generator",
        "seed",
        "role",
        "company",
        "fiscal_year",
        "ledger_lines",
        "planted_culprits",
        "planted_lookalikes",
        "created_at",
    ),
    "pipeline_runs": (
        "run_id",
        "started_at",
        "git_commit",
        "branch",
        "label",
        "dataset_id",
        "generator",
        "seed",
        "culprits_found",
        "planted",
        "wrong_accusations",
        "document_units",
        "precision",
        "recall",
        "units_per_culprit",
        "runtime_seconds",
        "kept",
    ),
    "lead_decisions": (
        "run_id",
        "dataset_id",
        "lead_id",
        "scheme_type",
        "entity",
        "rank",
        "entries_requested",
        "units_spent",
        "verdict",
        "gate_rule",
        "gate_reason",
        "accused_person",
        "accused_employee_id",
        "outcome",
        "confidence",
    ),
    "truth": (
        "dataset_id",
        "person",
        "employee_id",
        "kind",
        "family",
        "entry_numbers",
    ),
}


def get_store_client(*, database: str | None = None) -> Any:
    """Return a ClickHouse client reusing `evals.clickhouse_ingest.get_clickhouse_client`."""
    db = validate_database_name(database) if database else None
    return get_clickhouse_client(database=db)


def ensure_store_schema(
    client: Any,
    database: str = DEFAULT_DATABASE,
    *,
    include_ingest_tables: bool = True,
) -> list[str]:
    """Create database and all four store tables idempotently (plus ingest tables if requested).

    Never drops or alters existing tables. Returns the list of store table names ensured.
    """
    db = validate_database_name(database)
    if include_ingest_tables:
        ensure_ingest_schema(client, db)
    else:
        client.command(f"CREATE DATABASE IF NOT EXISTS {db}")

    ensured: list[str] = []
    for table_name in ("cases", "pipeline_runs", "lead_decisions", "truth"):
        validate_table_name(table_name)
        client.command(STORE_TABLE_DDLS[table_name].format(db=db))
        ensured.append(table_name)
    return ensured


def drop_partition(
    client: Any,
    database: str,
    table: str,
    partition_key: str,
    *,
    allow_ingest_tables: bool = False,
) -> None:
    """Idempotently drop one validated partition (`dataset_id` or `run_id`) from an allowlisted table."""
    db = validate_database_name(database)
    tbl = validate_table_name(table, allow_ingest_tables=allow_ingest_tables)
    pkey = validate_partition_key(partition_key, field_name="partition_key")
    # Partition key is strictly validated to [A-Za-z0-9._-] with no quotes or metacharacters.
    client.command(f"ALTER TABLE {db}.{tbl} DROP PARTITION '{pkey}'")


def fetch_table_row_counts(
    client: Any,
    database: str = DEFAULT_DATABASE,
    *,
    tables: tuple[str, ...] | None = None,
) -> dict[str, int]:
    """Return exact row counts for allowlisted tables in `database`."""
    db = validate_database_name(database)
    target_tables = tables or tuple(sorted(STORE_TABLES))
    counts: dict[str, int] = {}
    for tbl in target_tables:
        if tbl not in ALL_KNOWN_TABLES:
            raise ValueError(f"Unknown table requested: {tbl!r}")
        row = client.query(f"SELECT count() FROM {db}.{tbl}").first_row
        counts[tbl] = int(row[0]) if row else 0
    return counts


def main() -> int:
    """CLI entrypoint to idempotently create all store tables and print current row counts."""
    parser = argparse.ArgumentParser(description="Create ClickHouse pipeline store schema idempotently.")
    parser.add_argument("--database", default=DEFAULT_DATABASE, help="ClickHouse database name.")
    args = parser.parse_args()

    db = validate_database_name(args.database)
    client = get_store_client()
    ensured = ensure_store_schema(client, db, include_ingest_tables=True)
    counts = fetch_table_row_counts(client, db, tables=tuple(ensured))
    print(f"Ensured store schema in database '{db}':")
    for tbl in ensured:
        print(f"  - {db}.{tbl}: {counts[tbl]:,} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
