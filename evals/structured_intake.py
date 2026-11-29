"""Extract invoice and statement fields directly from bounded CSV, JSON, and XLSX sources."""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from datetime import date
from typing import NoReturn

from evals.hydrogen_intake_validation import (
    CSV_MIME,
    DOCUMENT_FIELDS,
    JSON_MIME,
    MAX_MINOR_UNITS,
    MAX_TRANSACTIONS,
    TRANSACTION_FIELDS,
    IntakeError,
    Upload,
)
from evals.structured_intake_xlsx import read_workbook

MAX_STRUCTURED_TEXT_BYTES = 2 * 1024 * 1024
_MAX_VALUE_CHARS = 300
_MAX_DISPLAY_CHARS = 400
_MAX_ROWS = MAX_TRANSACTIONS  # Header plus at most 79 data rows, matching the existing statement cap.
_MAX_COLUMNS = len(DOCUMENT_FIELDS["bank_statement"]) + len(TRANSACTION_FIELDS)
_DATE_KEYS = {"invoice_date", "due_date", "statement_start", "statement_end", "posted_on"}
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_INTEGER = re.compile(r"[+-]?[0-9]+")
_INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_NEGATIVE_ZERO = object()
_ROW_LIMIT_MESSAGE = f"Upload a bank statement with fewer than {MAX_TRANSACTIONS} transactions."


def _field(key: str, raw: object, locator: str) -> dict:
    """Normalize one scalar and cite the original decoded display text."""
    if raw is None:
        return {"key": key, "value": None, "citation": None}
    if isinstance(raw, str):
        text = raw
    elif key.endswith("_minor") and (type(raw) is int or raw is _NEGATIVE_ZERO):
        text = "-0" if raw is _NEGATIVE_ZERO else str(raw)
    else:
        raise IntakeError(422, "Provide text for fields and signed integers for minor-unit amounts.")

    if len(text) > _MAX_DISPLAY_CHARS or _INVALID_TEXT.search(text):
        raise IntakeError(422, "A structured field exceeds the supported text size or contains unsupported characters.")
    normalized = text.strip()
    if not normalized:
        return {"key": key, "value": None, "citation": None}
    if len(normalized) > _MAX_VALUE_CHARS:
        raise IntakeError(422, "A structured field exceeds the supported text size.")

    value: str | int = normalized
    if key.endswith("_minor"):
        if _INTEGER.fullmatch(normalized) is None or abs(int(normalized)) > MAX_MINOR_UNITS:
            raise IntakeError(422, "Provide signed integer minor-unit amounts within the supported range.")
        value = int(normalized)
    elif key in _DATE_KEYS:
        try:
            if _ISO_DATE.fullmatch(normalized) is None:
                raise ValueError
            value = date.fromisoformat(normalized).isoformat()
        except ValueError:
            raise IntakeError(422, "Provide calendar dates as YYYY-MM-DD text.") from None
    elif key == "currency" and re.fullmatch(r"[A-Za-z]{3}", normalized):
        value = normalized.upper()

    return {"key": key, "value": value, "citation": {"locator": locator, "text": text, "verification": "exact_value"}}


def _table_fields(
    rows: list[list[str | None]], document_type: str, locate: Callable[[int, int], str],
) -> tuple[list[dict], list[dict]]:
    """Validate canonical columns and issue citations to each populated source cell."""
    keys = DOCUMENT_FIELDS[document_type]
    allowed = set(keys)
    if document_type == "bank_statement":
        allowed.update(TRANSACTION_FIELDS)
    if not rows or not rows[0]:
        raise IntakeError(422, "Start the table with a header row of field keys.")
    columns = [(header or "").strip() for header in rows[0]]
    if len(set(columns)) != len(columns) or not set(columns) <= allowed:
        raise IntakeError(422, "Use each recognized field key at most once in the header row.")
    if document_type == "invoice" and sum(any(row) for row in rows[1:]) != 1:
        raise IntakeError(422, "Provide exactly one invoice data row.")

    fields: dict[str, dict] = {}
    transactions = []
    for row_number, row in enumerate(rows[1:], 2):
        if any(cell and cell.strip() for cell in row[len(columns):]):
            raise IntakeError(422, "Place each populated cell under a recognized header.")
        row_fields = {
            key: _field(key, raw, locate(row_number, column_number))
            for column_number, (key, raw) in enumerate(zip(columns, row), 1)
            if raw is not None
        }
        for key in keys:
            entry = row_fields.get(key)
            if entry is None or entry["value"] is None:
                continue
            previous = fields.setdefault(key, entry)
            if previous["value"] != entry["value"]:
                raise IntakeError(422, "Repeated statement fields must agree across all rows.")
        if document_type == "bank_statement":
            transaction = [row_fields.get(key) or _field(key, None, "") for key in TRANSACTION_FIELDS]
            if any(field["citation"] for field in transaction):
                transactions.append({"fields": transaction})
    return [fields.get(key) or _field(key, None, "") for key in keys], transactions


