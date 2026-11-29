"""Resolve references in unfamiliar ledger memos using the case's own directories."""

from __future__ import annotations

import re
from typing import Any

_REFERENCE = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]*(?:[-./][A-Z0-9]+)*[-./][0-9]{4,}(?![\w-])", re.I)


def shared_posting_reference(memo: str) -> str:
    """Return an unambiguous document or work reference repeated across journal postings."""
    keys = {match[0].upper() for match in _REFERENCE.finditer(memo)}
    return next(iter(keys)) if len(keys) == 1 else ""


class MemoDirectory:
    """Look up unambiguous, whole names present in a ledger memo."""

    def __init__(self, rows: list[dict[str, Any]], key: str) -> None:
        """Index only unique full names with a populated case key."""
        grouped: dict[str, set[str]] = {}
        for row in rows:
            name = str(row.get("Name") or "").strip()
            value = str(row.get(key) or "").strip()
            if name and value:
                grouped.setdefault(name.casefold(), set()).add(value)
        self.values = {name: next(iter(keys)) for name, keys in grouped.items() if len(keys) == 1}
        names = "|".join(re.escape(name) for name in sorted(self.values, key=lambda n: (-len(n), n)))
        self.pattern = re.compile(r"(?<!\w)(?:" + names + r")(?!\w)", re.I) if names else None

    def find(self, memo: str) -> str:
        """Return a case key when only one indexed name appears in the memo."""
        if self.pattern is None:
            return ""
        matches = {value for match in self.pattern.finditer(memo) if (value := self.values.get(match[0].casefold()))}
        return next(iter(matches)) if len(matches) == 1 else ""
