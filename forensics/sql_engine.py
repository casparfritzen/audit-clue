"""Read-only SQL entry points for the scanner; every query runs in ClickHouse (see `forensics.ch_engine`)."""

from __future__ import annotations

import datetime as dt
import json
import decimal
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from forensics.ch_engine import ClickHouseConnection, find_ledger_path, open_ledger_connection
from forensics.config import WORKTREE_PRACTICE_FALLBACK_DIR
from forensics.ledger_roles import resolve_ledger_roles
from forensics.records_parser import RAW_DATA_DIR, load_records

try:
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:
    pass

_CONNECTION_CACHE: dict[str, ClickHouseConnection] = {}
_CACHE_LOCK = threading.RLock()

_FORBIDDEN_KEYWORDS_RE = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|"
    r"COPY|EXPORT|IMPORT|PRAGMA|CALL|INSTALL|LOAD|SET|GRANT|REVOKE|"
    r"EXECUTE|MERGE|VACUUM|SYSTEM"
    r")\b",
    flags=re.IGNORECASE,
)

_FORBIDDEN_FUNCTIONS_RE = re.compile(
    r"\b("
    r"read_csv|read_csv_auto|read_parquet|read_json|read_json_auto|"
    r"read_text|read_blob|glob|httpfs|getenv|system|"
    r"url|s3|s3Cluster|remote|remoteSecure|cluster|clusterAllReplicas|hdfs|file|mysql|postgresql|sqlite|odbc|jdbc|"
    r"executable|azureBlobStorage|gcs|iceberg|deltaLake|hudi|input|mongodb|redis|dictionary|merge|"
    r"fileCluster|urlCluster|loop|generateRandom"
    r")\b",
    flags=re.IGNORECASE,
)
_SAFE_CH_DB_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _strip_sql_comments_and_strings(sql: str) -> tuple[str, str]:
    """Return (comment_stripped_sql, string_and_comment_stripped_sql)."""
    no_comments = re.sub(r"/\*[\s\S]*?\*/", " ", sql)
    no_comments = re.sub(r"--[^\n]*", " ", no_comments)
    no_strings = re.sub(r"'(?:''|[^'])*'", "''", no_comments)
    return no_comments.strip(), no_strings.strip()


def _validate_readonly_sql(sql: str) -> str:
    """Ensure SQL is a single read-only SELECT or WITH statement."""
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("SQL query must be a non-empty string.")

    cleaned, stripped = _strip_sql_comments_and_strings(sql)
    if not cleaned:
        raise ValueError("SQL query is empty after stripping comments.")

    # Reject multiple statements while allowing a single trailing semicolon.
    stripped_no_trailing = stripped.rstrip("; \t\r\n")
    if ";" in stripped_no_trailing:
        raise ValueError("Multiple SQL statements are not allowed.")

    cleaned_final = cleaned.rstrip("; \t\r\n")
    first_word_match = re.match(r"^\s*([A-Za-z_]+)", stripped_no_trailing)
    first_word = first_word_match.group(1).upper() if first_word_match else ""
    if first_word not in ("SELECT", "WITH"):
        raise ValueError(f"Only read-only SELECT or WITH queries are permitted (got {first_word or 'UNKNOWN'}).")

    forbidden = _FORBIDDEN_KEYWORDS_RE.search(stripped_no_trailing)
    if forbidden:
        raise ValueError(f"Forbidden SQL keyword in read-only query: {forbidden.group(1).upper()}")

    forbidden_fn = _FORBIDDEN_FUNCTIONS_RE.search(stripped_no_trailing)
    if forbidden_fn:
        raise ValueError(f"Forbidden SQL function/identifier in read-only query: {forbidden_fn.group(1)}")

    return cleaned_final


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _record_tables(records: dict[str, Any]) -> dict[str, tuple[list[str], list[dict[str, Any]]]]:
    """Select the parsed record tables the scanner joins, with their fixed column lists."""
    tb_rows: list[dict[str, Any]] = []
    for period, period_rows in sorted(records["trial_balances"].items()):
        for r in period_rows:
            tb_rows.append({"Period": period, **r})
    return {
        "staff": (["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"], records["staff"]),
        "suppliers": (["Supplier ID", "Name", "Category", "City"], records["suppliers"]),
        "customers": (["Customer ID", "Name", "City"], records["customers"]),
        "disclosures": (
            ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature", "employee_name", "person_id"],
            records["disclosures"],
        ),
        "delegations": (
            ["From", "To", "Valid from", "Valid to", "Scope", "from_name", "from_id", "to_name", "to_id"],
            records["delegations"],
        ),
        "authority_matrix": (["Role", "Title", "Approval limit", "Scope"], records["authority_matrix"]),
        "access_rights": (["Role", "Title", "Right"], records["access_rights"]),
        "item_master": (
            ["Item", "Description", "Unit", "Standard cost", "Stocked at", "Reorder quantity"],
            records["item_master"],
        ),
        "opening_items": (
            ["Type", "Party", "Document", "Document date", "Amount", "Settled by"],
            records["opening_items"],
        ),
        "tax_filings": ([], records["tax_filings"]),
        "share_register": ([], records["share_register"]),
        "chart_of_accounts": ([], records["chart_of_accounts"]),
        "trial_balance": (
            ["Period", "Account", "Opening balance", "Debits", "Credits", "Closing balance"],
            tb_rows,
        ),
    }


