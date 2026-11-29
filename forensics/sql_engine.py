"""Read-only SQL query engine backed by ClickHouse Cloud or local DuckDB fallback."""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import json
import decimal
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import duckdb

from forensics.case_schema import LEDGER_FIELDS, REQUIRED_LEDGER_FIELDS, resolve_headers
from forensics.config import DUCKDB_CSV_SAMPLE_SIZE, WORKTREE_PRACTICE_FALLBACK_DIR
from forensics.ledger_roles import resolve_ledger_roles
from forensics.records_parser import RAW_DATA_DIR, load_records

try:
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:
    pass

_DUCKDB_CACHE: dict[str, duckdb.DuckDBPyConnection] = {}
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
    r"url|s3|remote|hdfs|file|mysql|postgresql|sqlite|odbc|jdbc"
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


def _quote_identifier(value: str) -> str:
    """Escape a case-supplied column name for use as a DuckDB identifier."""
    return '"' + value.replace('"', '""') + '"'


def _create_string_table(con: duckdb.DuckDBPyConnection, table_name: str, rows: list[dict[str, Any]], columns: list[str] | None = None) -> None:
    """Create a record table with quoted identifiers and bound values."""
    table = _quote_identifier(table_name)
    if not rows:
        cols = columns or ["_empty"]
        col_defs = ", ".join(f"{_quote_identifier(col)} VARCHAR" for col in cols)
        con.execute(f'CREATE TABLE {table} ({col_defs})')
        return

    cols = columns or list(rows[0].keys())
    col_defs = ", ".join(f"{_quote_identifier(col)} VARCHAR" for col in cols)
    con.execute(f'CREATE TABLE {table} ({col_defs})')
    placeholders = ", ".join(["?"] * len(cols))
    payload = [[str(row.get(col, "")) if row.get(col) is not None else "" for col in cols] for row in rows]
    con.executemany(f'INSERT INTO {table} VALUES ({placeholders})', payload)



_DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d")
_AMOUNT_COLUMNS = ("Debit", "Credit")


def normalize_ledger_types(
    con: Any, table: str = "ledger", *, date_profile: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Force the ledger's date and amount columns to real DATE / DOUBLE types.

    DuckDB's CSV type sniffing works on a sample and can leave "Posting date" (or the
    amount columns) as text on a ledger it has not seen before, which breaks every
    detector that does date maths. This picks the date format that parses the most
    rows, tries it first on each value, and converts unknown dates to NULL. Returns {column: action} for logging.
    """
    actions: dict[str, str] = {}
    quoted_table = _quote_identifier(table)
    types = {row[0]: str(row[1]).upper() for row in con.execute(f'DESCRIBE {quoted_table}').fetchall()}

    if "Posting date" in types and not types["Posting date"].startswith(("DATE", "TIMESTAMP")):
        counts = ", ".join("COUNT(try_strptime(raw_date, ?))" for _ in _DATE_FORMATS)
        total, *matches = con.execute(
            f"""SELECT COUNT(raw_date), {counts}
                FROM (SELECT NULLIF(TRIM(CAST("Posting date" AS VARCHAR)), '') AS raw_date
                      FROM {quoted_table})""",
            list(_DATE_FORMATS),
        ).fetchone()
        best_ok = max(matches)
        candidates = [fmt for fmt, count in zip(_DATE_FORMATS, matches) if count == best_ok and count]
        best_fmt = candidates[0] if candidates else None
        if date_profile is not None:
            date_profile.update(
                posting_date_format=best_fmt,
                posting_date_format_candidates=candidates,
                posting_date_format_ambiguous=len(candidates) > 1,
                posting_date_unparsed_count=total - best_ok,
            )
        raw_date = 'TRIM(CAST("Posting date" AS VARCHAR))'
        formats = ([best_fmt] if best_fmt else []) + [fmt for fmt in _DATE_FORMATS if fmt != best_fmt]
        date_expr = (
            f"COALESCE(TRY_CAST(try_strptime({raw_date}, {formats}) AS DATE), "
            f"TRY_CAST({raw_date} AS DATE))"
        )
        con.execute(f'ALTER TABLE {quoted_table} ALTER "Posting date" TYPE DATE USING {date_expr}')
        parsed = con.execute(f'SELECT COUNT("Posting date") FROM {quoted_table}').fetchone()[0]
        actions["Posting date"] = f"parsed as {best_fmt} ({parsed}/{total} rows, {total - parsed} unparseable)"
        if date_profile is not None:
            date_profile["posting_date_unparsed_count"] = total - parsed

    for col in _AMOUNT_COLUMNS:
        if col in types and not any(t in types[col] for t in ("DOUBLE", "DECIMAL", "FLOAT", "INT", "REAL", "NUMERIC")):
            con.execute(
                f'ALTER TABLE {quoted_table} ALTER "{col}" TYPE DOUBLE '
                f'USING TRY_CAST(REPLACE(REPLACE(TRIM(CAST("{col}" AS VARCHAR)), \',\', \'\'), \'$\', \'\') AS DOUBLE)'
            )
            actions[col] = "converted to DOUBLE"
    return actions

def load_ledger_table(con: Any, path: Path) -> dict[str, Any]:
    """Load a CSV or gzip ledger under canonical names and retain its source schema."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        for row in reader:
            mapping = resolve_headers(row, LEDGER_FIELDS)
            if REQUIRED_LEDGER_FIELDS <= mapping.keys():
                header_skip = reader.line_num - 1
                break
            if reader.line_num >= 32:
                raise ValueError(f"Unable to resolve required ledger fields: {', '.join(sorted(REQUIRED_LEDGER_FIELDS))}")
        else:
            raise ValueError("Ledger has no recognizable header.")

    fields = []
    types = {}
    for name in LEDGER_FIELDS:
        actual = mapping.get(name)
        source = _quote_identifier(actual) if actual else "NULL::VARCHAR"
        if actual and name not in {"Debit", "Credit", "Line"}:
            types[actual] = "VARCHAR"
        fields.append(f"{source} AS {_quote_identifier(name)}")
    con.execute(
        f"CREATE TABLE ledger AS SELECT {', '.join(fields)} "
        f"FROM read_csv_auto(?, types=?, header=true, skip={header_skip}, sample_size={DUCKDB_CSV_SAMPLE_SIZE})",
        [str(path), types],
    )
    profile = {
        "resolved_columns": mapping,
        "missing_columns": sorted(set(LEDGER_FIELDS) - mapping.keys()),
        "header_preamble_lines": header_skip,
    }
    profile["type_normalization"] = normalize_ledger_types(con, date_profile=profile)
    con.execute("CREATE TABLE ledger_input_profile AS SELECT ?::JSON AS profile", [json.dumps(profile)])
    return profile


