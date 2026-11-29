"""Unit and live-smoke tests for `forensics.store`.

Overview:
    Verifies SQL construction, identifier allowlists, query parameterization, the hold-out
    truth access guard, scorecard-to-rows mapping, and truth.json parsing completely offline
    using a mocked ClickHouse client. Includes one live ClickHouse smoke test that is
    automatically skipped unless ClickHouse credentials are present in the environment.

Use Cases:
    - Running offline CI / pre-push validation (`pytest forensics/store/tests -q`).
    - Running live ClickHouse Cloud verification when `CLICKHOUSE_HOST` (or `CLICKHOUSE_URL`)
      and `CLICKHOUSE_PASSWORD` are set.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

# Capture live ClickHouse env presence before forensics.sql_engine's load_dotenv() runs.
_LIVE_CLICKHOUSE_ENV_SET: bool = bool(
    (os.environ.get("CLICKHOUSE_HOST", "").strip() or os.environ.get("CLICKHOUSE_URL", "").strip())
    and os.environ.get("CLICKHOUSE_PASSWORD", "").strip()
)

from forensics.store.config import (
    DEFAULT_DATABASE,
    NAMED_QUERIES,
    validate_database_name,
    validate_partition_key,
    validate_table_name,
)
from forensics.store.ingest_case import (
    HoldoutTruthAccessError,
    default_gym_dataset_id,
    load_case_metadata,
    parse_truth_rows,
    read_truth,
)
from forensics.store.queries import build_query_spec, run_named_query
from forensics.store.record_run import (
    build_lead_decision_rows,
    build_pipeline_run_row,
    extract_decisions_from_sources,
    record_run,
)
from forensics.store.scan_backend import (
    build_approver_over_authority_limit_sql,
    build_duplicate_vendor_payments_sql,
    build_payroll_after_final_pay_sql,
)
from forensics.store.schema import STORE_TABLE_COLUMNS, drop_partition, ensure_store_schema


class _FakeResult:
    """Minimal mock of clickhouse_connect QueryResult."""

    def __init__(self, columns: list[str], rows: list[tuple[Any, ...]]) -> None:
        self.column_names = columns
        self.result_rows = rows

    @property
    def first_row(self) -> tuple[Any, ...] | None:
        return self.result_rows[0] if self.result_rows else None


class _FakeClient:
    """Offline mock ClickHouse client recording commands, queries, and inserts."""

    def __init__(self, query_handler: Any = None) -> None:
        self.commands: list[str] = []
        self.queries: list[tuple[str, dict[str, Any] | None]] = []
        self.inserts: list[tuple[str, list[list[Any]], list[str]]] = []
        self._query_handler = query_handler

    def command(self, sql: str) -> None:
        self.commands.append(sql)

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> _FakeResult:
        self.queries.append((sql, parameters))
        if self._query_handler is not None:
            return self._query_handler(sql, parameters)
        return _FakeResult([], [])

    def insert(self, table: str, data: list[list[Any]], column_names: list[str]) -> None:
        self.inserts.append((table, data, list(column_names)))


# ---------------------------------------------------------------------------
# 1. Identifier validation & SQL construction
# ---------------------------------------------------------------------------


def test_identifier_allowlists_reject_injection() -> None:
    """Database, table, and partition validators reject SQL metacharacters and unknown tables."""
    assert validate_database_name("audit_clue") == "audit_clue"
    assert validate_table_name("pipeline_runs") == "pipeline_runs"
    assert validate_table_name("ledger", allow_ingest_tables=True) == "ledger"
    assert validate_partition_key("gym-inject-101") == "gym-inject-101"

    with pytest.raises(ValueError):
        validate_database_name("audit_clue; DROP TABLE ledger")
    with pytest.raises(ValueError):
        validate_table_name("ledger", allow_ingest_tables=False)
    with pytest.raises(ValueError):
        validate_table_name("evil_table", allow_ingest_tables=True)
    with pytest.raises(ValueError):
        validate_partition_key("practice'; DROP TABLE ledger; --")
    with pytest.raises(ValueError):
        validate_partition_key("../escape")


def test_ensure_store_schema_creates_four_mergetree_tables() -> None:
    """Schema setup creates all four store tables idempotently without dropping existing tables."""
    client = _FakeClient()
    ensured = ensure_store_schema(client, "audit_clue", include_ingest_tables=False)
    assert ensured == ["cases", "pipeline_runs", "lead_decisions", "truth"]
    assert client.commands[0] == "CREATE DATABASE IF NOT EXISTS audit_clue"
    ddl_cmds = client.commands[1:]
    assert len(ddl_cmds) == 4
    for tbl, cmd in zip(ensured, ddl_cmds):
        assert f"CREATE TABLE IF NOT EXISTS audit_clue.{tbl}" in cmd
        assert "ENGINE = MergeTree()" in cmd
        assert "PARTITION BY" in cmd
        assert "ORDER BY" in cmd
        assert "DROP TABLE" not in cmd


def test_drop_partition_uses_validated_identifiers() -> None:
    """drop_partition drops only the single validated partition on an allowlisted table."""
    client = _FakeClient()
    drop_partition(client, "audit_clue", "pipeline_runs", "run-001")
    assert client.commands == ["ALTER TABLE audit_clue.pipeline_runs DROP PARTITION 'run-001'"]


# ---------------------------------------------------------------------------
# 2. Query parameterization (Aikido SQL injection defense)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("query_name", NAMED_QUERIES)
def test_named_queries_parameterize_untrusted_values(query_name: str) -> None:
    """Hostile label strings never appear interpolated into SQL; they stay in parameters."""
    hostile = "x' OR '1'='1'; DROP TABLE audit_clue.ledger; --"
    kwargs: dict[str, Any] = {"database": "audit_clue"}
    if query_name == "compare":
        kwargs["label_a"] = hostile
        kwargs["label_b"] = "clean-label"
    elif query_name in {"by_family", "fooled_by", "gate_blocks"}:
        kwargs["label"] = hostile

    sql, params = build_query_spec(query_name, **kwargs)
    assert hostile not in sql
    assert "DROP TABLE" not in sql
    if query_name == "compare":
        assert params["label_a"] == hostile
        assert "{label_a:String}" in sql
        assert "{label_b:String}" in sql
    elif query_name in {"by_family", "fooled_by", "gate_blocks"}:
        assert params["label"] == hostile
        assert "{label:String}" in sql


def test_scan_backend_sql_builders_are_parameterized() -> None:
    """All three ClickHouse scan aggregation SQL builders bind dataset via `{ds:String}`."""
    sql1, p1 = build_duplicate_vendor_payments_sql(database="audit_clue", dataset="scale10")
    sql2, p2 = build_payroll_after_final_pay_sql(database="audit_clue", dataset="scale10")
    sql3, p3 = build_approver_over_authority_limit_sql(database="audit_clue", dataset="scale10")

    for sql, params in ((sql1, p1), (sql2, p2), (sql3, p3)):
        assert "{ds:String}" in sql
        assert "'scale10'" not in sql
        assert params["ds"] == "scale10"

    assert "{max_gap_days:Int32}" in sql1
    assert "{min_exposure:Float64}" in sql1
    assert "{tol:Float64}" in sql3

    with pytest.raises(ValueError):
        build_duplicate_vendor_payments_sql(database="audit_clue", dataset="bad;id")


# ---------------------------------------------------------------------------
# 3. Hold-out truth guard
# ---------------------------------------------------------------------------


def test_holdout_truth_guard_blocks_unless_final_check() -> None:
    """Every truth reader refuses hold-out truth unless `final_check=True`."""

    def _handler(sql: str, params: dict[str, Any] | None) -> _FakeResult:
        if "FROM audit_clue.cases" in sql and params and params.get("ds") == "gym-adversary-101":
            return _FakeResult(["role"], [("holdout",)])
        if "FROM audit_clue.cases" in sql and params and params.get("ds") == "gym-inject-101":
            return _FakeResult(["role"], [("tuning",)])
        if "FROM audit_clue.cases" in sql and params and params.get("ds") == "gym-unknown":
            return _FakeResult(["role"], [])
        return _FakeResult(
            ["dataset_id", "person", "employee_id", "kind", "family", "entry_numbers"],
            [("gym-adversary-101", "Jane Doe", "123456", "culprit", "dup_inv", ["GJ-2024-0001"])],
        )

    client = _FakeClient(query_handler=_handler)

    # Hold-out blocked by default
    with pytest.raises(HoldoutTruthAccessError):
        read_truth(client, "gym-adversary-101", database="audit_clue")

    # Unknown/unregistered dataset also blocked (fail-closed)
    with pytest.raises(HoldoutTruthAccessError):
        read_truth(client, "gym-unknown", database="audit_clue")

    # Tuning allowed without final_check
    rows_tuning = read_truth(client, "gym-inject-101", database="audit_clue")
    assert len(rows_tuning) == 1

    # Hold-out allowed only when final_check=True
    rows_holdout = read_truth(client, "gym-adversary-101", final_check=True, database="audit_clue")
    assert len(rows_holdout) == 1
    assert rows_holdout[0]["person"] == "Jane Doe"

    # Bulk read without final_check excludes holdout via parameter
    read_truth(client, None, database="audit_clue")
    last_sql, last_params = client.queries[-1]
    assert "c.role != {blocked_role:String}" in last_sql
    assert last_params == {"blocked_role": "holdout"}


def test_named_queries_exclude_holdout_unless_final_check() -> None:
    """Named queries reject explicit `role='holdout'` and exclude holdout rows by default."""
    with pytest.raises(HoldoutTruthAccessError):
        build_query_spec("by_family", role="holdout", final_check=False)

    sql_default, params_default = build_query_spec("by_family", final_check=False)
    assert params_default["blocked_role"] == "holdout"
    assert "{blocked_role:String}" in sql_default

    sql_final, params_final = build_query_spec("by_family", role="holdout", final_check=True)
    assert params_final["role_filter"] == "holdout"
    assert "{role_filter:String}" in sql_final


# ---------------------------------------------------------------------------
# 4. Scorecard & decisions mapping (`record_run`)
# ---------------------------------------------------------------------------


def test_scorecard_and_decisions_mapping() -> None:
    """Scorecard + per-lead decisions (including gate-blocked rows) map cleanly to ClickHouse rows."""
    scorecard = {
        "dataset": "practice",
        "generated_at": "2026-11-28T16:52:14.376090+00:00",
        "culprits_found": 1,
        "culprits_total": 6,
        "wrong_accusations": 3,
        "metered_pbc_units": 22,
        "units_per_correct_culprit": 22.0,
        "runtime_seconds": 499.7,
        "per_lead_outcomes": [
            {
                "rank": 1,
                "lead_id": "lead-001",
                "typology": "duplicate_double_paid_invoice",
                "entity_name": "Vexford Security LLC",
                "entries_pulled": ["GJ-2025-0033450"],
                "units_spent": 1,
                "verdict": "accused_correct",
                "accusation_correct": True,
                "accused_person": "Callum E. Northwood",
                "accused_employee_id": "685615",
                "confidence": 0.99,
            },
            {
                "rank": 2,
                "lead_id": "lead-005",
                "typology": "expense_threshold_structuring",
                "entity_name": "Leslie K. Dunman",
                "entries_pulled": ["GJ-2025-0036054"],
                "units_spent": 1,
                "verdict": "accused_wrong",
                "accusation_correct": False,
                "accused_person": "Leslie K. Dunman",
                "accused_employee_id": "428802",
                "confidence": 0.98,
            },
            {
                "rank": 3,
                "lead_id": "lead-006",
                "typology": "expense_threshold_structuring",
                "entity_name": "Kenji D. Oakley",
                "entries_pulled": ["GJ-2025-0002974"],
                "units_spent": 1,
                "new_decision": "cleared",
                "blocked_rules": ["POLICY_DAILY_ALLOWANCE"],
                "reasons": ["Claim under $500 daily allowance policy"],
                "matches_truth": "blocked_wrong",
                "model_confidence": 0.92,
            },
            {
                "rank": 16,
                "lead_id": "lead-016",
                "typology": "supplier_price_drift",
                "verdict": "not_run",
                "units_spent": 0,
            },
        ],
    }

    run_row, summary = build_pipeline_run_row(
        scorecard,
        label="baseline round one",
        dataset_id="practice",
        kept="baseline",
        run_id="practice-baseline-test",
        generator="cortea",
        seed=0,
        git_commit="abc1234",
        branch="caspar/clickhouse-store",
    )
    assert len(run_row) == len(STORE_TABLE_COLUMNS["pipeline_runs"])
    assert summary["culprits_found"] == 1
    assert summary["planted"] == 6
    assert summary["wrong_accusations"] == 3
    assert summary["document_units"] == 22
    assert summary["precision"] == 0.25
    assert summary["recall"] == 0.1667
    assert summary["units_per_culprit"] == 22.0

    decisions = extract_decisions_from_sources(scorecard)
    assert len(decisions) == 3  # not_run skipped
    dec_rows = build_lead_decision_rows(decisions, run_id="practice-baseline-test", dataset_id="practice")
    assert len(dec_rows) == 3
    assert len(dec_rows[0]) == len(STORE_TABLE_COLUMNS["lead_decisions"])

    # Row 0: accused_correct -> accuse / correct
    assert dec_rows[0][8] == "accuse"
    assert dec_rows[0][13] == "correct"
    # Row 1: accused_wrong -> accuse / wrong
    assert dec_rows[1][8] == "accuse"
    assert dec_rows[1][13] == "wrong"
    # Row 2: blocked by gate -> blocked / correct with gate rule and reason
    assert dec_rows[2][8] == "blocked"
    assert dec_rows[2][9] == "POLICY_DAILY_ALLOWANCE"
    assert "daily allowance" in dec_rows[2][10]
    assert dec_rows[2][13] == "correct"

    # End-to-end record_run against mocked client
    client = _FakeClient()
    res = record_run(
        scorecard,
        label="baseline round one",
        dataset_id="practice",
        kept="baseline",
        run_id="practice-baseline-test",
        client=client,
        database="audit_clue",
    )
    assert res["lead_decisions_inserted"] == 3
    assert any("DROP PARTITION 'practice-baseline-test'" in c for c in client.commands)
    inserted_tables = [tbl for tbl, _, _ in client.inserts]
    assert inserted_tables == ["audit_clue.pipeline_runs", "audit_clue.lead_decisions"]


# ---------------------------------------------------------------------------
# 5. Gym case metadata & truth parsing
# ---------------------------------------------------------------------------


def test_gym_case_metadata_and_truth_parsing(tmp_path: Path) -> None:
    """load_case_metadata and parse_truth_rows conform to docs/GYM_CONTRACT.md."""
    (tmp_path / "case.json").write_text(
        json.dumps(
            {
                "generator": "inject",
                "seed": 101,
                "company": "Test Corp",
                "fiscal_year": 2024,
                "ledger_lines": 107957,
                "planted_culprits": 1,
                "planted_lookalikes": 1,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "truth.json").write_text(
        json.dumps(
            {
                "generator": "inject",
                "seed": 101,
                "culprits": [
                    {
                        "person": "Alice Smith",
                        "employee_id": "100001",
                        "scheme_family": "bank_detail_diversion",
                        "entry_numbers": ["GJ-2024-0001"],
                    }
                ],
                "lookalikes": [
                    {
                        "person": "Bob Jones",
                        "employee_id": "100002",
                        "lookalike_family": "policy_travel_allowance",
                        "entry_numbers": ["GJ-2024-0002"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    meta = load_case_metadata(tmp_path, role="tuning")
    assert meta["dataset_id"] == default_gym_dataset_id("inject", 101)
    assert meta["role"] == "tuning"
    assert meta["company"] == "Test Corp"

    truth_rows = parse_truth_rows(tmp_path, meta["dataset_id"])
    assert len(truth_rows) == 2
    assert truth_rows[0] == [
        "gym-inject-101",
        "Alice Smith",
        "100001",
        "culprit",
        "bank_detail_diversion",
        ["GJ-2024-0001"],
    ]
    assert truth_rows[1] == [
        "gym-inject-101",
        "Bob Jones",
        "100002",
        "lookalike",
        "policy_travel_allowance",
        ["GJ-2024-0002"],
    ]


# ---------------------------------------------------------------------------
# 6. Live ClickHouse Cloud smoke test (skipped unless env vars are set)
# ---------------------------------------------------------------------------


def _has_live_clickhouse_env() -> bool:
    """Return True if ClickHouse Cloud credentials were set in the process environment."""
    return _LIVE_CLICKHOUSE_ENV_SET


@pytest.mark.skipif(
    not _has_live_clickhouse_env(),
    reason="ClickHouse env vars (CLICKHOUSE_HOST/URL and CLICKHOUSE_PASSWORD) not set",
)
def test_live_clickhouse_smoke() -> None:
    """Live smoke test verifying store schema, hillclimb query, and hold-out truth guard."""
    from forensics.store.schema import fetch_table_row_counts, get_store_client

    client = get_store_client()
    counts = fetch_table_row_counts(client, DEFAULT_DATABASE)
    assert counts["cases"] >= 1
    assert counts["pipeline_runs"] >= 1
    assert counts["lead_decisions"] >= 1

    hc = run_named_query("hillclimb", client=client, database=DEFAULT_DATABASE)
    assert hc["elapsed_ms"] < 2000.0
    assert any(r["label"] == "baseline round one" for r in hc["rows"])

    # If hold-out gym-adversary-101 is loaded, verify guard refuses without final_check=True
    role_row = client.query(
        f"SELECT role FROM {DEFAULT_DATABASE}.cases WHERE dataset_id = {{ds:String}} LIMIT 1",
        parameters={"ds": "gym-adversary-101"},
    ).first_row
    if role_row and str(role_row[0]) == "holdout":
        with pytest.raises(HoldoutTruthAccessError):
            read_truth(client, "gym-adversary-101", database=DEFAULT_DATABASE)
        allowed = read_truth(client, "gym-adversary-101", final_check=True, database=DEFAULT_DATABASE)
        assert len(allowed) >= 1
