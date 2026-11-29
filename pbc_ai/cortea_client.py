"""Cortea Audit Clue API client with permanent disk caching, rate limiting, and safety gates."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from pbc_ai.final_writer import serialized_final, team_units

import httpx
from pypdf import PdfReader

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://audit-clue.exe.xyz"
VALID_DATASETS = frozenset({"practice", "final"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)", re.IGNORECASE)
_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)
_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")
_IDEMPOTENCY_RE = re.compile(r"^[ -~]{1,128}$")
_logger = logging.getLogger(__name__)


class CorteaError(Exception):
    """Base error raised by CorteaClient."""


class CorteaSafetyLockError(CorteaError, PermissionError):
    """Raised when a live PBC or accusation action is blocked by safety gates."""


class CorteaAPIError(CorteaError):
    """Structured error returned by the Cortea Audit Clue API."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: str | None = None,
        reason: str | None = None,
        retryable: bool = False,
        request_id: str | None = None,
        metered_units_spent: int = 0,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.reason = reason
        self.retryable = retryable
        self.request_id = request_id
        self.metered_units_spent = metered_units_spent
        detail = f"HTTP {status_code}"
        if code:
            detail = f"{detail} [{code}]"
        if reason:
            detail = f"{detail} ({reason})"
        super().__init__(f"{detail}: {message}")


def _reported_transaction_units(payload: dict[str, Any]) -> int | None:
    """Read the server's per-request charge when supplied."""
    metered = payload.get("metered")
    units = metered.get("transaction_units") if isinstance(metered, dict) else None
    return units if type(units) is int and units >= 0 else None


def _maybe_load_dotenv() -> None:
    """Optionally load environment variables from project .env without overriding existing env."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    env_path = Path(os.environ.get("AUDIT_CLUE_ENV_PATH") or PROJECT_ROOT / ".env")
    if env_path.is_file():
        load_dotenv(env_path, override=False)


def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


def _safe_cache_key(raw: str) -> str:
    """Return a filesystem-safe cache stem that prevents path traversal."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Cache key must not be empty.")
    safe = _SAFE_KEY_RE.sub("_", cleaned).strip("._")
    if not safe or safe != cleaned or ".." in cleaned:
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:12]
        prefix = safe[:48] if safe else "key"
        return f"{prefix}_{digest}"
    return safe


def _resolve_within(directory: Path, filename: str) -> Path:
    base = directory.resolve()
    target = (base / filename).resolve()
    if target.parent != base:
        raise ValueError(f"Unsafe cache filename rejected: {filename!r}")
    return target


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, payload: Any) -> None:
    encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
    _atomic_write_bytes(path, encoded)