def read_ledger_profile(con: Any) -> dict[str, Any]:
    """Read the resolved schema for the case's loaded ledger."""
    return json.loads(con.execute("SELECT profile FROM ledger_input_profile").fetchone()[0])


def get_duckdb_connection(dataset: str = "practice") -> duckdb.DuckDBPyConnection:
    """Return a cached in-memory DuckDB connection loaded with ledger and parsed entity tables."""
    with _CACHE_LOCK:
        cached = _DUCKDB_CACHE.get(dataset)
        if cached is not None:
            return cached

        dataset_path = RAW_DATA_DIR / dataset
        if dataset == "practice" and not dataset_path.is_dir():
            dataset_path = WORKTREE_PRACTICE_FALLBACK_DIR
        ledger_path = next((dataset_path / name for name in ("ledger.csv.gz", "ledger.csv")
                            if (dataset_path / name).is_file()), None)
        if ledger_path is None:
            raise FileNotFoundError(f"Ledger file not found in {dataset_path}")

        records = load_records(dataset)
        con = duckdb.connect(database=":memory:")
        load_ledger_table(con, ledger_path)
        resolve_ledger_roles(con, records["chart_of_accounts"])

        _create_string_table(
            con,
            "staff",
            records["staff"],
            ["Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"],
        )
        _create_string_table(
            con,
            "suppliers",
            records["suppliers"],
            ["Supplier ID", "Name", "Category", "City"],
        )
        _create_string_table(
            con,
            "customers",
            records["customers"],
            ["Customer ID", "Name", "City"],
        )
        _create_string_table(
            con,
            "disclosures",
            records["disclosures"],
            ["Filed on", "Employee", "Supplier", "Supplier ID", "Nature", "employee_name", "person_id"],
        )
        _create_string_table(
            con,
            "delegations",
            records["delegations"],
            ["From", "To", "Valid from", "Valid to", "Scope", "from_name", "from_id", "to_name", "to_id"],
        )
        _create_string_table(
            con,
            "authority_matrix",
            records["authority_matrix"],
            ["Role", "Title", "Approval limit", "Scope"],
        )
        _create_string_table(
            con,
            "access_rights",
            records["access_rights"],
            ["Role", "Title", "Right"],
        )
        _create_string_table(
            con,
            "item_master",
            records["item_master"],
            ["Item", "Description", "Unit", "Standard cost", "Stocked at", "Reorder quantity"],
        )
        _create_string_table(
            con,
            "opening_items",
            records["opening_items"],
            ["Type", "Party", "Document", "Document date", "Amount", "Settled by"],
        )
        _create_string_table(con, "tax_filings", records["tax_filings"])
        _create_string_table(con, "share_register", records["share_register"])
        _create_string_table(con, "chart_of_accounts", records["chart_of_accounts"])

        tb_rows: list[dict[str, Any]] = []
        for period, period_rows in sorted(records["trial_balances"].items()):
            for r in period_rows:
                tb_rows.append({"Period": period, **r})
        _create_string_table(
            con,
            "trial_balance",
            tb_rows,
            ["Period", "Account", "Opening balance", "Debits", "Credits", "Closing balance"],
        )

        con.execute("SET enable_external_access = false")
        _DUCKDB_CACHE[dataset] = con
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
    """Execute a read-only SELECT/WITH SQL query against ClickHouse Cloud or local DuckDB."""
    validated_sql = _validate_readonly_sql(sql)

    ch_res = _try_clickhouse_query(dataset, validated_sql)
    if ch_res is not None:
        return ch_res

    con = get_duckdb_connection(dataset)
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
        "engine": "duckdb",
        "latency_ms": latency_ms,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
    }
