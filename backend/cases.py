"""Uploaded cases: store an auditor's ledger and records, then run the zero-PBC scanner on them.

Use cases:
- New Case in the workbench uploads `ledger.csv.gz` and the `records/` tree (for example the members
  of `records.zip`), then asks for a scan. The case becomes a dataset id (`case-<16 hex>`) that the
  read-only dataset routes serve: overview, leads, lead detail and entry lookup.
- Paid PBC pulls, readings, evidence actions and accusations stay limited to `practice` and `final`
  (`validate_dataset`); `validate_read_dataset` is the only validator that accepts a case id.

Files live under `RAW_DATA_DIR/<case id>/` in the layout the scanner already reads
(`ledger.csv.gz`, `records/<kind>/<file>`). The ClickHouse case database is named after the ledger
bytes, so re-uploading the same ledger reuses it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from backend import config, leads
from backend.security import ApiError

logger = logging.getLogger(__name__)

CASE_ID_RE = re.compile(config.CASE_ID_PATTERN)
CASES_PATH = "/api/cases"
CASE_FILE_UPLOAD_PATH = re.compile(rf"/api/cases/{config.CASE_ID_PATTERN}/files")
_PATH_PART_RE = re.compile(r"[A-Za-z0-9_\[\]-][A-Za-z0-9_.\[\]-]{0,127}")
_MANIFEST = "_case.json"
_SCAN_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def is_case_id(value: str) -> bool:
    """Report whether a dataset id has the uploaded-case shape."""
    return bool(CASE_ID_RE.fullmatch(value or ""))


def case_dir(case_id: str) -> Path:
    """Directory holding one case's ledger and records."""
    return config.RAW_DATA_DIR / case_id


def case_exists(case_id: str) -> bool:
    """A case exists once it was created on this server."""
    return is_case_id(case_id) and (case_dir(case_id) / _MANIFEST).is_file()


def validate_case_id(case_id: str) -> str:
    """Accept a known case id; raise 404 for unknown ids and 400 for malformed ones."""
    if not is_case_id(case_id):
        raise ApiError(400, "invalid_case_id", "Invalid case id.")
    if not case_exists(case_id):
        raise ApiError(404, "case_not_found", "This case is not on the server. Upload it again.")
    return case_id


def validate_case_path(path: str) -> str:
    """Accept `ledger.csv.gz`, `ledger.csv` or `records/<folders>/<file>` with a record extension."""
    cleaned = str(path or "")
    if cleaned in config.LEDGER_FILENAMES:
        return cleaned
    parts = cleaned.split("/")
    if (
        len(parts) < 2 or len(parts) > 6 or parts[0] != "records"
        or not all(_PATH_PART_RE.fullmatch(part) for part in parts[1:])
        or any(part in {".", ".."} for part in parts)
        or not parts[-1].lower().endswith(config.CASE_RECORD_EXTENSIONS)
    ):
        raise ApiError(400, "invalid_case_path", "Use ledger.csv.gz, ledger.csv or records/<folder>/<file>.")
    return cleaned


def _manifest(case_id: str) -> dict[str, Any]:
    """Read the case manifest written at creation and updated on every upload."""
    return json.loads((case_dir(case_id) / _MANIFEST).read_text(encoding="utf-8"))


