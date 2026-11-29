"""ClickHouse execution engine for the zero-PBC forensic scanner.

Overview:
    Every scanner query runs in ClickHouse. A case's ledger file and parsed records are
    loaded once into a content-addressed ClickHouse database (`ac_case_<sha>`), using the
    scanner's own header resolution and NULL rules: empty cells are NULL, `Posting date`
    uses the format that parses the most rows, and amounts become Float64. A later process
    with the same files reuses that database without uploading again.

    `ClickHouseConnection` gives the scanner the small cursor surface it calls: `execute`,
    `executemany`, `fetchone`, `fetchall`, `description` and `cursor`. Queries keep the
    `?` placeholder and standard-SQL string literals; `translate_sql` adapts both, and values
    are bound client-side by `clickhouse_connect` with escaping.
    Each connection owns one ClickHouse session, so `CREATE TEMPORARY TABLE` works, and a
    lock serializes calls because a session runs one query at a time.

Use cases:
    - `get_ledger_connection("practice")` in `forensics.sql_engine` for detectors, run
      loops, Stage A and the backend.
    - `open_ledger_connection(path)` for person screen, reconcilers and gym tools that
      only need the ledger of one case directory.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import clickhouse_connect

from forensics.case_schema import LEDGER_FIELDS, REQUIRED_LEDGER_FIELDS, resolve_headers

logger = logging.getLogger(__name__)

# Bump when the loaded table layout or parsing rules change, so old case databases are not reused.
ENGINE_SCHEMA_VERSION = "2"
CASE_DATABASE_PREFIX = "ac_case_"
INSERT_BATCH_ROWS = 100_000
HEADER_SCAN_LINES = 32
DATE_FORMATS: tuple[str, ...] = ("%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d")
AMOUNT_COLUMNS: tuple[str, ...] = ("Debit", "Credit")
INTEGER_COLUMNS: tuple[str, ...] = ("Line",)
DATE_COLUMNS: tuple[str, ...] = ("Posting date",)

# Settings that give ClickHouse the SQL-standard semantics the scanner was written against.
SESSION_SETTINGS: dict[str, Any] = {
    "join_use_nulls": 1,                       # outer joins yield NULL, not type defaults
    "aggregate_functions_null_for_empty": 1,   # SUM/MIN/MAX over no rows yield NULL
    "union_default_mode": "DISTINCT",          # bare UNION removes duplicates
    "data_type_default_nullable": 1,           # declared columns accept NULL
    "cast_keep_nullable": 1,                   # CAST(NULL AS T) stays NULL
    "allow_experimental_join_condition": 1,    # non-equality conditions in JOIN ... ON
    "max_execution_time": 300,
    "session_timeout": 3600,
}

_QUERY_START = re.compile(r"^\s*(\(|SELECT\b|WITH\b|DESCRIBE\b|DESC\b|SHOW\b|EXPLAIN\b|EXISTS\b)", re.IGNORECASE)
_INSERT_VALUES = re.compile(r"^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s+VALUES\s*\(", re.IGNORECASE)
_SESSION_LOST = ("SESSION_NOT_FOUND", "SESSION_IS_LOCKED", "Session not found", "Session expired")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_identifier(name: str) -> str:
    """Quote a column or table name for ClickHouse with doubled embedded quotes."""
    return '"' + str(name).replace('"', '""') + '"'


def translate_sql(sql: str, *, bind: bool) -> str:
    """Adapt standard-SQL text to ClickHouse lexing rules.

    Standard SQL (the scanner's dialect) has no backslash escapes in string literals, but
    ClickHouse does: `'\\s+'` would reach the regex engine as `s+`. Backslashes inside
    single-quoted literals are therefore doubled. With `bind`, `?` placeholders outside quotes
    become `%s` and every literal `%` becomes `%%` for clickhouse_connect client-side binding.
    """
    out: list[str] = []
    quote: str | None = None
    for ch in sql:
        if quote:
            if ch == "%" and bind:
                out.append("%%")
            elif ch == "\\" and quote == "'":
                out.append("\\\\")
            else:
                out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
        elif ch == "?" and bind:
            out.append("%s")
        elif ch == "%" and bind:
            out.append("%%")
        else:
            out.append(ch)
    return "".join(out)


def _bind_value(value: Any) -> Any:
    """Convert values clickhouse_connect cannot format (tuples, sets) into lists."""
    if isinstance(value, (tuple, set, frozenset)):
        return [_bind_value(v) for v in value]
    if isinstance(value, list):
        return [_bind_value(v) for v in value]
    return value


def clickhouse_client(*, database: str | None = None, session_id: str | None = None) -> Any:
    """Create a ClickHouse client from the repo's CLICKHOUSE_* settings."""
    from evals.clickhouse_ingest import get_clickhouse_client

    client = get_clickhouse_client(database=database, connect_timeout=15, send_receive_timeout=300)
    if session_id:
        client.set_client_setting("session_id", session_id)
    return client


class ClickHouseCursor:
    """Cursor over one ClickHouse session with the execute/fetch calls the scanner uses."""

    def __init__(self, connection: "ClickHouseConnection") -> None:
        """Bind to the owning connection; results live on this cursor only."""
        self._connection = connection
        self._rows: list[tuple] = []
        self._pos = 0
        self.description: list[tuple] | None = None

    def execute(self, sql: str, parameters: Sequence[Any] | None = None) -> "ClickHouseCursor":
        """Run one statement and keep its rows for fetching."""
        rows, columns = self._connection._run(sql, parameters)
        self._rows = rows
        self._pos = 0
        self.description = [(name, None, None, None, None, None, None) for name in columns] if columns else None
        return self

    def executemany(self, sql: str, seq_of_parameters: Iterable[Sequence[Any]]) -> "ClickHouseCursor":
        """Insert many rows in one batch for `INSERT INTO t VALUES (?, ...)`, else run each."""
        match = _INSERT_VALUES.match(sql)
        rows = [list(_bind_value(list(p))) for p in seq_of_parameters]
        if match and rows:
            self._connection._insert(match.group(1), rows)
        else:
            for row in rows:
                self.execute(sql, row)
        self._rows, self._pos, self.description = [], 0, None
        return self

    def fetchone(self) -> tuple | None:
        """Return the next row or None."""
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchmany(self, size: int = 1) -> list[tuple]:
        """Return up to `size` further rows."""
        rows = self._rows[self._pos:self._pos + size]
        self._pos += len(rows)
        return rows

    def fetchall(self) -> list[tuple]:
        """Return all remaining rows."""
        rows = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rows

    def __iter__(self):
        """Iterate the remaining rows."""
        while (row := self.fetchone()) is not None:
            yield row

    def close(self) -> None:
        """Release fetched rows; the session stays with the connection."""
        self._rows, self._pos = [], 0


class ClickHouseConnection(ClickHouseCursor):
    """One ClickHouse session bound to a case database, usable as a connection or cursor."""

    def __init__(self, database: str, *, profile: dict[str, Any] | None = None) -> None:
        """Open a session-scoped client whose unqualified tables resolve to `database`."""
        if not _IDENTIFIER.match(database):
            raise ValueError(f"Invalid case database name: {database!r}")
        super().__init__(self)
        self.database = database
        self.ledger_profile = profile or {}
        self._lock = threading.RLock()
        self._aliases: dict[str, str] = {}
        self._client = self._new_client()

    def _new_client(self) -> Any:
        """Create a client with a fresh session id and the scanner's SQL settings."""
        client = clickhouse_client(database=self.database, session_id=uuid.uuid4().hex)
        for key, value in SESSION_SETTINGS.items():
            client.set_client_setting(key, value)
        return client

    def cursor(self) -> ClickHouseCursor:
        """Return an independent cursor on the same session."""
        return ClickHouseCursor(self)

    def register_alias(self, name: str, target: str) -> None:
        """Rewrite calls to `name(` as `target(` (used for per-case role functions)."""
        if not (_IDENTIFIER.match(name) and _IDENTIFIER.match(target)):
            raise ValueError("Invalid function alias.")
        self._aliases[name] = target

    def _rewrite(self, sql: str) -> str:
        """Apply registered function aliases."""
        for name, target in self._aliases.items():
            sql = re.sub(rf"\b{name}\s*\(", f"{target}(", sql)
        return sql

    def _run(self, sql: str, parameters: Sequence[Any] | None) -> tuple[list[tuple], list[str]]:
        """Execute under the session lock; rebuild the session once if ClickHouse dropped it."""
        params = [_bind_value(p) for p in parameters] if parameters is not None else None
        statement = translate_sql(self._rewrite(sql).strip().rstrip(";"), bind=params is not None)
        for attempt in (1, 2):
            with self._lock:
                try:
                    if _QUERY_START.match(statement):
                        result = self._client.query(statement, parameters=params)
                        return [tuple(r) for r in result.result_rows], list(result.column_names)
                    self._client.command(statement, parameters=params)
                    return [], []
                except Exception as exc:
                    if attempt == 1 and any(marker in str(exc) for marker in _SESSION_LOST):
                        logger.warning("clickhouse_session_reset database=%s", self.database)
                        self._client = self._new_client()
                        continue
                    raise
        raise RuntimeError("unreachable")

    def _insert(self, table: str, rows: list[list[Any]]) -> None:
        """Batch insert into a session or case table."""
        with self._lock:
            self._client.insert(table, rows)

    def close(self) -> None:
        """Close the HTTP client."""
        with self._lock:
            try:
                self._client.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Ledger file parsing (same header, NULL and type rules the scanner always used)
# ---------------------------------------------------------------------------

def _open_text(path: Path):
    """Open a plain or gzip CSV as text, skipping a UTF-8 BOM."""
    opener = gzip.open if path.suffix == ".gz" else open
    return opener(path, "rt", encoding="utf-8-sig", newline="")


def _resolve_ledger_header(path: Path) -> tuple[dict[str, str], int, list[str]]:
    """Find the header row in the first lines and map canonical names to source columns."""
    with _open_text(path) as stream:
        reader = csv.reader(stream)
        for row in reader:
            mapping = resolve_headers(row, LEDGER_FIELDS)
            if REQUIRED_LEDGER_FIELDS <= mapping.keys():
                return mapping, reader.line_num - 1, row
            if reader.line_num >= HEADER_SCAN_LINES:
                break
    raise ValueError(f"Unable to resolve required ledger fields: {', '.join(sorted(REQUIRED_LEDGER_FIELDS))}")


def _parse_amount(raw: str | None) -> float | None:
    """Parse an amount cell, ignoring thousands separators and a dollar sign."""
    if raw is None:
        return None
    cleaned = raw.strip().replace(",", "").replace("$", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_int(raw: str | None) -> int | None:
    """Parse an integer cell such as the line number."""
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def _try_date(raw: str, fmt: str) -> dt.date | None:
    """Parse one date with one format, or None."""
    try:
        return dt.datetime.strptime(raw, fmt).date()
    except ValueError:
        return None


def read_ledger_file(path: Path) -> tuple[list[str], list[list[Any]], dict[str, Any]]:
    """Read a ledger CSV into canonical columns and typed rows plus its input profile."""
    mapping, header_skip, header = _resolve_ledger_header(path)
    position = {name: header.index(actual) for name, actual in mapping.items() if actual in header}
    columns = list(LEDGER_FIELDS)
    raw_rows: list[list[str | None]] = []
    with _open_text(path) as stream:
        reader = csv.reader(stream)
        for _ in range(header_skip + 1):
            next(reader, None)
        for row in reader:
            if not row:
                continue
            values: list[str | None] = []
            for name in columns:
                idx = position.get(name)
                cell = row[idx] if idx is not None and idx < len(row) else None
                values.append(cell if cell != "" else None)
            raw_rows.append(values)

    profile: dict[str, Any] = {
        "resolved_columns": mapping,
        "missing_columns": sorted(set(LEDGER_FIELDS) - mapping.keys()),
        "header_preamble_lines": header_skip,
    }
    actions: dict[str, str] = {}

    date_idx = columns.index("Posting date")
    distinct_dates: dict[str, int] = {}
    for values in raw_rows:
        raw = values[date_idx]
        trimmed = raw.strip() if raw is not None else ""
        if trimmed:
            distinct_dates[trimmed] = distinct_dates.get(trimmed, 0) + 1
    total = sum(distinct_dates.values())
    matches = [sum(n for raw, n in distinct_dates.items() if _try_date(raw, fmt)) for fmt in DATE_FORMATS]
    best_ok = max(matches) if matches else 0
    candidates = [fmt for fmt, count in zip(DATE_FORMATS, matches) if count == best_ok and count]
    best_fmt = candidates[0] if candidates else None
    order = ([best_fmt] if best_fmt else []) + [fmt for fmt in DATE_FORMATS if fmt != best_fmt]
    parsed_dates: dict[str, dt.date | None] = {}
    for raw in distinct_dates:
        parsed_dates[raw] = next((d for fmt in order if (d := _try_date(raw, fmt)) is not None), None)
    parsed_count = sum(n for raw, n in distinct_dates.items() if parsed_dates[raw] is not None)
    profile.update(
        posting_date_format=best_fmt,
        posting_date_format_candidates=candidates,
        posting_date_format_ambiguous=len(candidates) > 1,
        posting_date_unparsed_count=total - parsed_count,
    )
    actions["Posting date"] = f"parsed as {best_fmt} ({parsed_count}/{total} rows, {total - parsed_count} unparseable)"

    amount_idx = {columns.index(c) for c in AMOUNT_COLUMNS}
    int_idx = {columns.index(c) for c in INTEGER_COLUMNS}
    needs_cleaning = {c: False for c in AMOUNT_COLUMNS}
    rows: list[list[Any]] = []
    for values in raw_rows:
        typed: list[Any] = []
        for i, value in enumerate(values):
            if i == date_idx:
                trimmed = value.strip() if value is not None else ""
                typed.append(parsed_dates.get(trimmed) if trimmed else None)
            elif i in amount_idx:
                if value is not None and not needs_cleaning[columns[i]]:
                    try:
                        float(value)
                    except ValueError:
                        needs_cleaning[columns[i]] = True
                typed.append(_parse_amount(value))
            elif i in int_idx:
                typed.append(_parse_int(value))
            else:
                typed.append(value)
        rows.append(typed)
    for col, cleaned in needs_cleaning.items():
        if cleaned:
            actions[col] = "converted to DOUBLE"
    profile["type_normalization"] = actions
    return columns, rows, profile


# ---------------------------------------------------------------------------
# Content-addressed case databases
# ---------------------------------------------------------------------------

def _column_type(name: str) -> str:
    """Return the ClickHouse type of a canonical ledger column."""
    if name in AMOUNT_COLUMNS:
        return "Nullable(Float64)"
    if name in INTEGER_COLUMNS:
        return "Nullable(Int64)"
    if name in DATE_COLUMNS:
        return "Nullable(Date)"
    return "Nullable(String)"


def _file_digest(path: Path) -> str:
    """Hash a file's bytes."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def case_database_name(ledger_path: Path) -> str:
    """Name the case database after the ledger bytes and the engine schema version."""
    digest = hashlib.sha256(f"{ENGINE_SCHEMA_VERSION}:{_file_digest(ledger_path)}".encode()).hexdigest()
    return f"{CASE_DATABASE_PREFIX}{digest[:20]}"


_BUILD_LOCK = threading.Lock()
# Case databases this process created (not ones that already existed); test teardown drops them.
CREATED_DATABASES: set[str] = set()


def _table_exists(admin: Any, database: str, table: str) -> bool:
    """Check one table with `EXISTS TABLE`, which a SELECT grant on the database allows."""
    if not (_IDENTIFIER.match(database) and _IDENTIFIER.match(table)):
        raise ValueError("Invalid database or table name.")
    rows = admin.query(f"EXISTS TABLE `{database}`.`{table}`").result_rows
    return bool(rows and rows[0][0])


def _ensure_ledger_database(ledger_path: Path) -> tuple[str, dict[str, Any]]:
    """Create and fill the case database once; return its name and the ledger profile."""
    database = case_database_name(ledger_path)
    with _BUILD_LOCK:
        admin = clickhouse_client()
        try:
            if _table_exists(admin, database, "_ledger_ready"):
                rows = admin.query(f"SELECT profile FROM `{database}`.ledger_input_profile LIMIT 1").result_rows
                return database, json.loads(rows[0][0])
            t0 = time.perf_counter()
            columns, rows, profile = read_ledger_file(ledger_path)
            existed = bool(admin.query(f"EXISTS DATABASE `{database}`").result_rows[0][0])
            admin.command(f"CREATE DATABASE IF NOT EXISTS `{database}`")
            if not existed:
                CREATED_DATABASES.add(database)
            for table in ("ledger", "ledger_input_profile"):
                admin.command(f"DROP TABLE IF EXISTS `{database}`.`{table}`")
            col_defs = ", ".join(f"{quote_identifier(c)} {_column_type(c)}" for c in columns)
            admin.command(f"CREATE TABLE `{database}`.ledger ({col_defs}) ENGINE = MergeTree ORDER BY tuple()")
            for start in range(0, len(rows), INSERT_BATCH_ROWS):
                admin.insert("ledger", rows[start:start + INSERT_BATCH_ROWS], column_names=columns, database=database)
            admin.command(f"CREATE TABLE `{database}`.ledger_input_profile (profile String) ENGINE = MergeTree ORDER BY tuple()")
            admin.insert("ledger_input_profile", [[json.dumps(profile)]], column_names=["profile"], database=database)
            admin.command(f"CREATE TABLE IF NOT EXISTS `{database}`._ledger_ready (rows UInt64) ENGINE = MergeTree ORDER BY tuple()")
            admin.insert("_ledger_ready", [[len(rows)]], column_names=["rows"], database=database)
            logger.info("clickhouse_case_loaded database=%s rows=%d seconds=%.1f", database, len(rows), time.perf_counter() - t0)
            return database, profile
        finally:
            admin.close()


def _records_digest(tables: dict[str, tuple[list[str], list[dict[str, Any]]]]) -> str:
    """Hash the record tables that will be loaded next to the ledger."""
    payload = json.dumps({k: [cols, rows] for k, (cols, rows) in sorted(tables.items())}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _ensure_record_tables(database: str, tables: dict[str, tuple[list[str], list[dict[str, Any]]]]) -> None:
    """Load string record tables once per records content; reload them if the records changed."""
    digest = _records_digest(tables)
    with _BUILD_LOCK:
        admin = clickhouse_client()
        try:
            if _table_exists(admin, database, "_records_ready"):
                rows = admin.query(f"SELECT digest FROM `{database}`._records_ready LIMIT 1").result_rows
                if rows and rows[0][0] == digest:
                    return
            admin.command(f"DROP TABLE IF EXISTS `{database}`._records_ready")
            for name, (columns, rows) in tables.items():
                if not _IDENTIFIER.match(name):
                    raise ValueError(f"Invalid record table name: {name!r}")
                cols = columns or (list(rows[0].keys()) if rows else ["_empty"])
                admin.command(f"DROP TABLE IF EXISTS `{database}`.`{name}`")
                col_defs = ", ".join(f"{quote_identifier(c)} String" for c in cols)
                admin.command(f"CREATE TABLE `{database}`.`{name}` ({col_defs}) ENGINE = MergeTree ORDER BY tuple()")
                if rows:
                    payload = [[str(r.get(c)) if r.get(c) is not None else "" for c in cols] for r in rows]
                    admin.insert(name, payload, column_names=cols, database=database)
            admin.command(f"CREATE TABLE `{database}`._records_ready (digest String) ENGINE = MergeTree ORDER BY tuple()")
            admin.insert("_records_ready", [[digest]], column_names=["digest"], database=database)
        finally:
            admin.close()


def open_ledger_connection(
    ledger_path: Path,
    record_tables: dict[str, tuple[list[str], list[dict[str, Any]]]] | None = None,
) -> ClickHouseConnection:
    """Return a session on the case database for `ledger_path`, loading it on first use."""
    database, profile = _ensure_ledger_database(Path(ledger_path))
    if record_tables:
        _ensure_record_tables(database, record_tables)
    return ClickHouseConnection(database, profile=profile)


def drop_created_databases() -> list[str]:
    """Drop the case databases this process created and return their names.

    Only databases built from scratch here are dropped, so shared pre-loaded case
    databases (for example the hosted workbench's Practice and Final) are never touched.
    """
    with _BUILD_LOCK:
        names = sorted(CREATED_DATABASES)
        if not names:
            return []
        admin = clickhouse_client()
        try:
            for name in names:
                if name.startswith(CASE_DATABASE_PREFIX) and _IDENTIFIER.match(name):
                    admin.command(f"DROP DATABASE IF EXISTS `{name}`")
                CREATED_DATABASES.discard(name)
        finally:
            admin.close()
        return names


def find_ledger_path(dataset_dir: Path) -> Path:
    """Return the dataset's ledger file (`ledger.csv.gz` or `ledger.csv`)."""
    for name in ("ledger.csv.gz", "ledger.csv"):
        candidate = dataset_dir / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Ledger file not found in {dataset_dir}")
