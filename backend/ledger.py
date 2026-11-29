"""Parameterized ledger lookups for the backend (CONTRACT.md sections 4.3-4.5, 4.8, 4.9).

Overview:
    All SQL here is fixed text with bound parameters. No caller-supplied text is ever
    interpolated into SQL. The `/entries` lookup reads the shared ClickHouse table
    (`audit_clue.ledger`) when the dataset is ingested there, and otherwise the per-case
    ClickHouse database that `forensics.sql_engine.get_ledger_connection` loads from the local
    ledger file. Summary helpers always use the case database. `engine_location()` reports
    where the ClickHouse server that served the last entry lookup runs.

Use cases:
    - `/entries/{entry_number}`: every journal line of one Entry number.
    - Lead views: per-entry date, source, memo, amount and ledger Preparer/Approver.
    - Accusation validation: which cited Entry numbers exist in the ledger.
    - Reading check `REVERSED_IN_LEDGER`: void/reversal entries sharing a Document number.
"""

from __future__ import annotations

import datetime as dt
import decimal
import logging
import os
from pathlib import Path
from typing import Any

from backend import config

logger = logging.getLogger(__name__)

LEDGER_COLUMNS: tuple[str, ...] = (
    "Entry number", "Line", "Line ID", "Parent line ID", "Posting date", "Source",
    "Document number", "Memo", "Account", "Debit", "Credit", "Preparer", "Approver",
    "Status", "Company", "Company code", "Preparer ID", "Approver ID",
)


def ledger_path(dataset: str) -> Path | None:
    """Ledger file for a dataset, or `None` when the dataset is not on this machine."""
    base = config.RAW_DATA_DIR / dataset
    if dataset == "practice" and not base.is_dir():
        from forensics.config import WORKTREE_PRACTICE_FALLBACK_DIR

        base = Path(WORKTREE_PRACTICE_FALLBACK_DIR)
    for name in config.LEDGER_FILENAMES:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return None


def available_datasets() -> list[str]:
    """Datasets whose ledger file exists locally."""
    return [ds for ds in config.ALLOWED_DATASETS if ledger_path(ds) is not None]


# ClickHouse `audit_clue.ledger` columns in LEDGER_COLUMNS order (see evals/clickhouse_ingest.py DDL).
_CH_LEDGER_COLUMNS: tuple[str, ...] = (
    "entry_number", "line", "line_id", "parent_line_id", "posting_date", "source",
    "document_number", "memo", "account", "debit", "credit", "preparer", "approver",
    "status", "company", "company_code", "preparer_id", "approver_id",
)
# Where the ClickHouse server of the most recent entry lookup runs: "cloud" / "local", or "unknown".
_last_engine_location: str | None = None


def _clickhouse_location() -> str:
    """`local` for a loopback ClickHouse host, `cloud` for any other host, `unknown` when unset."""
    host = os.getenv("CLICKHOUSE_HOST", "").strip().lower()
    if not host:
        return "unknown"
    return "local" if host in {"localhost", "127.0.0.1", "::1"} else "cloud"


_ch_client: Any = None


def engine_location() -> str:
    """Where ledger entry lookups run: `cloud` / `local` after a lookup or the startup probe
    (shared table and case database use the same `CLICKHOUSE_HOST`), `unknown` when the host
    is not configured. Never blocks: before the first lookup or probe finishes it reports `unknown`."""
    return _last_engine_location or "unknown"


def probe_clickhouse(dataset: str = "practice") -> None:
    """Run one bounded ClickHouse lookup so `/api/health` reports the engine before any drill-down.
    Meant for a background thread at startup; failures leave the location at `unknown`."""
    global _last_engine_location
    if _clickhouse_entry_rows(dataset, "") is not None and _last_engine_location is None:
        _last_engine_location = _clickhouse_location()