def _csv_rows(source: bytes) -> list[list[str | None]]:
    """Read comma-separated UTF-8 records and require each row to match the header width."""
    try:
        reader = csv.reader(io.StringIO(source.decode("utf-8-sig"), newline=""), strict=True)
        rows: list[list[str | None]] = []
        for row_number, row in enumerate(reader, 1):
            if row_number > _MAX_ROWS:
                raise IntakeError(422, _ROW_LIMIT_MESSAGE)
            if len(row) > _MAX_COLUMNS or (rows and row and len(row) != len(rows[0])):
                raise IntakeError(422, "Use the same supported columns for each CSV row.")
            rows.append(list(row))
    except (UnicodeDecodeError, csv.Error):
        raise IntakeError(422, "Provide valid comma-separated UTF-8 CSV.") from None
    return rows


def _csv_locator(row: int, column: int) -> str:
    """Describe one-based CSV record and column indexes."""
    return f"Row {row}, column {column}"


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate decoded keys at every JSON object depth."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise IntakeError(422, "JSON object keys must be unique.")
    return result


def _json_integer(text: str) -> object:
    """Bound integer tokens and retain JSON negative zero for the citation."""
    if len(text) > 17:
        raise IntakeError(422, "Provide signed integer minor-unit amounts within the supported range.")
    return _NEGATIVE_ZERO if text == "-0" else int(text)


def _reject_json_number(_text: str) -> NoReturn:
    """Reject decimals, exponents and nonstandard numeric constants."""
    raise IntakeError(422, "Provide signed integer minor-unit amounts within the supported range.")


def _json_fields(raw: object, keys: tuple[str, ...], prefix: str) -> list[dict]:
    """Read a closed JSON object and cite each scalar by its RFC 6901 pointer."""
    if not isinstance(raw, dict) or not raw.keys() <= set(keys):
        raise IntakeError(422, "Use only recognized field keys in each JSON fields or transaction object.")
    return [_field(key, raw.get(key), f"{prefix}/{key}") for key in keys]


def _extract_json(upload: Upload) -> tuple[list[dict], list[dict]]:
    """Read the selected document's fields and optional statement transactions."""
    try:
        document = json.loads(
            upload.source.decode("utf-8-sig"), object_pairs_hook=_json_object,
            parse_int=_json_integer, parse_float=_reject_json_number, parse_constant=_reject_json_number,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise IntakeError(422, "Provide valid UTF-8 JSON with a fields object.") from None
    allowed = {"fields", "transactions"} if upload.document_type == "bank_statement" else {"fields"}
    if not isinstance(document, dict) or "fields" not in document or not document.keys() <= allowed:
        raise IntakeError(422, "Provide a fields object and, for a statement, an optional transactions array.")
    fields = _json_fields(document["fields"], DOCUMENT_FIELDS[upload.document_type], "/fields")
    rows = document.get("transactions", [])
    if not isinstance(rows, list):
        raise IntakeError(422, "Provide statement transactions as an array of objects.")
    if len(rows) >= MAX_TRANSACTIONS:
        raise IntakeError(422, _ROW_LIMIT_MESSAGE)
    transactions = []
    for index, row in enumerate(rows):
        entries = _json_fields(row, TRANSACTION_FIELDS, f"/transactions/{index}")
        if any(entry["citation"] for entry in entries):
            transactions.append({"fields": entries})
    return fields, transactions


def extract_structured(upload: Upload) -> dict:
    """Produce the saved intake payload without a model or page verification."""
    if upload.media_type in {CSV_MIME, JSON_MIME} and len(upload.source) > MAX_STRUCTURED_TEXT_BYTES:
        raise IntakeError(413, "CSV and JSON uploads must be 2 MiB or smaller.")
    if upload.media_type == JSON_MIME:
        fields, transactions = _extract_json(upload)
    elif upload.media_type == CSV_MIME:
        fields, transactions = _table_fields(_csv_rows(upload.source), upload.document_type, _csv_locator)
    else:
        workbook = read_workbook(upload.source, max_rows=_MAX_ROWS, max_columns=_MAX_COLUMNS)
        fields, transactions = _table_fields(workbook.rows, upload.document_type, workbook.locate)
    if not any(field["citation"] for field in fields) and not transactions:
        raise IntakeError(422, "Provide at least one nonempty recognized field.")
    return {"model_version": "deterministic", "fields": fields, "transactions": transactions}