class _VisibleTextHTMLParser(HTMLParser):
    """Minimal stdlib HTML text extractor skipping script and style blocks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in {"script", "style"}:
            self._skip_depth += 1
        elif low in {"p", "div", "tr", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low in {"td", "th"}:
            self._chunks.append(" | ")
        elif low in {"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            stripped = data.strip()
            if stripped:
                self._chunks.append(stripped + " ")

    def text(self) -> str:
        raw = "".join(self._chunks)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _extract_document_text(content: bytes, mime_type: str, filename: str) -> str:
    """Extract readable text from PDF, HTML, CSV, text, or return a safe image marker."""
    if not content:
        return ""
    norm_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    suffix = Path(filename or "").suffix.lower()

    if norm_mime == "application/pdf" or suffix == ".pdf" or content[:5] == b"%PDF-":
        try:
            reader = PdfReader(io.BytesIO(content))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(p.strip() for p in pages if p and p.strip())
        except Exception:
            return ""

    if norm_mime.startswith("image/") or suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        label = norm_mime or f"image/{suffix.lstrip('.') or 'unknown'}"
        return f"[Image document: {filename} ({label}, {len(content)} bytes)]"

    try:
        decoded = content.decode("utf-8")
    except UnicodeDecodeError:
        decoded = content.decode("latin-1", errors="replace")

    if norm_mime == "text/html" or suffix in {".html", ".htm"}:
        parser = _VisibleTextHTMLParser()
        parser.feed(decoded)
        parser.close()
        return parser.text()

    return decoded.strip()


def _parse_content_disposition_filename(header_value: str | None) -> str | None:
    if not header_value:
        return None
    star_match = _FILENAME_STAR_RE.search(header_value)
    if star_match:
        name = Path(unquote(star_match.group(1).strip().strip('"'))).name
        if name:
            return name
    match = _FILENAME_RE.search(header_value)
    if match:
        name = Path(match.group(1).strip().strip('"')).name
        if name:
            return name
    return None


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        delay = float(header_value.strip())
    except ValueError:
        return None
    if delay < 0:
        return 0.0
    return min(delay, 60.0)


class _RateLimiter:
    """Thread-safe 60 req/min sliding window + max-concurrent semaphore limiter."""

    def __init__(
        self,
        *,
        max_requests_per_minute: int = 60,
        max_concurrent: int = 4,
        clock_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        if max_requests_per_minute < 1:
            raise ValueError("max_requests_per_minute must be >= 1")
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be >= 1")
        self._max_rpm = max_requests_per_minute
        self._window_seconds = 60.0
        self._semaphore = threading.BoundedSemaphore(max_concurrent)
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()
        self._clock = clock_fn or time.monotonic
        self._sleep = sleep_fn or time.sleep

    def _wait_for_rpm_slot(self) -> None:
        while True:
            wait_seconds = 0.0
            with self._lock:
                now = self._clock()
                cutoff = now - self._window_seconds
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()
                if len(self._timestamps) < self._max_rpm:
                    self._timestamps.append(now)
                    return
                oldest = self._timestamps[0]
                wait_seconds = max(0.001, (oldest + self._window_seconds) - now)
            self._sleep(wait_seconds)

    @contextmanager
    def acquire(self) -> Iterator[None]:
        self._semaphore.acquire()
        try:
            self._wait_for_rpm_slot()
            yield
        finally:
            self._semaphore.release()


class CorteaClient:
    """Client for Cortea Audit Clue OpenAPI v1 with caching, idempotency, and safety locks."""

    def __init__(
        self,
        dataset: str = "practice",
        *,
        base_url: str = DEFAULT_BASE_URL,
        token: str | None = None,
        cache_root: str | Path | None = None,
        demo_mode: bool = False,
        allow_main_case_pbc: bool | None = None,
        allow_submit_accusation: bool | None = None,
        max_requests_per_minute: int = 60,
        max_concurrent: int = 4,
        default_chunk_size: int = 1,
        timeout: float = 30.0,
        max_retries: int = 4,
        client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
        load_env: bool = True,
        line_ids: Collection[str] = (),
    ) -> None:
        if load_env:
            _maybe_load_dotenv()

        norm_dataset = dataset.strip().lower()
        if norm_dataset not in VALID_DATASETS:
            raise ValueError(f"Invalid dataset {dataset!r}; expected one of {sorted(VALID_DATASETS)}.")

        if default_chunk_size < 1 or default_chunk_size > 100:
            raise ValueError("default_chunk_size must be between 1 and 100.")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0.")

        self.dataset = norm_dataset
        self.base_url = base_url.rstrip("/")
        self._token = (token if token is not None else os.environ.get("CORTEA_API_TOKEN", "")).strip()
        self.demo_mode = bool(demo_mode)
        self._allow_main_case_pbc_override = allow_main_case_pbc
        self._allow_submit_accusation_override = allow_submit_accusation
        self.default_chunk_size = default_chunk_size
        self._line_ids = line_ids
        self._max_retries = max_retries
        self._sleep = sleep_fn or time.sleep
        self._limiter = _RateLimiter(
            max_requests_per_minute=max_requests_per_minute,
            max_concurrent=max_concurrent,
            clock_fn=clock_fn,
            sleep_fn=self._sleep,
        )

        root = Path(cache_root) if cache_root is not None else (PROJECT_ROOT / "raw_data" / "pbc_cache")
        self.cache_dir = root / self.dataset
        self.entries_dir = self.cache_dir / "entries"
        self.documents_dir = self.cache_dir / "documents"
        self.entries_dir.mkdir(parents=True, exist_ok=True)
        self.documents_dir.mkdir(parents=True, exist_ok=True)

        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)

    def __repr__(self) -> str:
        return (
            f"CorteaClient(dataset={self.dataset!r}, base_url={self.base_url!r}, "
            f"demo_mode={self.demo_mode!r}, token_configured={bool(self._token)!r})"
        )

    def __enter__(self) -> CorteaClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def set_demo_mode(self, enabled: bool) -> bool:
        self.demo_mode = bool(enabled)
        return self.demo_mode

    def _is_main_case_pbc_allowed(self) -> bool:
        if self._allow_main_case_pbc_override is not None:
            return bool(self._allow_main_case_pbc_override)
        return _parse_bool_env("ALLOW_MAIN_CASE_PBC", default=False)

    def _is_submit_accusation_allowed(self) -> bool:
        if self._allow_submit_accusation_override is not None:
            return bool(self._allow_submit_accusation_override)
        return _parse_bool_env("ALLOW_SUBMIT_ACCUSATION", default=False)

    @staticmethod
    def make_idempotency_key(dataset: str, transaction_ids: Sequence[str]) -> str:
        """Build a deterministic, OpenAPI-compliant Idempotency-Key for a canonical request."""
        norm_dataset = dataset.strip().lower()
        canonical_ids = sorted({str(tx).strip() for tx in transaction_ids if str(tx).strip()})
        if not canonical_ids:
            raise ValueError("Cannot build Idempotency-Key for empty transaction_ids.")
        payload = json.dumps(
            {"dataset": norm_dataset, "transaction_ids": canonical_ids},
            separators=(",", ":"),
            sort_keys=True,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:40]
        key = f"pbc-{norm_dataset}-{digest}"
        if not _IDEMPOTENCY_RE.match(key):
            raise ValueError("Generated Idempotency-Key failed format validation.")
        return key

    def _entry_cache_path(self, transaction_id: str) -> Path:
        return _resolve_within(self.entries_dir, f"{_safe_cache_key(transaction_id)}.json")

    def _doc_meta_path(self, document_id: str) -> Path:
        return _resolve_within(self.documents_dir, f"{_safe_cache_key(document_id)}.meta.json")

    def _doc_bytes_path(self, document_id: str) -> Path:
        return _resolve_within(self.documents_dir, f"{_safe_cache_key(document_id)}.bin")

    def get_cached_entry(self, transaction_id: str) -> dict[str, Any] | None:
        path = self._entry_cache_path(transaction_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict) or data.get("transaction_id") != transaction_id:
            return None
        if data.get("status") == "partial" or data.get("scope_transaction_ids") != [transaction_id]:
            return None
        return data

    def list_cached_documents(self) -> list[dict[str, Any]]:
        docs: list[dict[str, Any]] = []
        for meta_path in sorted(self.documents_dir.glob("*.meta.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(meta, dict):
                docs.append(meta)
        return docs

    def _build_url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        if not path.startswith("/"):
            path = f"/{path}"
        return f"{self.base_url}{path}"

    def _parse_error_payload(self, response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
            if isinstance(body, dict):
                return body
        except Exception:
            pass
        text = response.text.strip() if response.text else response.reason_phrase
        return {
            "code": f"HTTP_{response.status_code}",
            "message": text or f"Request failed with status {response.status_code}",
            "retryable": response.status_code in {429, 503},
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        expect_json: bool = True,
    ) -> Any:
        if not self._token:
            raise CorteaError("CORTEA_API_TOKEN is not configured.")

        req_headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json" if expect_json else "*/*",
        }
        if headers:
            req_headers.update(headers)

        url = self._build_url(path)

        # Accusation writes must reconcile standing IDs before retry.
        retries = 0 if method in {"POST", "DELETE"} and "/accuse" in path else self._max_retries
        for attempt in range(retries + 1):
            try:
                with self._limiter.acquire():
                    response = self._client.request(
                        method=method,
                        url=url,
                        json=json_body,
                        headers=req_headers,
                    )
            except httpx.TransportError as exc:
                if attempt < retries:
                    self._sleep(min(0.5 * (2**attempt), 60.0))
                    continue
                raise CorteaError(f"Cortea transport error on {method} {path}: {type(exc).__name__}") from exc

            if response.status_code in {200, 206}:
                if not expect_json:
                    return response
                try:
                    return response.json()
                except ValueError as exc:
                    raise CorteaError(f"Invalid JSON returned by Cortea {method} {path}") from exc

            err = self._parse_error_payload(response)
            retryable_conflict = response.status_code == 409 and bool(err.get("retryable"))
            should_retry = response.status_code in {429, 503} or retryable_conflict
            if should_retry and attempt < retries:
                retry_after = _parse_retry_after(response.headers.get("Retry-After"))
                delay = retry_after if retry_after is not None else min(0.5 * (2**attempt), 60.0)
                self._sleep(delay)
                continue

            raise CorteaAPIError(
                response.status_code,
                str(err.get("message") or f"HTTP {response.status_code}"),
                code=err.get("code"),
                reason=err.get("reason"),
                retryable=bool(err.get("retryable", False)),
                request_id=err.get("request_id"),
                metered_units_spent=_reported_transaction_units(err) or 0,
            )

        raise CorteaError(f"Exhausted retries for Cortea {method} {path}")

    def get_usage(self) -> dict[str, Any]:
        """Fetch current team usage for this dataset (GET /api/{dataset}/usage)."""
        data = self._request("GET", f"/api/{self.dataset}/usage")
        if not isinstance(data, dict):
            raise CorteaError("Unexpected /usage response format.")
        return data

    def _validate_transaction_ids(self, transaction_ids: Sequence[str]) -> list[str]:
        if not transaction_ids:
            raise ValueError("transaction_ids must contain at least one Entry number.")
        seen: set[str] = set()
        normalized: list[str] = []
        for raw_id in transaction_ids:
            tx_id = str(raw_id).strip()
            if not tx_id:
                raise ValueError("transaction_ids must not contain empty values.")
            if tx_id in self._line_ids:
                raise ValueError(
                    f"Invalid transaction_id {tx_id!r}: pass a ledger Entry number instead of a Line ID."
                )
            if tx_id not in seen:
                seen.add(tx_id)
                normalized.append(tx_id)
        return normalized

    def _enforce_pbc_safety_locks(self, *, confirm_live: bool) -> None:
        if self.demo_mode:
            raise CorteaSafetyLockError(
                "Demo mode is enabled: live metered POST /pbc requests are blocked."
            )
        if self.dataset == "final":
            if not self._is_main_case_pbc_allowed():
                raise CorteaSafetyLockError(
                    "Main-case PBC calls are locked: set ALLOW_MAIN_CASE_PBC=true to unlock final /pbc."
                )
            if not confirm_live:
                raise CorteaSafetyLockError(
                    "Final dataset live /pbc call requires explicit confirm_live=True."
                )

    def _persist_ready_chunk(
        self,
        chunk_ids: list[str],
        ready: dict[str, Any],
    ) -> list[dict[str, Any]]:
        now_iso = datetime.now(timezone.utc).isoformat()
        raw_docs = ready.get("documents") or []
        unavailable = list(ready.get("unavailable") or [])
        request_id = ready.get("request_id")
        dataset_version = ready.get("dataset_version")
        scope_ids = list((ready.get("resolved_scope") or {}).get("transaction_ids") or chunk_ids)

        enriched_docs: list[dict[str, Any]] = []
        for raw_doc in raw_docs:
            if not isinstance(raw_doc, dict):
                continue
            doc = dict(raw_doc)
            doc_id = str(doc.get("document_id") or "").strip()
            declared = doc.get("transaction_ids") or (
                [doc["transaction_id"]] if doc.get("transaction_id") else []
            )
            owners = [
                tx_id for tx_id in chunk_ids
                if tx_id in scope_ids and (tx_id in declared or (not declared and len(chunk_ids) == 1))
            ]
            doc["transaction_ids"] = owners
            doc["transaction_id"] = owners[0] if len(owners) == 1 else None
            enriched_docs.append(doc)

            if doc_id:
                meta_path = self._doc_meta_path(doc_id)
                existing: dict[str, Any] = {}
                if meta_path.is_file():
                    try:
                        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            existing = loaded
                    except (OSError, json.JSONDecodeError):
                        existing = {}
                merged_tx_ids = sorted(
                    set(existing.get("transaction_ids", [])) | set(owners)
                )
                merged = {**existing, **doc, "transaction_ids": merged_tx_ids}
                if len(merged_tx_ids) == 1 and not merged.get("transaction_id"):
                    merged["transaction_id"] = merged_tx_ids[0]
                _atomic_write_json(meta_path, merged)

        if (
            set(scope_ids) != set(chunk_ids)
            or any(not doc["transaction_ids"] for doc in enriched_docs)
            or (unavailable and len(chunk_ids) > 1)
        ):
            return enriched_docs

        for tx_id in chunk_ids:
            entry_docs = [
                {**d, "transaction_id": tx_id, "transaction_ids": [tx_id]}
                for d in enriched_docs if tx_id in d["transaction_ids"]
            ]
            entry_record = {
                "dataset": self.dataset,
                "transaction_id": tx_id,
                "request_id": request_id,
                "dataset_version": dataset_version,
                "status": ready.get("status", "ready"),
                "scope_transaction_ids": [tx_id],
                "documents": entry_docs,
                "unavailable": unavailable,
                "cached_at": now_iso,
            }
            _atomic_write_json(self._entry_cache_path(tx_id), entry_record)

        return enriched_docs

    def _persist_no_evidence_entry(self, tx_id: str, err: CorteaAPIError) -> None:
        entry_record = {
            "dataset": self.dataset,
            "transaction_id": tx_id,
            "request_id": err.request_id,
            "dataset_version": None,
            "status": "no_evidence",
            "scope_transaction_ids": [tx_id],
            "documents": [],
            "unavailable": [],
            "cached_at": datetime.now(timezone.utc).isoformat(),
        }
        _atomic_write_json(self._entry_cache_path(tx_id), entry_record)

    def _fetch_pbc_chunk(self, chunk_ids: list[str]) -> dict[str, Any]:
        canonical_ids = sorted(chunk_ids)
        idempotency_key = self.make_idempotency_key(self.dataset, canonical_ids)

        try:
            ready = self._request(
                "POST",
                f"/api/{self.dataset}/pbc",
                json_body={"transaction_ids": canonical_ids},
                headers={"Idempotency-Key": idempotency_key},
            )
        except CorteaAPIError as exc:
            if exc.status_code == 422 and exc.reason == "no_evidence" and len(canonical_ids) == 1:
                self._persist_no_evidence_entry(canonical_ids[0], exc)
                return {
                    "documents": [],
                    "unavailable": [],
                    "usage": None,
                    "metered_units_spent": 0,
                    "idempotency_keys": [idempotency_key],
                }
            raise

        if not isinstance(ready, dict):
            raise CorteaError("Unexpected /pbc response format.")

        docs = self._persist_ready_chunk(canonical_ids, ready)
        units = _reported_transaction_units(ready)

        return {
            "documents": docs,
            "unavailable": list(ready.get("unavailable") or []),
            "usage": ready.get("usage"),
            "metered_units_spent": len(canonical_ids) if units is None else units,
            "idempotency_keys": [idempotency_key],
        }

    @serialized_final
    def request_pbc(
        self,
        transaction_ids: Sequence[str],
        confirm_live: bool = False,
        *,
        chunk_size: int | None = None,
        download_documents: bool = False,
    ) -> dict[str, Any]:
        """Fetch one Entry per call by default and retry rejected batches as individual entries."""
        normalized_ids = self._validate_transaction_ids(transaction_ids)

        cached_ids: list[str] = []
        uncached_ids: list[str] = []
        collected_docs: list[dict[str, Any]] = []
        collected_unavailable: list[dict[str, Any]] = []

        for tx_id in normalized_ids:
            cached = self.get_cached_entry(tx_id)
            if cached is not None:
                cached_ids.append(tx_id)
                collected_docs.extend(cached.get("documents") or [])
                collected_unavailable.extend(cached.get("unavailable") or [])
            else:
                uncached_ids.append(tx_id)

        metered_units_spent = 0
        latest_usage: dict[str, Any] | None = None
        idempotency_keys: list[str] = []
        fetched_ids: list[str] = []

        if uncached_ids:
            self._enforce_pbc_safety_locks(confirm_live=confirm_live)
            effective_chunk = self.default_chunk_size if chunk_size is None else chunk_size
            if effective_chunk < 1 or effective_chunk > 100:
                raise ValueError("chunk_size must be between 1 and 100.")

            baseline = team_units(self) if self.dataset == "final" else None
            try:
                pending = deque(
                    uncached_ids[start : start + effective_chunk]
                    for start in range(0, len(uncached_ids), effective_chunk)
                )
                while pending:
                    chunk = pending.popleft()
                    try:
                        chunk_result = self._fetch_pbc_chunk(chunk)
                    except CorteaAPIError as exc:
                        if exc.status_code != 422 or exc.reason != "too_broad":
                            raise
                        metered_units_spent += exc.metered_units_spent
                        if len(chunk) > 1:
                            _logger.warning("Cortea 422 too_broad for %d entries; retrying individually", len(chunk))
                            pending.extendleft([tx_id] for tx_id in reversed(sorted(chunk)))
                        else:
                            _logger.warning("Cortea 422 too_broad for entry %s; skipping", chunk[0])
                            collected_unavailable.append({
                                "reference": chunk[0],
                                "status": "unavailable",
                                "reason": "too_broad",
                            })
                        continue
                    fetched_ids.extend(chunk)
                    collected_docs.extend(chunk_result["documents"])
                    collected_unavailable.extend(chunk_result["unavailable"])
                    if chunk_result["usage"] is not None:
                        latest_usage = chunk_result["usage"]
                    metered_units_spent += chunk_result["metered_units_spent"]
                    idempotency_keys.extend(chunk_result["idempotency_keys"])
            finally:
                if baseline is not None:
                    metered_units_spent = team_units(self) - baseline

        deduped_docs: list[dict[str, Any]] = []
        seen_doc_ids: dict[str, int] = {}
        for doc in collected_docs:
            doc_id = str(doc.get("document_id") or "")
            if doc_id and doc_id in seen_doc_ids:
                existing = deduped_docs[seen_doc_ids[doc_id]]
                owners = sorted(set(existing.get("transaction_ids") or ()) | set(doc.get("transaction_ids") or ()))
                existing.update(transaction_ids=owners, transaction_id=owners[0] if len(owners) == 1 else None)
                continue
            if doc_id:
                seen_doc_ids[doc_id] = len(deduped_docs)
            if download_documents and doc_id:
                full_doc = self.get_document(doc_id)
                merged = {
                    **doc, **full_doc,
                    "transaction_id": doc.get("transaction_id"),
                    "transaction_ids": doc.get("transaction_ids"),
                }
                deduped_docs.append(merged)
            else:
                deduped_docs.append(doc)

        deduped_unavailable: list[dict[str, Any]] = []
        seen_unavail: set[tuple[str, str]] = set()
        for item in collected_unavailable:
            key = (str(item.get("reference") or ""), str(item.get("status") or ""))
            if key not in seen_unavail:
                seen_unavail.add(key)
                deduped_unavailable.append(item)

        return {
            "dataset": self.dataset,
            "requested_transaction_ids": normalized_ids,
            "cached_transaction_ids": cached_ids,
            "fetched_transaction_ids": fetched_ids,
            "from_cache": len(uncached_ids) == 0,
            "documents": deduped_docs,
            "unavailable": deduped_unavailable,
            "usage": latest_usage,
            "metered_units_spent": metered_units_spent,
            "idempotency_keys": idempotency_keys,
        }

    def get_document(self, document_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        """Download and permanently cache a granted document's bytes, metadata, and extracted text."""
        doc_id = str(document_id).strip()
        if not doc_id:
            raise ValueError("document_id must not be empty.")

        meta_path = self._doc_meta_path(doc_id)
        bytes_path = self._doc_bytes_path(doc_id)

        existing_meta: dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing_meta = loaded
            except (OSError, json.JSONDecodeError):
                existing_meta = {}

        if not force_refresh and existing_meta and bytes_path.is_file():
            if "extracted_text" not in existing_meta:
                raw_bytes = bytes_path.read_bytes()
                mime = str(
                    existing_meta.get("mime_type")
                    or existing_meta.get("content_type")
                    or "application/octet-stream"
                )
                filename = str(existing_meta.get("filename") or f"{doc_id}.bin")
                extracted = _extract_document_text(raw_bytes, mime, filename)
                existing_meta["extracted_text"] = extracted
                existing_meta["text_excerpt"] = extracted[:2000]
                _atomic_write_json(meta_path, existing_meta)
            return {
                **existing_meta,
                "local_path": str(bytes_path),
                "from_cache": True,
            }

        response: httpx.Response = self._request(
            "GET",
            f"/api/{self.dataset}/documents/{doc_id}",
            expect_json=False,
        )
        content = response.content
        computed_sha = hashlib.sha256(content).hexdigest()
        header_sha = (response.headers.get("X-Content-SHA256") or "").strip().lower()
        if header_sha and not hmac.compare_digest(computed_sha, header_sha):
            raise CorteaError(
                f"SHA-256 mismatch downloading document {doc_id}: expected {header_sha}, got {computed_sha}."
            )

        content_type_header = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip()
        mime_type = (
            content_type_header
            or str(existing_meta.get("content_type") or existing_meta.get("mime_type") or "application/octet-stream")
        )
        filename = (
            str(existing_meta.get("filename") or "").strip()
            or _parse_content_disposition_filename(response.headers.get("Content-Disposition"))
            or f"{doc_id}.bin"
        )
        extracted_text = _extract_document_text(content, mime_type, filename)

        _atomic_write_bytes(bytes_path, content)
        record = {
            **existing_meta,
            "document_id": doc_id,
            "transaction_id": existing_meta.get("transaction_id"),
            "filename": filename,
            "content_type": mime_type,
            "mime_type": mime_type,
            "bytes": len(content),
            "sha256": computed_sha,
            "download_path": existing_meta.get("download_path")
            or f"/api/{self.dataset}/documents/{doc_id}",
            "local_path": str(bytes_path),
            "extracted_text": extracted_text,
            "text_excerpt": extracted_text[:2000],
            "downloaded_at": datetime.now(timezone.utc).isoformat(),
        }
        _atomic_write_json(meta_path, record)
        return {**record, "from_cache": False}

    def download_file(
        self,
        file_id: str,
        *,
        dest_path: str | Path | None = None,
        byte_range: str | None = None,
    ) -> bytes:
        """Download ledger or records zip via GET /api/{dataset}/downloads/{file_id}."""
        clean_id = str(file_id).strip()
        if not clean_id:
            raise ValueError("file_id must not be empty.")
        headers = {"Range": byte_range} if byte_range else None
        response: httpx.Response = self._request(
            "GET",
            f"/api/{self.dataset}/downloads/{clean_id}",
            headers=headers,
            expect_json=False,
        )
        if dest_path is not None:
            _atomic_write_bytes(Path(dest_path), response.content)
        return response.content

    def list_accusations(self) -> list[dict[str, Any]]:
        """List standing accusations for this dataset (GET /api/{dataset}/accuse)."""
        data = self._request("GET", f"/api/{self.dataset}/accuse")
        if not isinstance(data, dict):
            raise CorteaError("Unexpected GET /accuse response format.")
        accusations = data.get("accusations")
        if not isinstance(accusations, list):
            raise CorteaError("Missing standing accusations list")
        return accusations

    def _validate_accusation_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Accusation payload must be a dict.")

        name = str(payload.get("name") or "").strip()
        if len(name) < 2 or len(name) > 120:
            raise ValueError("Accusation 'name' must be between 2 and 120 characters.")

        tx_ids = self._validate_transaction_ids(payload.get("transaction_ids") or [])
        if len(tx_ids) > 100:
            raise ValueError("Accusation 'transaction_ids' must contain at most 100 Entry numbers.")

        raw_doc_ids = payload.get("document_ids") or []
        doc_ids = [str(d).strip() for d in raw_doc_ids if str(d).strip()]
        if not doc_ids or len(doc_ids) > 20:
            raise ValueError("Accusation 'document_ids' must contain 1 to 20 document IDs.")

        reasoning = str(payload.get("reasoning") or "").strip()
        if len(reasoning) < 50 or len(reasoning) > 4000:
            raise ValueError("Accusation 'reasoning' must be between 50 and 4000 characters.")

        clean: dict[str, Any] = {
            "name": name,
            "transaction_ids": tx_ids,
            "document_ids": doc_ids,
            "reasoning": reasoning,
        }
        employee_id = payload.get("employee_id")
        if employee_id is not None and str(employee_id).strip():
            clean["employee_id"] = str(employee_id).strip()
        return clean

    @serialized_final
    def submit_accusation(self, payload: dict[str, Any], confirm_submit: bool = False) -> dict[str, Any]:
        """Submit an accusation (POST /api/{dataset}/accuse) gated by safety locks."""
        if self.demo_mode:
            raise CorteaSafetyLockError("Demo mode is enabled: accusation submission is blocked.")
        if not confirm_submit:
            raise CorteaSafetyLockError("Submitting an accusation requires explicit confirm_submit=True.")
        if self.dataset == "final" and not self._is_submit_accusation_allowed():
            raise CorteaSafetyLockError(
                "Final accusation submission is locked: set ALLOW_SUBMIT_ACCUSATION=true to unlock."
            )

        clean_payload = self._validate_accusation_payload(payload)
        data = self._request("POST", f"/api/{self.dataset}/accuse", json_body=clean_payload)
        if not isinstance(data, dict):
            raise CorteaError("Unexpected POST /accuse response format.")
        return data

    @serialized_final
    def withdraw_accusation(self, accusation_id: str) -> dict[str, Any]:
        """Withdraw a standing Final accusation (DELETE /api/final/accuse/{accusation_id})."""
        if self.demo_mode:
            raise CorteaSafetyLockError("Demo mode is enabled: withdrawing an accusation is blocked.")
        if self.dataset != "final":
            raise ValueError("Only final dataset accusations can be withdrawn.")
        if not self._is_submit_accusation_allowed():
            raise CorteaSafetyLockError(
                "Final accusation management is locked: set ALLOW_SUBMIT_ACCUSATION=true to unlock."
            )
        clean_id = str(accusation_id).strip()
        if not clean_id:
            raise ValueError("accusation_id must not be empty.")
        data = self._request("DELETE", f"/api/{self.dataset}/accuse/{clean_id}")
        if not isinstance(data, dict):
            raise CorteaError("Unexpected DELETE /accuse response format.")
        return data
