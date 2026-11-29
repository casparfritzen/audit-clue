"""Track rows delivered to detector logic without additional ledger queries."""

from __future__ import annotations

from typing import Any


class DetectorRows:
    """Count materialized result rows consumed by a single detector."""

    def __init__(self, cursor: Any) -> None:
        """Wrap the case cursor for one detector iteration."""
        self.cursor = cursor
        self.matched = 0

    def execute(self, *args: Any, **kwargs: Any) -> DetectorRows:
        """Forward SQL and preserve fluent fetch methods."""
        self.cursor.execute(*args, **kwargs)
        return self

    def fetchall(self) -> list[Any]:
        """Count filtered rows and grouped postings returned by detector SQL."""
        rows = self.cursor.fetchall()
        self.matched += len(rows)
        return rows

    def fetchone(self) -> Any:
        """Forward scalar or individual result queries without double counting."""
        row = self.cursor.fetchone()
        self.matched += row is not None
        return row


def ap_input_rows(groups: list[dict[str, Any]]) -> int:
    """Count journal groups with the counterparty and nonzero amount needed by AP checks."""
    return sum(bool(row["vnorm"]) and bool(row.get("net_ap", row.get("net_paid"))) for row in groups)



def format_detector_metrics(metrics: dict[str, dict[str, Any]]) -> str:
    """Render the operator's per-detector row, lead and coverage table."""
    lines = [f'{"Detector":<42} {"Rows matched":>14} {"Leads":>6}']
    for name, row in metrics.items():
        reason = row.get("reason") or row.get("limited")
        suffix = f"  {reason}" if reason else ""
        lines.append(f'{name:<42} {row["rows_matched"]:>14,} {row["leads_produced"]:>6,}{suffix}')
    return "\n".join(lines)