def _clickhouse_entry_rows(dataset: str, entry_number: str) -> list[dict[str, Any]] | None:
    """Journal lines of one Entry number from ClickHouse, or `None` when ClickHouse is not
    configured, unreachable, or does not hold this dataset (caller falls back to the case database)."""
    global _ch_client
    if not os.getenv("CLICKHOUSE_HOST", "").strip():
        if entry_number:
            logger.warning("Case database fallback for %s ledger: CLICKHOUSE_HOST is not configured", dataset)
        return None
    try:
        from evals.clickhouse_ingest import DEFAULT_DATABASE, get_clickhouse_client, validate_sql_identifier

        database = validate_sql_identifier((os.getenv("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database")
        if _ch_client is None:
            _ch_client = get_clickhouse_client(
                connect_timeout=config.CLICKHOUSE_CONNECT_TIMEOUT_S,
                send_receive_timeout=config.CLICKHOUSE_QUERY_TIMEOUT_S,
            )
        client = _ch_client
        held = client.query(
            f"SELECT count() FROM {database}.ledger WHERE dataset = {{ds:String}}", parameters={"ds": dataset}
        ).result_rows
        if not held or int(held[0][0]) == 0:
            logger.warning("Case database fallback for %s ledger: dataset is empty in ClickHouse", dataset)
            return None
        result = client.query(
            f"SELECT {', '.join(_CH_LEDGER_COLUMNS)} FROM {database}.ledger "
            "WHERE dataset = {ds:String} AND entry_number = {en:String} ORDER BY line",
            parameters={"ds": dataset, "en": entry_number},
        )
    except Exception as exc:  # noqa: BLE001 - any shared-table failure falls back to the case database
        logger.warning(
            "Case database fallback for %s ledger: ClickHouse failed (%s, connect timeout %ss)",
            dataset, type(exc).__name__, config.CLICKHOUSE_CONNECT_TIMEOUT_S,
        )
        _ch_client = None
        return None
    return [{col: _json_safe(val) for col, val in zip(LEDGER_COLUMNS, row)} for row in result.result_rows]


def _json_safe(value: Any) -> Any:
    """Convert DB values (dates, decimals) to JSON-safe scalars."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    return str(value)


def _cursor(dataset: str) -> Any:
    """Fresh cursor on the cached ClickHouse case-database session for this dataset."""
    from forensics.sql_engine import get_ledger_connection

    return get_ledger_connection(dataset).cursor()


def lookup_entry(dataset: str, entry_number: str) -> dict[str, Any]:
    """All journal lines of one Entry number, ordered by line. `rows` is empty when unknown.

    The shared ClickHouse table answers when it holds the dataset; otherwise the case database
    loaded from the local ledger file answers. `engine_location()` then reports where it ran."""
    global _last_engine_location
    ch_rows = _clickhouse_entry_rows(dataset, entry_number)
    if ch_rows is not None:
        _last_engine_location = _clickhouse_location()
        return {"entry_number": entry_number, "columns": list(LEDGER_COLUMNS), "rows": ch_rows}
    cols = ", ".join(f'"{c}"' for c in LEDGER_COLUMNS)
    cur = _cursor(dataset)
    try:
        cur.execute(f'SELECT {cols} FROM ledger WHERE "Entry number" = ? ORDER BY "Line"', [entry_number])
        raw_rows = cur.fetchall()
    finally:
        cur.close()
    _last_engine_location = _clickhouse_location()
    rows = [{col: _json_safe(val) for col, val in zip(LEDGER_COLUMNS, row)} for row in raw_rows]
    return {"entry_number": entry_number, "columns": list(LEDGER_COLUMNS), "rows": rows}


def entry_summaries(dataset: str, entry_numbers: list[str]) -> dict[str, dict[str, Any]]:
    """One summary row per Entry number: first-line metadata and total debit amount."""
    if not entry_numbers:
        return {}
    cur = _cursor(dataset)
    try:
        cur.execute(
            """
            SELECT l."Entry number",
                   argMin(l."Posting date", l."Line"),
                   argMin(l."Source", l."Line"),
                   argMin(l."Document number", l."Line"),
                   argMin(l."Memo", l."Line"),
                   round(sum(coalesce(l."Debit", 0)), 2),
                   argMin(l."Preparer", l."Line"),
                   argMin(l."Preparer ID", l."Line"),
                   argMin(l."Approver", l."Line"),
                   argMin(l."Approver ID", l."Line")
            FROM ledger AS l
            WHERE has(?, l."Entry number")
            GROUP BY l."Entry number"
            """,
            [list(dict.fromkeys(entry_numbers))],
        )
        raw_rows = cur.fetchall()
    finally:
        cur.close()
    out: dict[str, dict[str, Any]] = {}
    for row in raw_rows:
        out[str(row[0])] = {
            "posting_date": _json_safe(row[1]) or "",
            "source": row[2] or "",
            "document_number": row[3] or "",
            "memo": row[4] or "",
            "amount": float(row[5] or 0.0),
            "preparer": row[6] or "",
            "preparer_id": row[7] or "",
            "approver": row[8] or "",
            "approver_id": row[9] or "",
        }
    return out


def existing_entries(dataset: str, entry_numbers: list[str]) -> set[str]:
    """Subset of `entry_numbers` present in the ledger."""
    return set(entry_summaries(dataset, entry_numbers).keys())


def reversal_entries(dataset: str, entry_numbers: list[str]) -> list[str]:
    """Other entries sharing a cited Document number whose memo marks a void or reversal."""
    if not entry_numbers:
        return []
    cur = _cursor(dataset)
    try:
        cur.execute(
            """
            WITH cited AS (
                SELECT DISTINCT "Document number" AS doc
                FROM ledger
                WHERE has(?, "Entry number")
                  AND coalesce("Document number", '') <> ''
            )
            SELECT DISTINCT l."Entry number"
            FROM ledger AS l JOIN cited ON l."Document number" = cited.doc
            WHERE NOT has(?, l."Entry number")
              AND (match(lowerUTF8(coalesce(l."Memo", '')), '\\b(void|voided|reversal|reverse|reversed)\\b')
                   OR coalesce(l."Debit", 0) < 0 OR coalesce(l."Credit", 0) < 0)
            ORDER BY 1
            """,
            [list(entry_numbers), list(entry_numbers)],
        )
        return [str(r[0]) for r in cur.fetchall()]
    finally:
        cur.close()


def ledger_counts(dataset: str) -> tuple[int, int]:
    """`(ledger_rows, unique_entries)` for the whole ledger."""
    cur = _cursor(dataset)
    try:
        cur.execute('SELECT count(*), count(DISTINCT "Entry number") FROM ledger')
        rows, entries = cur.fetchone()
    finally:
        cur.close()
    return int(rows), int(entries)
