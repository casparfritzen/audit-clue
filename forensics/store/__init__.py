"""ClickHouse system-of-record store for Audit Clue cases, pipeline runs, and scan analytics.

Overview:
    Provides schema management, gym/real case ingestion, pipeline run and lead decision
    recording, parameterized analytical queries with a hold-out truth guard, and a
    ClickHouse-backed scan aggregation backend over the shared `audit_clue` database.

Use Cases:
    - Tracking hill-climb progress across tuning cases and real Practice/Final runs.
    - Enforcing strict separation of hold-out ground truth unless `final_check=True`.
    - Benchmarking and serving heavy forensic ledger aggregations at 1M-row scale.
"""

from __future__ import annotations

from forensics.store.config import (
    ALLOWED_CASE_ROLES,
    ALLOWED_KEPT_STATES,
    ALLOWED_OUTCOMES,
    ALLOWED_TRUTH_KINDS,
    ALLOWED_VERDICTS,
    DEFAULT_DATABASE,
    STORE_TABLES,
)

__all__ = [
    "ALLOWED_CASE_ROLES",
    "ALLOWED_KEPT_STATES",
    "ALLOWED_OUTCOMES",
    "ALLOWED_TRUTH_KINDS",
    "ALLOWED_VERDICTS",
    "DEFAULT_DATABASE",
    "STORE_TABLES",
]
