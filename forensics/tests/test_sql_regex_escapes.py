"""Scanner SQL must not contain doubled backslashes inside string literals.

The scanner writes standard-SQL literals; `forensics.ch_engine.translate_sql` adapts them
for ClickHouse. A doubled backslash in the SQL text (for example `'\\\\b'` from a raw Python
string) reaches the regex engine as a literal backslash, so the pattern silently never matches.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2]
SCANNER_FILES = [
    "forensics/detectors.py",
    "forensics/reconcilers.py",
    "forensics/reconciler_io.py",
    "forensics/person_screen.py",
    "forensics/round_trips.py",
    "forensics/case_policy.py",
    "backend/ledger.py",
    "pbc_ai/final_run.py",
    "pbc_ai/appeal.py",
    "pbc_ai/practice_loop.py",
    "pbc_ai/stage_a_leads.py",
]
DOUBLED = "\\" * 2


@pytest.mark.parametrize("relative", SCANNER_FILES)
def test_sql_literals_have_no_literal_backslashes(relative: str) -> None:
    """Every SQL string literal uses single backslashes for regex escapes."""
    source = (APP / relative).read_text(encoding="utf-8")
    offenders = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"\b(SELECT|WHERE)\b", node.value):
            offenders += [f"line {node.lineno}: {lit}" for lit in re.findall(r"'[^']*'", node.value) if DOUBLED in lit]
    assert not offenders, f"{relative}: " + "; ".join(offenders)
