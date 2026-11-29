"""Shared request-safety helpers: contract errors, identifier validation and path confinement.

Overview:
    Every route raises `ApiError(status, code, message)`; `main.py` renders it as the
    contract's top-level `{ "error": code, "message": ... }` body. Identifiers that reach the
    filesystem or SQL pass a strict allowlist regex first, and every cache path is resolved
    with `safe_resolve`, which refuses anything outside its base directory.

Use cases:
    - Blocking `../` traversal on document IDs before any disk read.
    - Stripping tokens, API keys and local paths from upstream error text before it reaches
      the browser.
"""

from __future__ import annotations

import re
from pathlib import Path

from backend.config import ALLOWED_DATASETS, ERROR_MESSAGE_MAX_CHARS

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ENTRY_NUMBER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
LEAD_ID_RE = re.compile(r"^L-[0-9a-f]{8}$")

_SECRET_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[0-9A-Za-z_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (
        re.compile(r"(?i)\b(api[_-]?key|token|secret|password|authorization)\b\s*[:=]\s*['\"]?[^\s'\";,]+['\"]?"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"/(?:Users|home|var|etc|tmp|private)/[^\s'\"]+"), "[REDACTED_PATH]"),
)


class ApiError(Exception):
    """A contract error: HTTP status, machine `code` and a short operator-facing message."""

    def __init__(self, status_code: int, code: str, message: str = "") -> None:
        """Store the status, contract error code and sanitized message."""
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = sanitize_error_message(message or code)


def sanitize_error_message(message: str, max_len: int = ERROR_MESSAGE_MAX_CHARS) -> str:
    """Strip credentials, tokens and local filesystem paths from error text."""
    sanitized = str(message or "")
    for pattern, replacement in _SECRET_REDACTION_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    sanitized = " ".join(sanitized.split())
    if len(sanitized) > max_len:
        sanitized = sanitized[:max_len] + "..."
    return sanitized or "Operation failed."


def validate_dataset(dataset: str) -> str:
    """Accept only `practice` or `final`."""
    if dataset not in ALLOWED_DATASETS:
        raise ApiError(400, "unknown_dataset", "Unsupported dataset. Expected 'practice' or 'final'.")
    return dataset


def validate_read_dataset(dataset: str) -> str:
    """Accept `practice`, `final` or an uploaded case id, for the read-only dataset routes only."""
    from backend import cases

    if dataset in ALLOWED_DATASETS:
        return dataset
    if cases.is_case_id(dataset):
        return cases.validate_case_id(dataset)
    raise ApiError(400, "unknown_dataset", "Unsupported dataset. Expected 'practice', 'final' or an uploaded case.")


def validate_safe_id(value: str, label: str) -> str:
    """Accept `[A-Za-z0-9._-]{1,128}` without `..`; raise 400 otherwise."""
    cleaned = str(value or "").strip()
    if not cleaned or ".." in cleaned or not SAFE_ID_RE.fullmatch(cleaned):
        raise ApiError(400, f"invalid_{label}", f"Invalid {label}.")
    return cleaned


def validate_entry_number(value: str) -> str:
    """Accept a ledger Entry number (`GJ-2095-0033450`); reject Line IDs and unsafe text."""
    cleaned = str(value or "").strip()
    if not cleaned or ".." in cleaned or not ENTRY_NUMBER_RE.fullmatch(cleaned):
        raise ApiError(400, "invalid_entry_number", "Invalid Entry number.")
    if cleaned.upper().startswith("JEL-"):
        raise ApiError(422, "line_id_not_entry", "This is a Line ID (JEL-*). Send the Entry number.")
    return cleaned


def safe_resolve(base: Path, *parts: str) -> Path:
    """Resolve `base/parts` and refuse any result outside `base` (symlinks included)."""
    resolved_base = base.resolve()
    target = resolved_base.joinpath(*parts).resolve()
    if not target.is_relative_to(resolved_base):
        raise ApiError(400, "invalid_path", "Invalid resource path.")
    return target
