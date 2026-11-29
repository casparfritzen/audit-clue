"""Centralized configuration and identifier allowlists for the ClickHouse pipeline store.

Overview:
    Holds every database name, table allowlist, role/verdict enum, partition-key validation
    pattern, and scan aggregation threshold for `forensics.store` in one place so all SQL
    identifiers come exclusively from vetted constants and no magic strings leak across modules.

Use Cases:
    - Validating database, table, and partition identifiers before any DDL/DML statement
      (ensuring zero SQL injection risk for Aikido static analysis).
    - Centralizing default database names, batch sizes, and scan comparison tolerances.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from evals.clickhouse_ingest import DEFAULT_DATABASE as INGEST_DEFAULT_DATABASE
from evals.clickhouse_ingest import TABLE_DDLS as INGEST_TABLE_DDLS

# Database configuration
DEFAULT_DATABASE: str = os.environ.get("CLICKHOUSE_DATABASE", "").strip() or INGEST_DEFAULT_DATABASE
ALLOWED_DATABASE_RE: re.Pattern[str] = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$")

# Safe partition key regex (dataset_id and run_id): strictly alphanumeric plus . _ -
SAFE_PARTITION_KEY_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

# Allowlisted tables owned by forensics.store
STORE_TABLES: frozenset[str] = frozenset(
    {
        "cases",
        "pipeline_runs",
        "lead_decisions",
        "truth",
    }
)

# Allowlisted tables created by evals/clickhouse_ingest.py (never altered or dropped by store)
INGEST_TABLES: frozenset[str] = frozenset(INGEST_TABLE_DDLS.keys())

# Combined allowlist of all recognized tables in `audit_clue`
ALL_KNOWN_TABLES: frozenset[str] = STORE_TABLES | INGEST_TABLES

# Allowed enum values for typed columns
ALLOWED_CASE_ROLES: frozenset[str] = frozenset({"tuning", "holdout", "real"})
ALLOWED_KEPT_STATES: frozenset[str] = frozenset({"kept", "reverted", "baseline"})
ALLOWED_VERDICTS: frozenset[str] = frozenset({"accuse", "clear", "blocked"})
ALLOWED_OUTCOMES: frozenset[str] = frozenset({"correct", "wrong", "unknown"})
ALLOWED_TRUTH_KINDS: frozenset[str] = frozenset({"culprit", "lookalike"})

# Named query registry allowlist
NAMED_QUERIES: tuple[str, ...] = (
    "hillclimb",
    "by_family",
    "fooled_by",
    "units_per_conviction",
    "gate_blocks",
    "compare",
)

# Batching and scan backend defaults
INSERT_BATCH_SIZE: int = 25_000
DUP_INVOICE_MAX_GAP_DAYS: int = 45
DUP_INVOICE_MIN_EXPOSURE: float = 500.0
AUTHORITY_LIMIT_TOLERANCE: float = 0.05

# Default paths for local repo / worktree artifacts
APP_ROOT: Path = Path(__file__).resolve().parent.parent.parent
DEFAULT_RAW_DATA_DIR: Path = APP_ROOT / "raw_data"

# Practice real case metadata for `cases` table registration
PRACTICE_CASE_METADATA: dict[str, object] = {
    "dataset_id": "practice",
    "generator": "cortea",
    "seed": 0,
    "role": "real",
    "company": "Anron Manufacturing",
    "fiscal_year": 2025,
    "ledger_lines": 107_930,
    "planted_culprits": 6,
    "planted_lookalikes": 0,
}


def validate_database_name(database: str) -> str:
    """Validate and return a safe ClickHouse database identifier."""
    db = str(database or "").strip()
    if not ALLOWED_DATABASE_RE.match(db):
        raise ValueError(f"Invalid ClickHouse database identifier: {database!r}")
    return db


def validate_table_name(table: str, *, allow_ingest_tables: bool = False) -> str:
    """Validate that a table name belongs to the fixed allowlist."""
    allowed = ALL_KNOWN_TABLES if allow_ingest_tables else STORE_TABLES
    if table not in allowed:
        raise ValueError(f"Table {table!r} is not in the fixed allowlist {sorted(allowed)}")
    return table


def validate_partition_key(value: str, *, field_name: str = "partition_key") -> str:
    """Validate a dataset_id or run_id partition value against the strict safe regex."""
    cleaned = str(value or "").strip()
    if not SAFE_PARTITION_KEY_RE.match(cleaned):
        raise ValueError(
            f"Invalid {field_name} {value!r}: must match {SAFE_PARTITION_KEY_RE.pattern}"
        )
    return cleaned
