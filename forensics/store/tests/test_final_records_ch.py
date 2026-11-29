"""Verify Final record parsing and cloud count checks without network access."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from forensics.store.final_records_ch import TRIAL_BALANCE_TOTALS, read_rows, verify_counts


def test_trial_balance_totals_are_counted(tmp_path: Path) -> None:
    """Count the documented two-column totals alongside the account rows."""
    path = tmp_path / "period.csv"
    path.write_text(
        "Record,Trial balance\n\nAccount,Opening balance,Debits,Credits,Closing balance\n"
        "CASH,0,1,0,1\nTotal debits,1\n",
        encoding="utf-8",
    )
    assert len(read_rows(path, two_column_totals=TRIAL_BALANCE_TOTALS)[1]) == 2
    with pytest.raises(ValueError, match="Invalid CSV structure"):
        read_rows(path)


def test_verify_reports_drift_between_csv_and_clickhouse() -> None:
    """Fail verification when ClickHouse is missing any rows."""
    client = Mock()
    client.query.return_value = SimpleNamespace(first_row=(41,))
    with pytest.raises(RuntimeError, match="chart_of_accounts"):
        verify_counts(client, "audit_clue", "final", {"chart_of_accounts": 42})
    assert client.query.call_args.kwargs["parameters"] == {"table": "chart_of_accounts", "ds": "final"}
