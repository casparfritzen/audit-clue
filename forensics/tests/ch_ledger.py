"""Small ClickHouse `ledger` tables for detector and role-resolution unit tests.

Overview:
    Some unit tests need SQL over a handful of ledger rows. Each test opens one ClickHouse
    session (`forensics.ch_engine.ClickHouseConnection`) and creates `ledger` there as a
    temporary Memory table, so the rows disappear with the session. Only content-named SQL
    functions (role functions and the test macros below) stay on the server, and
    `CREATE FUNCTION IF NOT EXISTS` reuses them.

Use cases:
    - `with ledger_session({"Account": "String", ...}, rows) as con:` then run a detector.
    - `install_macro(con, "journal_is", "(s, r) -> s = r")` for tests that stub role functions.
    - `@requires_clickhouse` skips a test when `CLICKHOUSE_HOST` is not set (env or `.env`).
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import pytest

from forensics.ch_engine import ClickHouseConnection, quote_identifier

# Database the test session binds to; the test tables are temporary and session-scoped.
SCRATCH_DATABASE = "default"


def clickhouse_configured() -> bool:
    """True when `CLICKHOUSE_HOST` is set in the environment or the repo's `.env` files."""
    try:
        from evals.clickhouse_ingest import load_env_files

        load_env_files()
    except Exception:
        pass
    return bool(os.getenv("CLICKHOUSE_HOST", "").strip())


requires_clickhouse = pytest.mark.skipif(
    not clickhouse_configured(), reason="needs a ClickHouse server (CLICKHOUSE_HOST is unset)"
)


def load_ledger(con: ClickHouseConnection, columns: dict[str, str], rows: Sequence[Sequence[Any]]) -> None:
    """(Re)create the session's temporary `ledger` table with `columns` and insert `rows`."""
    con.execute("DROP TEMPORARY TABLE IF EXISTS ledger")
    defs = ", ".join(f"{quote_identifier(name)} {sql_type}" for name, sql_type in columns.items())
    con.execute(f"CREATE TEMPORARY TABLE ledger ({defs}) ENGINE = Memory")
    if rows:
        row_sql = "(" + ", ".join(["?"] * len(columns)) + ")"
        con.execute(
            "INSERT INTO ledger VALUES " + ", ".join([row_sql] * len(rows)),
            [value for row in rows for value in row],
        )


@contextmanager
def ledger_session(columns: dict[str, str], rows: Sequence[Sequence[Any]]) -> Iterator[ClickHouseConnection]:
    """Yield a ClickHouse session whose `ledger` table holds `rows`; close it afterwards."""
    con = ClickHouseConnection(SCRATCH_DATABASE)
    try:
        load_ledger(con, columns, rows)
        yield con
    finally:
        con.close()


def install_macro(con: ClickHouseConnection, name: str, body: str) -> None:
    """Create a content-named SQL function for `body` and route calls to `name(` to it."""
    target = f"ac_test_{name}_{hashlib.sha256(body.encode()).hexdigest()[:16]}"
    con.execute(f"CREATE FUNCTION IF NOT EXISTS {target} AS {body}")
    con.register_alias(name, target)
