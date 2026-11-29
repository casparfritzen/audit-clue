"""Case databases created by this process are tracked and dropped; pre-existing ones are kept."""

from __future__ import annotations

import uuid

from forensics import ch_engine
from forensics.tests.ch_ledger import requires_clickhouse

HEADER = "Entry number,Line,Posting date,Source,Memo,Account,Debit,Credit\n"


def _write_ledger(tmp_path) -> object:
    """Write a two-line ledger whose bytes are unique to this test run."""
    path = tmp_path / "ledger.csv"
    path.write_text(HEADER + f"GJ-1,1,01/02/2025,Bank,{uuid.uuid4().hex},CASH,10.00,\n"
                    "GJ-1,2,01/02/2025,Bank,x,AP,,10.00\n")
    return path


def _exists(database: str) -> bool:
    """Ask ClickHouse whether a database exists."""
    client = ch_engine.clickhouse_client()
    try:
        return bool(client.query(f"EXISTS DATABASE `{database}`").result_rows[0][0])
    finally:
        client.close()


@requires_clickhouse
def test_created_database_is_dropped_and_reused_one_is_kept(tmp_path, monkeypatch):
    """A new ledger's database is tracked and dropped; opening it again before the drop reuses it."""
    # Track only this test's databases; other tests' databases stay for the session-end drop.
    monkeypatch.setattr(ch_engine, "CREATED_DATABASES", set())
    path = _write_ledger(tmp_path)
    con = ch_engine.open_ledger_connection(path)
    database = con.database
    con.close()
    assert database in ch_engine.CREATED_DATABASES

    # Reopening an existing database must not count as creating it.
    ch_engine.CREATED_DATABASES.discard(database)
    ch_engine.open_ledger_connection(path).close()
    assert database not in ch_engine.CREATED_DATABASES
    assert ch_engine.drop_created_databases() == []
    assert _exists(database)

    ch_engine.CREATED_DATABASES.add(database)
    assert ch_engine.drop_created_databases() == [database]
    assert not _exists(database)
    assert database not in ch_engine.CREATED_DATABASES
