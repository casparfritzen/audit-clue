"""Repository-wide pytest hooks for Audit Clue.

Overview:
    Tests that load a temporary ledger through `forensics.ch_engine.open_ledger_connection`
    create a content-addressed ClickHouse database (`ac_case_<sha>`). This hook drops every
    such database the test process created when the session ends, so test runs leave no
    databases behind in the shared ClickHouse service. Pre-existing case databases are kept.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def pytest_sessionfinish(session, exitstatus) -> None:
    """Drop the ClickHouse case databases created during this test session."""
    try:
        from forensics import ch_engine
    except Exception:
        return
    if not ch_engine.CREATED_DATABASES:
        return
    try:
        from forensics import sql_engine

        for con in list(sql_engine._CONNECTION_CACHE.values()):
            con.close()
        sql_engine._CONNECTION_CACHE.clear()
    except Exception:
        pass
    try:
        dropped = ch_engine.drop_created_databases()
        logger.info("dropped %d test case databases", len(dropped))
    except Exception as exc:  # cleanup must never fail the test run
        logger.warning("test case database cleanup failed: %s", type(exc).__name__)