def _write_manifest(case_id: str, manifest: dict[str, Any]) -> None:
    """Atomically replace the case manifest."""
    target = case_dir(case_id) / _MANIFEST
    fd, tmp = tempfile.mkstemp(prefix=".case_", dir=str(target.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle)
    os.replace(tmp, target)


def create_case() -> dict[str, Any]:
    """Create an empty case directory and return its id."""
    case_id = f"case-{secrets.token_hex(8)}"
    (case_dir(case_id) / "records").mkdir(parents=True, exist_ok=False)
    _write_manifest(case_id, {"case_id": case_id, "created_at": time.time(), "files": {}})
    return {"case_id": case_id}


async def store_file(request: Request, case_id: str, path: str) -> dict[str, Any]:
    """Stream one uploaded file into the case, bounded per file, per case and by file count."""
    validate_case_id(case_id)
    path = validate_case_path(path)
    manifest = _manifest(case_id)
    files: dict[str, int] = manifest["files"]
    if path not in files and len(files) >= config.CASE_UPLOAD_MAX_FILES:
        raise ApiError(413, "case_too_many_files", f"A case holds up to {config.CASE_UPLOAD_MAX_FILES} files.")
    budget = config.CASE_UPLOAD_MAX_TOTAL_BYTES - sum(size for name, size in files.items() if name != path)
    cap = min(config.CASE_UPLOAD_MAX_FILE_BYTES, budget)
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdecimal() or int(declared) > cap):
        raise ApiError(413, "case_file_too_large", "The file exceeds the case upload limit (64 MB per file, 256 MB per case).")

    target = case_dir(case_id) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".upload_", dir=str(target.parent))
    size = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            async for chunk in request.stream():
                size += len(chunk)
                if size > cap:
                    raise ApiError(413, "case_file_too_large", "The file exceeds the case upload limit (64 MB per file, 256 MB per case).")
                handle.write(chunk)
        if size == 0:
            raise ApiError(400, "case_file_empty", "The file is empty.")
        os.replace(tmp, target)
    except ClientDisconnect:
        raise ApiError(400, "upload_interrupted", "The upload was interrupted.") from None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    files[path] = size
    _write_manifest(case_id, manifest)
    _invalidate_scan(case_id)
    return {"case_id": case_id, "path": path, "bytes": size}


def _invalidate_scan(case_id: str) -> None:
    """Drop a case's scan output and cached records so the next scan reads the new files."""
    from forensics import records_parser, sql_engine

    leads.leads_file(case_id).unlink(missing_ok=True)
    leads.forget(case_id)
    records_parser._RECORDS_CACHE.pop(case_id, None)
    with sql_engine._CACHE_LOCK:
        sql_engine._CONNECTION_CACHE.pop(case_id, None)


def scan_case(case_id: str) -> dict[str, Any]:
    """Run the zero-PBC scanner on the uploaded files and return the scan summary."""
    validate_case_id(case_id)
    files = _manifest(case_id)["files"]
    if not any(name in files for name in config.LEDGER_FILENAMES):
        raise ApiError(409, "case_missing_ledger", "Upload the general ledger before mining schemes.")
    if not any(name.startswith("records/") for name in files):
        raise ApiError(409, "case_missing_records", "Upload the corporate records before mining schemes.")
    with _LOCKS_GUARD:
        lock = _SCAN_LOCKS.setdefault(case_id, threading.Lock())
    with lock:
        started = time.perf_counter()
        try:
            bundle = leads.get_bundle(case_id)
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - report a safe failure, keep details in the log
            logger.exception("case_scan_failed case=%s", case_id)
            raise ApiError(422, "case_scan_failed", f"Scheme mining could not read this case ({type(exc).__name__}).") from exc
        return {
            "case_id": case_id,
            "ledger_rows": bundle.ledger_rows,
            "unique_entries": bundle.unique_entries,
            "schemes": len(bundle.leads),
            "seconds": round(time.perf_counter() - started, 1),
        }


def install_case_routes(app: FastAPI) -> None:
    """Register the case upload and scan routes on the workbench API."""

    @app.post(CASES_PATH, status_code=201)
    def post_case() -> dict[str, Any]:
        """Create an empty uploaded case."""
        return create_case()

    @app.post("/api/cases/{case_id}/files", status_code=201)
    async def post_case_file(case_id: str, path: str, request: Request) -> dict[str, Any]:
        """Store one file (`?path=ledger.csv.gz` or `?path=records/...`) from the raw request body."""
        return await store_file(request, case_id, path)

    @app.post("/api/cases/{case_id}/scan")
    async def post_case_scan(case_id: str) -> dict[str, Any]:
        """Mine schemes in the uploaded case with the zero-PBC scanner."""
        return await run_in_threadpool(scan_case, case_id)