def read_ledger_profile(con: Any) -> dict[str, Any]:
    """Return the resolved input schema of the case ledger behind `con`."""
    profile = getattr(con, "ledger_profile", None)
    if profile is None and hasattr(con, "_connection"):
        profile = getattr(con._connection, "ledger_profile", None)
    if profile:
        return profile
    return json.loads(con.execute("SELECT profile FROM ledger_input_profile").fetchone()[0])


def dataset_ledger_path(dataset: str) -> Path:
    """Locate the ledger file of a dataset under the raw data directory."""
    dataset_path = RAW_DATA_DIR / dataset
    if dataset == "practice" and not dataset_path.is_dir():
        dataset_path = WORKTREE_PRACTICE_FALLBACK_DIR
    return find_ledger_path(dataset_path)


def get_ledger_connection(dataset: str = "practice") -> ClickHouseConnection:
    """Return the cached ClickHouse session for a dataset's ledger, records and role functions."""
    with _CACHE_LOCK:
        cached = _CONNECTION_CACHE.get(dataset)
        if cached is not None:
            return cached
        ledger_path = dataset_ledger_path(dataset)
        records = load_records(dataset)
        con = open_ledger_connection(ledger_path, _record_tables(records))
        resolve_ledger_roles(con, records["chart_of_accounts"])
        _CONNECTION_CACHE[dataset] = con
        return con


def _try_clickhouse_query(dataset: str, sql: str) -> dict[str, Any] | None:
    host = os.getenv("CLICKHOUSE_HOST", "").strip()
    if not host:
        return None

    try:
        import clickhouse_connect
    except ImportError:
        return None

    port_raw = os.getenv("CLICKHOUSE_PORT", "8443").strip() or "8443"
    user = os.getenv("CLICKHOUSE_USER", "default").strip() or "default"
    password = os.getenv("CLICKHOUSE_PASSWORD", "")
    secure_raw = os.getenv("CLICKHOUSE_SECURE", "true").strip().lower()
    secure = secure_raw not in {"0", "false", "no", "off"}

    t0 = time.perf_counter()
    try:
        client = clickhouse_connect.get_client(
            host=host,
            port=int(port_raw),
            username=user,
            password=password,
            secure=secure,
            connect_timeout=5,
            send_receive_timeout=15,
        )
        database = os.getenv("CLICKHOUSE_DATABASE", "").strip()
        if database:
            if not _SAFE_CH_DB_RE.fullmatch(database):
                raise ValueError("Invalid CLICKHOUSE_DATABASE identifier.")
            client.database = database
        result = client.query(sql)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        columns = list(result.column_names)
        rows = [
            {col: _json_safe(val) for col, val in zip(columns, row)}
            for row in result.result_rows
        ]
        return {
            "engine": "clickhouse",
            "latency_ms": latency_ms,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
        }
    except Exception:
        return None


def query_sql(dataset: str, sql: str) -> dict[str, Any]:
    """Execute a read-only SELECT/WITH query on the shared ClickHouse tables, else on the case database."""
    validated_sql = _validate_readonly_sql(sql)

    ch_res = _try_clickhouse_query(dataset, validated_sql)
    if ch_res is not None:
        return ch_res

    con = get_ledger_connection(dataset)
    t0 = time.perf_counter()
    cur = con.cursor()
    try:
        rel = cur.execute(validated_sql)
        columns = [desc[0] for desc in (cur.description or [])]
        raw_rows = rel.fetchall()
    finally:
        cur.close()

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    rows = [
        {col: _json_safe(val) for col, val in zip(columns, row)}
        for row in raw_rows
    ]
    return {
        "engine": "clickhouse-case",
        "latency_ms": latency_ms,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
    }
