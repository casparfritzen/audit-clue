"""Zero-PBC Forensics Engine for Audit Clue Workbench."""

from typing import Any

from forensics.records_parser import load_records
from forensics.sql_engine import query_sql

__all__ = ["load_records", "query_sql", "run_zero_pbc_scan"]


def __getattr__(name: str) -> Any:
    if name == "run_zero_pbc_scan":
        from forensics.run_scan import run_zero_pbc_scan

        return run_zero_pbc_scan
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
