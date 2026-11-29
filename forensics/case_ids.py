"""Identify ledger references using case values and report observed identifier formats."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection
from typing import Any

_TOKEN = re.compile(r"[\w]+(?:[-./:][\w]+)*")
_SUFFIX = re.compile(r"^(.*?)\s*\(([\w][\w.:/-]*)\)\s*$")


def split_person_reference(value: str | None) -> tuple[str, str | None]:
    """Read a trailing single-token person reference from an explicit person field."""
    text = (value or "").strip()
    match = _SUFFIX.fullmatch(text)
    return (match[1].strip(), match[2]) if match else (text, None)


def find_references(text: str, known: Collection[str]) -> set[str]:
    """Return only whole identifiers present in the appropriate case registry."""
    return {token for token in _TOKEN.findall(text) if token in known}


def learn_identifier_pattern(values: Collection[str]) -> re.Pattern[str] | None:
    """Recognize unseen numeric members of identifier families observed in case records."""
    shapes = {
        "".join(r"[0-9]+" if part.isdecimal() else re.escape(part) for part in re.split(r"([0-9]+)", value))
        for value in values if value
    }
    if not shapes:
        return None
    return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(sorted(shapes, key=lambda p: (-len(p), p))) + r")(?![A-Za-z0-9])", re.I)


def trailing_employee_id(document: str, employees: Collection[str]) -> str:
    """Return the last document component only when it is a known employee number."""
    token = re.split(r"[-/:.]", document)[-1]
    return token if token in employees else ""


def ledger_id_profile(con: Any, staff: list[dict[str, str]]) -> dict[str, list[dict[str, Any]]]:
    """Summarize ID shapes from ledger samples and the staff directory."""
    counters = {field: Counter() for field in ("entry", "line", "document", "person", "employee")}

    def add(field: str, value: str | None) -> None:
        """Keep identifier prefixes and segment lengths, without retaining unique IDs."""
        if not value or not re.fullmatch(r"[\w.:/-]+", value):
            return
        shape = re.sub(r"\d+", lambda m: f"<digits:{len(m[0])}>", value)
        shape = re.sub(r"[A-Za-z]{8,}", lambda m: f"<letters:{len(m[0])}>", shape)
        counters[field][shape] += 1

    for row in con.execute('''
        SELECT "Entry number", "Line ID", "Document number"
        FROM ledger LIMIT 4096
    ''').fetchall():
        for field, value in zip(("entry", "line", "document"), row):
            add(field, value)
    for row in staff:
        add("person", row.get("Person ID"))
        add("employee", row.get("Employee no"))
    return {
        field: [{"shape": shape, "samples": count} for shape, count in sorted(counter.items(), key=lambda x: (-x[1], x[0]))[:8]]
        for field, counter in counters.items()
    }
