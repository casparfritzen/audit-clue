"""Staged, resumable Final-day investigation and accusation driver for Audit Clue.

Overview:
    Provides an operator-grade, eight-subcommand CLI (`download`, `scan`, `plan`,
    `investigate`, `shortlist`, `submit`, `withdraw`, `status`) that turns Sunday's
    09:00-13:30 Final window into a rehearsed, disk-resumable procedure while reusing
    `CorteaClient`, the zero-PBC forensic scanner/reconcilers, the Gemini investigator,
    and `evaluate_accusation_gate` by import.

Use Cases:
    - Running the live Final case with hard two-key safety locks (`--i-am-sure-final`
      plus `ALLOW_MAIN_CASE_PBC=true`), a global unit ceiling (default 60, requiring
      `--allow-above-ceiling` to exceed), a between-request kill-switch file, and
      human-only approval sheets before any accusation is submitted.
    - Rehearsing every stage end-to-end at zero network PBC cost against the Practice
      on-disk cache (`--dataset practice`) or against synthetic Gym cases conforming to
      `docs/GYM_CONTRACT.md` (`--local-case DIR`, never touching `truth.json`).
    - Falling back deterministically (`--deterministic-only` or automatic outage fallback)
      if Gemini APIs return sustained `503`/`429` errors during the Final window.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
from pydantic import ValidationError

from backend.schemas import AccusationDraft
from forensics.pull_evidence import evidence_target
from forensics.case_schema import LEDGER_FIELDS, REQUIRED_LEDGER_FIELDS, resolve_headers
from forensics.case_ids import split_person_reference
from forensics.detectors import run_all_detectors
from forensics.reconcilers import run_reconcilers_with_clears
from forensics.records_parser import load_records
from forensics.run_scan import run_zero_pbc_scan
from forensics.scan_metrics import format_detector_metrics
from forensics.sql_engine import get_ledger_connection
from pbc_ai.final_writer import serialized_final, team_units
from pbc_ai.accusation_gate import (
    AccusationGateResult,
    evaluate_accusation_gate,
    extract_actor_evidence,
)
from pbc_ai.appeal import (
    AppealCourtDisposition,
    _delegation_scope_covers_entry,
    _to_date,
    apply_appeal_court,
    build_person_screen_index,
    find_person_payroll_entry,
    make_gemini_free_text_caller,
)
from pbc_ai.config import (
    FINAL_APPROVAL_ONLY_ROLES,
    FINAL_APPROVAL_ONLY_TYPOLOGIES,
    FINAL_DATASET,
    FINAL_DELEGATIONS_PER_ENTRY_PERSON,
    FINAL_DEFAULT_UNIT_CEILING,
    GEMINI_MAX_RESPONSE_TOKENS,
    PRACTICE_DATASET,
    FinalRunConfig,
    PracticeLoopConfig,
    load_final_config,
)
from pbc_ai.cortea_client import (
    CorteaAPIError,
    CorteaClient,
    CorteaError,
    CorteaSafetyLockError,
    _atomic_write_bytes,
    _atomic_write_json,
    _extract_document_text,
    _maybe_load_dotenv,
    _parse_bool_env,
    _resolve_within,
    _safe_cache_key,
)
from pbc_ai.gemini_verifier import (
    GeminiCallLimitError,
    _PersistentCallCounter,
    extract_document_text,
)
from pbc_ai.model_preflight import ModelPreflightError, configured_gemini_key, preflight_primary_model
from pbc_ai.practice_loop import (
    PracticeGeminiInvestigator,
    PracticeLeadDecision,
    StaffAndPolicyIndex,
    _append_genai_log,
    _is_model_unavailable_error,
    _is_operational_limit_error,
    _is_transient_gemini_error,
    _norm,
)

EXPECTED_LEDGER_COLUMNS: tuple[str, ...] = tuple(LEDGER_FIELDS)

NOISY_SINGLE_UNIT_TYPOLOGIES: frozenset[str] = frozenset(
    {
        "sod_self_approval",
        "delegation_bypass",
        "authority_limit_breach",
        "fast_pay_terms_violation",
        "expense_approval_bypass",
        "expense_peer_outlier",
        "access_rights_sod",
    }
)

_SIGNED_FOR_RE = re.compile(
    r"Signed\s+for\s+[^:\n|]{2,80}?\s*[:|]\s*([A-Z][^\n|]+)",
    re.IGNORECASE,
)
_ACCT_TOKEN_RE = re.compile(r"\bACCT-\d{5,}\b", re.IGNORECASE)


class FinalSafetyError(CorteaSafetyLockError):
    """Raised when a Final-day safety rail blocks an unapproved, over-budget, or unsafe action."""


class CacheMissSkipError(CorteaError):
    """Raised internally in cache-only Practice rehearsal when an entry is not cached on disk."""


def _utc_now() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


def _read_json_if_exists(path: Path, default: Any = None) -> Any:
    """Load JSON from disk if `path` exists and is valid, otherwise return `default`."""
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def check_kill_switch(cfg: FinalRunConfig) -> Path | None:
    """Return the active kill-switch file path if present, or None when clear to proceed."""
    candidates = (
        cfg.kill_switch_path,
        cfg.state_dir / "KILL_SWITCH",
        cfg.raw_data_dir / "KILL_SWITCH",
    )
    for path in candidates:
        if path.exists():
            return path
    return None


def enforce_final_live_gate(
    cfg: FinalRunConfig,
    *,
    stage: str,
    i_am_sure_final: bool,
    dry_run: bool,
) -> None:
    """Require explicit operator consent and the applicable env gates for live Final writes."""
    if dry_run or cfg.local_case_dir is not None or cfg.dataset != FINAL_DATASET:
        return
    if not i_am_sure_final:
        raise FinalSafetyError(
            f"Refusing live '{stage}' on dataset='final': pass explicit --i-am-sure-final."
        )
    if not _parse_bool_env("ALLOW_MAIN_CASE_PBC", default=False):
        raise FinalSafetyError(
            f"Refusing live '{stage}' on dataset='final': environment variable "
            "ALLOW_MAIN_CASE_PBC=true is required."
        )
    if stage in {"submit", "withdraw"} and not _parse_bool_env("ALLOW_SUBMIT_ACCUSATION", default=False):
        raise FinalSafetyError(
            f"Refusing live '{stage}' on dataset='final': environment variable "
            "ALLOW_SUBMIT_ACCUSATION=true is required."
        )


def enforce_ceiling_configuration(
    cfg: FinalRunConfig,
    *,
    requested_budget: int | None = None,
    allow_above_ceiling: bool = False,
) -> int:
    """Validate global unit ceiling rules and return the effective hard unit ceiling."""
    if cfg.unit_ceiling > FINAL_DEFAULT_UNIT_CEILING and not allow_above_ceiling:
        raise FinalSafetyError(
            f"Configured unit_ceiling ({cfg.unit_ceiling}) exceeds default global ceiling "
            f"({FINAL_DEFAULT_UNIT_CEILING}); pass --allow-above-ceiling to raise it."
        )
    if requested_budget is not None and requested_budget > cfg.unit_ceiling and not allow_above_ceiling:
        raise FinalSafetyError(
            f"Requested --budget {requested_budget} exceeds unit ceiling ({cfg.unit_ceiling}); "
            "pass --allow-above-ceiling to exceed the ceiling."
        )
    return cfg.unit_ceiling


def _resolve_dataset_dir(cfg: FinalRunConfig) -> Path:
    """Return the filesystem directory containing `ledger.csv.gz` and `records/`."""
    if cfg.local_case_dir is not None:
        return cfg.local_case_dir
    return cfg.raw_data_dir / cfg.dataset


def _resolve_scanner_dataset_key(cfg: FinalRunConfig) -> str:
    """Return the dataset key accepted by `forensics` loaders (`load_records` / `get_ledger_connection`)."""
    if cfg.local_case_dir is not None:
        return str(cfg.local_case_dir.resolve())
    target_dir = (cfg.raw_data_dir / cfg.dataset).resolve()
    default_raw = (Path(__file__).resolve().parent.parent / "raw_data").resolve()
    if cfg.raw_data_dir.resolve() == default_raw:
        return cfg.dataset
    return str(target_dir)


class LocalGymCaseClient:
    """Offline Cortea API stand-in backed by a `GYM_CONTRACT.md` directory (`documents/manifest.json`).

    Hard rule: `truth.json` is strictly off-limits and must never be opened or read.
    """

    def __init__(self, case_dir: Path, *, cache_root: Path) -> None:
        """Initialize the local case stand-in and load `documents/manifest.json`."""
        self.dataset = "local"
        self.case_dir = case_dir.resolve()
        if not self.case_dir.is_dir():
            raise FileNotFoundError(f"Local case directory not found: {self.case_dir}")

        manifest_path = self._guard_not_truth(self.case_dir / "documents" / "manifest.json")
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Gym manifest.json not found: {manifest_path}")
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(raw_manifest, dict):
            raise ValueError(f"Invalid manifest.json in {self.case_dir}")
        self._manifest: dict[str, list[dict[str, Any]]] = raw_manifest

        self.cache_dir = cache_root / f"local_{self.case_dir.name}"
        self.entries_dir = self.cache_dir / "entries"
        self.documents_dir = self.cache_dir / "documents"
        self.entries_dir.mkdir(parents=True, exist_ok=True)
        self.documents_dir.mkdir(parents=True, exist_ok=True)
        self._usage_path = self.cache_dir / "usage_state.json"
        self._accusations_path = self.cache_dir / "accusations_state.json"

    @staticmethod
    def _guard_not_truth(path: Path) -> Path:
        """Refuse any attempt to touch `truth.json`."""
        if path.name.lower() == "truth.json":
            raise FinalSafetyError("LocalGymCaseClient strictly forbids reading truth.json.")
        return path

    def close(self) -> None:
        """No-op close for context-manager compatibility with `CorteaClient`."""

    def __enter__(self) -> LocalGymCaseClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _entry_cache_path(self, tx_id: str) -> Path:
        return _resolve_within(self.entries_dir, f"{_safe_cache_key(tx_id)}.json")

    def _doc_meta_path(self, doc_id: str) -> Path:
        return _resolve_within(self.documents_dir, f"{_safe_cache_key(doc_id)}.meta.json")

    def _doc_bytes_path(self, doc_id: str) -> Path:
        return _resolve_within(self.documents_dir, f"{_safe_cache_key(doc_id)}.bin")

    def _load_usage_state(self) -> dict[str, Any]:
        default = {
            "requests": 0,
            "unique_transaction_ids": 0,
            "source_requests": 0,
            "bytes_downloaded": 0,
            "transaction_units": 0,
            "question_documents": 0,
            "metered_units": 0,
            "_seen_ids": [],
        }
        loaded = _read_json_if_exists(self._usage_path, default)
        return loaded if isinstance(loaded, dict) else default

    def get_usage(self) -> dict[str, Any]:
        """Return simulated Cortea usage counters excluding internal tracking keys."""
        state = self._load_usage_state()
        return {k: v for k, v in state.items() if not k.startswith("_")}

    def get_cached_entry(self, transaction_id: str) -> dict[str, Any] | None:
        """Return cached entry record if already pulled during this local case run."""
        return _read_json_if_exists(self._entry_cache_path(transaction_id))

    def get_document(self, document_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        """Load a cached local-case document's metadata, text, and local binary path."""
        del force_refresh
        meta = _read_json_if_exists(self._doc_meta_path(document_id))
        if not isinstance(meta, dict):
            raise CorteaError(f"Document not found in local cache: {document_id}")
        bytes_path = self._doc_bytes_path(document_id)
        return {**meta, "local_path": str(bytes_path), "from_cache": True}

    def request_pbc(
        self,
        transaction_ids: Sequence[str],
        confirm_live: bool = False,
        *,
        chunk_size: int | None = None,
        download_documents: bool = False,
    ) -> dict[str, Any]:
        """Serve document bundles from `documents/<Entry number>/` and meter 1 unit per ready ID."""
        del confirm_live, chunk_size
        norm_ids = [str(t).strip() for t in transaction_ids if str(t).strip()]
        if not norm_ids:
            raise ValueError("transaction_ids must not be empty.")

        cached_ids: list[str] = []
        fetched_ids: list[str] = []
        collected_docs: list[dict[str, Any]] = []
        units_spent = 0
        idempotency_keys: list[str] = []

        usage_state = self._load_usage_state()
        seen_ids = set(usage_state.get("_seen_ids") or [])

        for tx_id in norm_ids:
            cached = self.get_cached_entry(tx_id)
            if cached is not None:
                cached_ids.append(tx_id)
                for raw_doc in cached.get("documents") or []:
                    did = str(raw_doc.get("document_id") or "")
                    if download_documents and did:
                        collected_docs.append({**raw_doc, **self.get_document(did)})
                    else:
                        collected_docs.append(raw_doc)
                continue

            idem = CorteaClient.make_idempotency_key("practice", [tx_id])
            idempotency_keys.append(idem)
            fetched_ids.append(tx_id)
            manifest_items = self._manifest.get(tx_id) or []

            if not manifest_items:
                entry_record = {
                    "dataset": "local",
                    "transaction_id": tx_id,
                    "status": "no_evidence",
                    "scope_transaction_ids": [tx_id],
                    "documents": [],
                    "unavailable": [],
                    "cached_at": _utc_now(),
                }
                _atomic_write_json(self._entry_cache_path(tx_id), entry_record)
                continue

            entry_docs: list[dict[str, Any]] = []
            bytes_added = 0
            for idx, item in enumerate(manifest_items, start=1):
                fname = str(item.get("filename") or f"doc-{idx}.bin")
                mime = str(item.get("mime_type") or "application/octet-stream")
                src_file = self._guard_not_truth(self.case_dir / "documents" / tx_id / fname)
                if not src_file.is_file():
                    continue
                content = src_file.read_bytes()
                sha = hashlib.sha256(content).hexdigest()
                doc_id = f"d-local-{_safe_cache_key(tx_id)}-{idx:02d}-{sha[:10]}"
                extracted = _extract_document_text(content, mime, fname)

                bin_path = self._doc_bytes_path(doc_id)
                _atomic_write_bytes(bin_path, content)
                doc_meta = {
                    "document_id": doc_id,
                    "transaction_id": tx_id,
                    "transaction_ids": [tx_id],
                    "filename": fname,
                    "content_type": mime,
                    "mime_type": mime,
                    "document_type": item.get("document_type"),
                    "bytes": len(content),
                    "sha256": sha,
                    "local_path": str(bin_path),
                    "extracted_text": extracted,
                    "text_excerpt": extracted[:2000],
                    "downloaded_at": _utc_now(),
                }
                _atomic_write_json(self._doc_meta_path(doc_id), doc_meta)
                entry_docs.append(doc_meta)
                collected_docs.append(doc_meta)
                bytes_added += len(content)

            entry_record = {
                "dataset": "local",
                "transaction_id": tx_id,
                "status": "ready" if entry_docs else "no_evidence",
                "scope_transaction_ids": [tx_id],
                "documents": entry_docs,
                "unavailable": [],
                "cached_at": _utc_now(),
            }
            _atomic_write_json(self._entry_cache_path(tx_id), entry_record)

            if entry_docs:
                units_spent += 1
                usage_state["requests"] = int(usage_state.get("requests", 0)) + 1
                usage_state["transaction_units"] = int(usage_state.get("transaction_units", 0)) + 1
                usage_state["metered_units"] = int(usage_state.get("metered_units", 0)) + 1
                usage_state["bytes_downloaded"] = int(usage_state.get("bytes_downloaded", 0)) + bytes_added
                seen_ids.add(tx_id)
                usage_state["unique_transaction_ids"] = len(seen_ids)
                usage_state["_seen_ids"] = sorted(seen_ids)
                _atomic_write_json(self._usage_path, usage_state)

        return {
            "dataset": "local",
            "requested_transaction_ids": norm_ids,
            "cached_transaction_ids": cached_ids,
            "fetched_transaction_ids": fetched_ids,
            "from_cache": len(fetched_ids) == 0,
            "documents": collected_docs,
            "unavailable": [],
            "usage": self.get_usage(),
            "metered_units_spent": units_spent,
            "idempotency_keys": idempotency_keys,
        }

    def list_accusations(self) -> list[dict[str, Any]]:
        """List active (non-withdrawn) accusations recorded in local rehearsal state."""
        rows = _read_json_if_exists(self._accusations_path, [])
        if not isinstance(rows, list):
            return []
        return [r for r in rows if not r.get("withdrawn")]

    def submit_accusation(self, payload: dict[str, Any], confirm_submit: bool = False) -> dict[str, Any]:
        """Record a local rehearsal accusation without reading `truth.json` (mirrors Final null verdict)."""
        if not confirm_submit:
            raise CorteaSafetyLockError("confirm_submit=True is required.")
        rows = _read_json_if_exists(self._accusations_path, [])
        if not isinstance(rows, list):
            rows = []
        standing = [r for r in rows if not r.get("withdrawn")]
        if len(standing) >= 200:
            raise CorteaAPIError(409, "Maximum 200 standing accusations reached.")

        acc_id = f"local-acc-{len(rows) + 1:04d}"
        rec = {
            "accusation_id": acc_id,
            "name": payload["name"],
            "employee_id": payload.get("employee_id"),
            "transaction_ids": list(payload["transaction_ids"]),
            "document_ids": list(payload["document_ids"]),
            "reasoning": payload["reasoning"],
            "correct": None,
            "inserted_at": _utc_now(),
            "withdrawn": False,
        }
        rows.append(rec)
        _atomic_write_json(self._accusations_path, rows)
        remaining = max(0, 200 - (len(standing) + 1))
        return {
            "recorded": True,
            "correct": None,
            "remaining": remaining,
            "accusation_id": acc_id,
            "message": "Recorded in local rehearsal mode (truth.json untouched).",
        }

    def withdraw_accusation(self, accusation_id: str) -> dict[str, Any]:
        """Withdraw a standing local rehearsal accusation by ID."""
        rows = _read_json_if_exists(self._accusations_path, [])
        if not isinstance(rows, list):
            rows = []
        for row in rows:
            if row.get("accusation_id") == accusation_id and not row.get("withdrawn"):
                row["withdrawn"] = True
                row["withdrawn_at"] = _utc_now()
                _atomic_write_json(self._accusations_path, rows)
                return {"withdrawn": True}
        raise CorteaAPIError(404, f"No standing accusation with id {accusation_id!r}.")


class CacheOnlyPracticeClient:
    """Zero-network Practice rehearsal client reading strictly from `raw_data/pbc_cache/practice/`."""

    def __init__(self, cache_root: Path) -> None:
        """Bind to an existing Practice PBC cache directory without opening network sockets."""
        self.dataset = PRACTICE_DATASET
        self.cache_dir = cache_root / PRACTICE_DATASET
        self.entries_dir = self.cache_dir / "entries"
        self.documents_dir = self.cache_dir / "documents"

    def close(self) -> None:
        """No-op close for context-manager compatibility."""

    def __enter__(self) -> CacheOnlyPracticeClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _entry_cache_path(self, tx_id: str) -> Path:
        return _resolve_within(self.entries_dir, f"{_safe_cache_key(tx_id)}.json")

    def _doc_meta_path(self, doc_id: str) -> Path:
        return _resolve_within(self.documents_dir, f"{_safe_cache_key(doc_id)}.meta.json")

    def _doc_bytes_path(self, doc_id: str) -> Path:
        return _resolve_within(self.documents_dir, f"{_safe_cache_key(doc_id)}.bin")

    def get_cached_entry(self, transaction_id: str) -> dict[str, Any] | None:
        """Load cached Practice entry metadata if present on disk."""
        return _read_json_if_exists(self._entry_cache_path(transaction_id))

    def get_document(self, document_id: str, *, force_refresh: bool = False) -> dict[str, Any]:
        """Load cached Practice document metadata and rebind `local_path` to this worktree."""
        del force_refresh
        meta = _read_json_if_exists(self._doc_meta_path(document_id)) or {"document_id": document_id}
        bin_path = self._doc_bytes_path(document_id)
        if bin_path.is_file():
            meta["local_path"] = str(bin_path)
            if "extracted_text" not in meta:
                mime = str(meta.get("mime_type") or meta.get("content_type") or "application/octet-stream")
                fname = str(meta.get("filename") or f"{document_id}.bin")
                txt = _extract_document_text(bin_path.read_bytes(), mime, fname)
                meta["extracted_text"] = txt
                meta["text_excerpt"] = txt[:2000]
        return {**meta, "from_cache": True}

    def request_pbc(
        self,
        transaction_ids: Sequence[str],
        confirm_live: bool = False,
        *,
        chunk_size: int | None = None,
        download_documents: bool = False,
    ) -> dict[str, Any]:
        """Return cached Practice documents or raise `CacheMissSkipError` if uncached."""
        del confirm_live, chunk_size
        norm_ids = [str(t).strip() for t in transaction_ids if str(t).strip()]
        docs: list[dict[str, Any]] = []
        unavail: list[dict[str, Any]] = []
        seen_docs: set[str] = set()

        for tx_id in norm_ids:
            cached = self.get_cached_entry(tx_id)
            if cached is None:
                raise CacheMissSkipError(
                    f"Entry {tx_id} is not in Practice disk cache (pass --allow-practice-requests for live API)."
                )
            scope_ids = [str(s) for s in (cached.get("scope_transaction_ids") or []) if str(s)]
            other_tails = {
                s.rsplit("-", 1)[-1].lstrip("0")
                for s in scope_ids
                if s != tx_id and "-" in s and s.rsplit("-", 1)[-1].lstrip("0")
            }
            unavail.extend(cached.get("unavailable") or [])
            for raw_doc in cached.get("documents") or []:
                fname = str(raw_doc.get("filename") or "")
                if other_tails and any(f"-{tail}." in fname for tail in other_tails):
                    # Filter out documents belonging to another entry from legacy multi-ID Practice batches.
                    continue
                did = str(raw_doc.get("document_id") or "")
                if did and did in seen_docs:
                    continue
                if did:
                    seen_docs.add(did)
                if download_documents and did:
                    full_doc = self.get_document(did)
                    docs.append({**raw_doc, **full_doc})
                else:
                    docs.append(raw_doc)

        return {
            "dataset": PRACTICE_DATASET,
            "requested_transaction_ids": norm_ids,
            "cached_transaction_ids": norm_ids,
            "fetched_transaction_ids": [],
            "from_cache": True,
            "documents": docs,
            "unavailable": unavail,
            "usage": self.get_usage(),
            "metered_units_spent": 0,
            "idempotency_keys": [],
        }

    def get_usage(self) -> dict[str, Any]:
        """Read cached Practice usage from `practice_loop_state.json` if present."""
        loop_state = _read_json_if_exists(self.cache_dir / "practice_loop_state.json", {})
        usage = loop_state.get("cortea_usage") if isinstance(loop_state, dict) else None
        if isinstance(usage, dict):
            return usage
        entries_count = len(list(self.entries_dir.glob("*.json"))) if self.entries_dir.is_dir() else 0
        return {
            "requests": entries_count,
            "unique_transaction_ids": entries_count,
            "source_requests": 0,
            "bytes_downloaded": 0,
            "transaction_units": entries_count,
            "question_documents": 0,
            "metered_units": entries_count,
        }

    def list_accusations(self) -> list[dict[str, Any]]:
        """Read cached Practice standing accusations from `practice_loop_state.json`."""
        loop_state = _read_json_if_exists(self.cache_dir / "practice_loop_state.json", {})
        standing = loop_state.get("standing_accusations") if isinstance(loop_state, dict) else None
        return list(standing) if isinstance(standing, list) else []

    def submit_accusation(self, payload: dict[str, Any], confirm_submit: bool = False) -> dict[str, Any]:
        """Block live Practice accusations unless `--allow-practice-requests` is enabled."""
        del payload, confirm_submit
        raise FinalSafetyError(
            "Cache-only Practice rehearsal blocks live POST /accuse; pass --allow-practice-requests or --dry-run."
        )

    def withdraw_accusation(self, accusation_id: str) -> dict[str, Any]:
        """Reject withdrawal on Practice dataset per OpenAPI specification."""
        del accusation_id
        raise ValueError("Only final dataset accusations can be withdrawn.")


def _build_client(
    cfg: FinalRunConfig,
    *,
    allow_practice_requests: bool = False,
    i_am_sure_final: bool = False,
    injected_client: Any | None = None,
) -> Any:
    """Create the appropriate client (`injected_client`, `LocalGymCaseClient`, cache-only, or `CorteaClient`)."""
    if injected_client is not None:
        return injected_client
    cache_root = cfg.raw_data_dir / "pbc_cache"
    if cfg.local_case_dir is not None:
        return LocalGymCaseClient(cfg.local_case_dir, cache_root=cache_root)
    if cfg.dataset == PRACTICE_DATASET and not allow_practice_requests:
        return CacheOnlyPracticeClient(cache_root=cache_root)

    allow_final_live = (
        cfg.dataset == FINAL_DATASET
        and i_am_sure_final
        and _parse_bool_env("ALLOW_MAIN_CASE_PBC", default=False)
    )
    return CorteaClient(
        dataset=cfg.dataset,
        base_url=cfg.base_url,
        cache_root=cache_root,
        demo_mode=False,
        allow_main_case_pbc=allow_final_live if cfg.dataset == FINAL_DATASET else False,
        max_requests_per_minute=cfg.cortea_max_rpm,
        max_concurrent=cfg.cortea_max_concurrent,
        default_chunk_size=1,
        timeout=cfg.cortea_timeout_seconds,
    )


def _fetch_ledger_rows(dataset_key: str, entry_numbers: Sequence[str]) -> list[dict[str, Any]]:
    """Fetch full ledger rows for `entry_numbers` using `get_ledger_connection(dataset_key)`."""
    clean_ids = [str(e).strip() for e in entry_numbers if str(e).strip()]
    if not clean_ids:
        return []
    con = get_ledger_connection(dataset_key)
    placeholders = ", ".join(["?"] * len(clean_ids))
    cur = con.cursor()
    try:
        cur.execute(
            f'SELECT "Entry number", "Line", "Posting date", "Source", "Document number", '
            f'"Memo", "Account", "Debit", "Credit", "Preparer", "Approver", "Status", '
            f'"Company", "Preparer ID", "Approver ID" '
            f'FROM ledger WHERE "Entry number" IN ({placeholders}) '
            f'ORDER BY "Entry number", "Line"',
            clean_ids,
        )
        cols = [d[0] for d in (cur.description or [])]
        return [{col: val for col, val in zip(cols, row)} for row in cur.fetchall()]
    except Exception:
        return []
    finally:
        cur.close()


def _detect_company_name(dataset_key: str, records: dict[str, Any]) -> str:
    """Resolve the active dataset's company name dynamically from ledger or corporate records."""
    try:
        con = get_ledger_connection(dataset_key)
        row = con.execute('SELECT "Company" FROM ledger WHERE "Company" IS NOT NULL LIMIT 1').fetchone()
        if row and row[0] and str(row[0]).strip():
            return str(row[0]).strip()
    except Exception:
        pass
    for rel_path, doc in (records.get("documents") or {}).items():
        if "organisation-manual" in rel_path.lower():
            m = re.search(r"Legal name\s*\|?\s*([^\n|]+)", str(doc.get("text") or ""), re.IGNORECASE)
            if m:
                return m.group(1).strip()
    return "the audited company"


def _extract_signed_for_claims(prepared_docs: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Extract company-neutral `Signed for <Company>: <Person>` lines for `evaluate_accusation_gate`."""
    claims: dict[str, dict[str, Any]] = {}
    for doc in prepared_docs:
        doc_id = str(doc.get("document_id") or "")
        text = str(doc.get("text") or "")
        if not doc_id or not text:
            continue
        m = _SIGNED_FOR_RE.search(text)
        if m:
            claims[doc_id] = {"approver": m.group(1).strip()}
    return claims


def _extract_verbatim_quotes(
    candidate_name: str | None,
    candidate_person_id: str | None,
    candidate_employee_id: str | None,
    prepared_docs: Sequence[dict[str, Any]],
) -> list[dict[str, str]]:
    """Extract verified verbatim lines from held PBC documents showing the candidate acting."""
    if not candidate_name:
        return []
    clean_name = re.sub(r"\s*\([^)]*\)\s*", " ", candidate_name).strip().lower()
    tokens = [t for t in clean_name.split() if len(t) >= 2]
    pid_low = (candidate_person_id or "").strip().lower()
    emp_low = (candidate_employee_id or "").strip().lower()

    action_Cue_words = (
        "changed by",
        "requested by",
        "approved by",
        "accepted by",
        "received by",
        "onboarded by",
        "overridden by",
        "keyed",
        "claimant",
        "account holder",
        "beneficiary",
        "from:",
        "signed",
        "hr action",
    )

    prioritized: list[dict[str, str]] = []
    secondary: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for doc in prepared_docs:
        doc_id = str(doc.get("document_id") or "")
        fname = str(doc.get("filename") or doc_id)
        text = str(doc.get("text") or "")
        if not text:
            continue
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for idx, line in enumerate(lines):
            low = line.lower()
            matched_person = False
            if len(tokens) >= 2 and all(tok in low for tok in tokens):
                matched_person = True
            elif pid_low and pid_low in low:
                matched_person = True
            elif emp_low and len(emp_low) >= 4 and re.search(rf"\b{re.escape(emp_low)}\b", low):
                matched_person = True
            if not matched_person:
                continue

            snippet = line
            # If this is an email sender header in correspondence, include the next body line for context.
            if "correspondence" in fname.lower() and idx + 1 < len(lines):
                nxt = lines[idx + 1]
                combined = f"{line} — {nxt}"
                if len(combined) <= 280:
                    snippet = combined

            snippet = snippet[:280]
            key = (doc_id, snippet)
            if key in seen:
                continue
            seen.add(key)
            record = {"document_id": doc_id, "filename": fname, "quote": snippet}
            if any(cue in low for cue in action_Cue_words) or "correspondence" in fname.lower():
                prioritized.append(record)
            else:
                secondary.append(record)

    return (prioritized + secondary)[:6]


def _two_sentence_scheme(summary: str, reasoning: str, role_in_scheme: str) -> str:
    """Condense model/deterministic explanation into a crisp two-sentence scheme summary."""
    source = (summary or "").strip()
    if len(source) < 40:
        source = f"{role_in_scheme.strip()}. {reasoning.strip()}".strip(". ")
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", source) if s.strip()]
    if not sentences:
        return "Held PBC documents link the named employee to active irregular transactions on the cited entries."
    chosen = " ".join(sentences[:2])
    if not chosen.endswith((".", "!", "?")):
        chosen += "."
    return chosen


def _build_skeptic_counterargument(
    *,
    lead: dict[str, Any],
    candidate_row: dict[str, Any] | None,
    staff_index: StaffAndPolicyIndex,
    gate_result: AccusationGateResult | None,
    defense_benign_score: float,
    prepared_docs: Sequence[dict[str, Any]],
) -> str:
    """Construct the strongest skeptic objection for human review before approving an accusation."""
    notes: list[str] = []
    if candidate_row is not None:
        title = str(candidate_row.get("Title") or "")
        pid = _norm(candidate_row.get("Person ID"))
        if staff_index.is_routine_clerk_title(title):
            notes.append(
                f"Candidate holds routine clerk title '{title}'; verify they initiated the fraud rather than keying instructions."
            )
        delegs = [
            d
            for d in staff_index.delegations
            if _norm(d.get("to_id")) == pid or _norm(d.get("from_id")) == pid
        ]
        if delegs:
            first_d = delegs[0]
            notes.append(
                f"Delegation on file ({first_d.get('Valid from')} to {first_d.get('Valid to')}, scope: {first_d.get('Scope')}); "
                "confirm cited entry falls outside scope or involves falsified records."
            )
        discs = [d for d in staff_index.disclosures if _norm(d.get("person_id")) == pid]
        if discs:
            first_disc = discs[0]
            notes.append(
                f"Disclosure on file ({first_disc.get('Filed on')}: {first_disc.get('Supplier')} - {first_disc.get('Nature')}); "
                "verify whether it post-dates the transaction or covers a different entity."
            )

    doc_blob = "\n".join(str(d.get("text") or "") for d in prepared_docs).lower()
    if "credit note" in doc_blob or "reversal" in doc_blob or "void" in doc_blob:
        notes.append("Documents mention a credit note, void, or reversal; verify it was not an honest error corrected in period.")
    if "allowance per travel policy" in doc_blob or "daily travel allowance" in doc_blob:
        notes.append("Claim references daily travel allowance policy; confirm receipt tampering or bank diversion exists.")
    if gate_result is not None and not gate_result.allowed:
        notes.append("GATE BLOCKED: " + " ".join(gate_result.reasons))

    if not notes:
        notes.append(
            f"Skeptic would ask whether { (candidate_row or {}).get('Name', 'the employee') } acted under valid business authority "
            f"(benign score={defense_benign_score:.2f} on {lead.get('typologies')}); check quotes below confirm covert diversion or fabrication."
        )
    return " ".join(notes)


def evaluate_lead_deterministic(
    *,
    lead: dict[str, Any],
    entries_pulled: Sequence[str],
    prepared_docs: Sequence[dict[str, Any]],
    staff_index: StaffAndPolicyIndex,
    evidence_gaps: Sequence[dict[str, Any]] = (),
) -> PracticeLeadDecision:
    """Zero-LLM deterministic forensic document evaluator used when Gemini is unreachable or disabled."""
    all_texts = [str(d.get("text") or "") for d in prepared_docs]
    combined_low = "\n".join(all_texts).lower()

    seed_names: list[str] = []
    pp = lead.get("primary_person") or {}
    if pp.get("name"):
        seed_names.append(str(pp["name"]))
    for rp in (lead.get("related_people") or []) + (lead.get("candidate_actors") or []):
        if isinstance(rp, dict) and rp.get("name"):
            seed_names.append(str(rp["name"]))

    mentioned = staff_index.find_mentioned_staff(all_texts, seed_names=seed_names)
    claims_by_doc = _extract_signed_for_claims(prepared_docs)

    strong_fraud_cues = (
        "bank_notice",
        "remittance account",
        "duplicate check overridden by",
        "billing release overridden by",
        "beneficiary account keyed manually by",
        "account entered on that payment by",
        "forged",
        "altered",
        "no entry",
        "not retained",
        "hr action",
        "reissued",
    )
    has_fraud_cue = any(cue in combined_low for cue in strong_fraud_cues)

    # Check if vendor_master remittance account differs from payment/account_holder account
    accts_found = sorted({m.upper() for m in _ACCT_TOKEN_RE.findall("\n".join(all_texts))})
    if len(accts_found) >= 2:
        has_fraud_cue = True

    scored_candidates: list[tuple[float, dict[str, Any], ActorEvidence]] = []
    for staff_item in mentioned:
        cand_name = str(staff_item.get("name") or "")
        cand_pid = str(staff_item.get("person_id") or "")
        cand_emp = str(staff_item.get("employee_id") or "")
        ev = extract_actor_evidence(
            cand_name,
            prepared_docs,
            candidate_person_id=cand_pid,
            candidate_employee_id=cand_emp,
            extracted_claims_by_doc=claims_by_doc,
        )
        if not ev.has_active_role:
            continue
        is_clerk = bool(staff_item.get("is_routine_clerk_title"))
        high_signal_roles = {
            "change_history_actor",
            "override_actor",
            "supplier_onboarder",
            "correspondence_author",
            "beneficiary_account_holder",
        }
        high_hits = len(set(ev.roles) & high_signal_roles)
        if is_clerk and high_hits == 0:
            continue
        score = high_hits * 2.0 + len(ev.roles) * 0.6 + (0.0 if is_clerk else 1.0)
        scored_candidates.append((score, staff_item, ev))

    scored_candidates.sort(key=lambda item: (-item[0], str(item[1].get("name") or "")))
    doc_ids = [str(d.get("document_id") or "") for d in prepared_docs if d.get("document_id")]

    if scored_candidates and has_fraud_cue:
        best_score, best_staff, best_ev = scored_candidates[0]
        conf = round(min(0.92, 0.76 + 0.04 * best_score), 2)
        benign = 0.12
        cname = str(best_staff.get("name") or "")
        cemp = str(best_staff.get("employee_id") or "")
        roles_txt = ", ".join(best_ev.roles)
        snip_txt = "; ".join(best_ev.snippets[:3])
        summary = (
            f"Deterministic PBC inspection links {cname} ({cemp}) as active {roles_txt} "
            f"on {', '.join(entries_pulled)}. Evidence snippets: {snip_txt}."
        )
        reasoning = (
            f"Deterministic fallback audit of {lead.get('lead_id')} ({', '.join(lead.get('typologies') or [])}) "
            f"across entries {', '.join(entries_pulled)} and PBC documents {', '.join(doc_ids[:10])} "
            f"identifies {cname} (Employee #{cemp}, company/staff-directory.csv) in active role(s) [{roles_txt}]: "
            f"{snip_txt}."
        )
        return PracticeLeadDecision(
            decision="accuse",
            culprit_name=cname,
            culprit_employee_id=cemp,
            culprit_role_in_scheme=roles_txt,
            is_only_routine_clerk=False,
            is_disclosed_interest=False,
            prosecutor_confidence=conf,
            defense_benign_score=benign,
            proving_or_clearing_document_ids=doc_ids[:8],
            proving_or_clearing_summary=summary[:500],
            evidence_reasoning=reasoning[:3800],
        )

    return PracticeLeadDecision(
        decision="need_more" if evidence_gaps else "clear",
        culprit_name=None,
        culprit_employee_id=None,
        culprit_role_in_scheme="",
        is_only_routine_clerk=False,
        is_disclosed_interest=False,
        prosecutor_confidence=0.20,
        defense_benign_score=0.65,
        proving_or_clearing_document_ids=doc_ids[:5],
        proving_or_clearing_summary=(
            "Unresolved: unavailable records leave a gap in actor or scheme evidence."
            if evidence_gaps
            else "Deterministic check found no active non-clerk culprit with fraud indicators in pulled documents."
        ),
        evidence_reasoning="Deterministic fallback found no conclusive non-clerk active fraud actor in the pulled PBC bundle.",
    )


def _relevant_delegations(
    staff_index: StaffAndPolicyIndex,
    ledger_rows: Sequence[dict[str, Any]],
    prepared_docs: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Select date- and scope-valid delegations for actors tied to each pulled entry."""
    actors_by_entry: dict[str, set[str]] = {}
    for doc in prepared_docs:
        actors = staff_index.find_mentioned_staff([doc["text"]])
        identities = {
            _norm(actor.get(key)) for actor in actors for key in ("person_id", "name") if actor.get(key)
        }
        for entry in doc["transaction_ids"] or [doc["transaction_id"]]:
            if entry:
                actors_by_entry.setdefault(entry, set()).update(identities)

    fields = ("From", "To", "Valid from", "Valid to", "Scope")
    matches: dict[tuple[Any, ...], dict[str, Any]] = {}
    counted: dict[tuple[str, str], set[tuple[Any, ...]]] = {}
    for row in ledger_rows:
        entry = str(row.get("Entry number") or "")
        posted = _to_date(row.get("Posting date"))
        if not entry or posted is None:
            continue
        actors = actors_by_entry.get(entry, set()).copy()
        for role in ("Preparer", "Approver"):
            name, pid = split_person_reference(str(row.get(role) or ""))
            actors.update(_norm(value) for value in (name, pid, row.get(f"{role} ID")) if value)
        for delegation in staff_index.delegations:
            name = _norm(delegation.get("to_name"))
            pid = _norm(delegation.get("to_id"))
            if not (pid in actors or name in actors):
                continue
            start = _to_date(delegation.get("Valid from"))
            end = _to_date(delegation.get("Valid to"))
            if (start is not None and posted < start) or (end is not None and posted > end):
                continue
            covered, _ = _delegation_scope_covers_entry(
                str(delegation.get("Scope") or ""),
                source=str(row.get("Source") or ""),
                memo=str(row.get("Memo") or ""),
            )
            if not covered:
                continue
            signature = tuple(delegation.get(field) for field in fields)
            seen = counted.setdefault((entry, pid or name), set())
            if signature not in seen and len(seen) >= FINAL_DELEGATIONS_PER_ENTRY_PERSON:
                continue
            seen.add(signature)
            match = matches.setdefault(signature, {
                **dict(zip(fields, signature)),
                "matching_entry_numbers": [],
            })
            if entry not in match["matching_entry_numbers"]:
                match["matching_entry_numbers"].append(entry)
    return list(matches.values())


class FinalLeadInvestigator:
    """Dataset-agnostic investigator reusing `PracticeLeadDecision`, disk caches, and deterministic fallback."""

    def __init__(
        self,
        cfg: FinalRunConfig,
        *,
        company_name: str,
        deterministic_only: bool = False,
        fallback_deterministic_on_error: bool = True,
        genai_client: Any | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        """Initialize Gemini client/caches and Practice verdict cross-lookup."""
        _maybe_load_dotenv()
        self.cfg = cfg
        self.company_name = company_name
        self.deterministic_only = deterministic_only
        self._primary_ready = False
        self.fallback_deterministic_on_error = fallback_deterministic_on_error
        self._api_key = "" if deterministic_only else configured_gemini_key()
        self._injected_client = genai_client
        self._client: Any | None = None
        self._sleep = sleep_fn or time.sleep

        self.verdicts_dir = cfg.state_dir / "verdicts"
        self.verdicts_dir.mkdir(parents=True, exist_ok=True)
        self._practice_shared_verdicts_dir = cfg.raw_data_dir / "pbc_cache" / PRACTICE_DATASET / "verdicts"
        self._counter = _PersistentCallCounter(cfg.state_dir / "gemini_call_counter.json")
        self._genai_log_path = cfg.state_dir / "genai_audit.jsonl"
        self.model_chain: list[str] = list(
            dict.fromkeys(
                [
                    cfg.gemini_primary_model,
                    cfg.gemini_fallback_model,
                    *cfg.gemini_fallback_chain,
                ]
            )
        )
        self._demoted_models: set[str] = set()
        # Keep a PracticeGeminiInvestigator reference for direct compatibility when injected in tests
        self._compat_practice_cfg = PracticeLoopConfig(
            max_gemini_calls=max(1, cfg.max_gemini_calls or 300),
            gemini_primary_model=cfg.gemini_primary_model,
            gemini_fallback_model=cfg.gemini_fallback_model,
            verdicts_cache_dir=self.verdicts_dir,
            gemini_counter_path=cfg.state_dir / "gemini_call_counter.json",
            genai_log_path=self._genai_log_path,
        )
        self._delegate = PracticeGeminiInvestigator(
            self._compat_practice_cfg,
            api_key=self._api_key,
            genai_client=genai_client,
            sleep_fn=sleep_fn,
        )

    def get_call_count(self) -> int:
        """Return persistent Gemini calls consumed in this state directory."""
        return self._counter.get_count()

    def preflight(self) -> None:
        """Check the configured model before the driver makes metered document requests."""
        if self._primary_ready:
            return
        if self.deterministic_only:
            print("[model] Deterministic reader explicitly selected.", file=sys.stderr)
        else:
            if not self._api_key and self._injected_client is None:
                raise ModelPreflightError(f"Primary Gemini model {self.cfg.gemini_primary_model} requires a configured API key.")
            preflight_primary_model(self._get_client(), self.cfg.gemini_primary_model)
        self._primary_ready = True

    def _get_client(self) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        if not self._api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        if self._client is None:
            self._client = genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(timeout=self.cfg.gemini_http_timeout_ms),
            )
        return self._client

    def _find_cached_decision(
        self,
        *,
        lead_id: str,
        entries_pulled: Sequence[str],
        doc_shas: Sequence[str],
        evidence_gaps: Sequence[dict[str, Any]],
        can_pull_more: bool,
    ) -> tuple[PracticeLeadDecision, str] | None:
        """Check run-local verdict cache and (for Practice) shared `entries_pulled` cache."""
        canonical = {
            "v": 3,
            "company": self.company_name,
            "entries_pulled": sorted(entries_pulled),
            "doc_shas": sorted(doc_shas),
        }
        if evidence_gaps:
            canonical.update(evidence_gaps=list(evidence_gaps), can_pull_more=can_pull_more)
        digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:20]
        exact_path = self.verdicts_dir / f"{lead_id}_{digest}.json"
        cached = _read_json_if_exists(exact_path)
        if isinstance(cached, dict) and "decision" in cached:
            try:
                return PracticeLeadDecision.model_validate(cached["decision"]), str(cached.get("model") or "cache")
            except Exception:
                pass

        if (
            not evidence_gaps
            and self.cfg.dataset == PRACTICE_DATASET
            and self.cfg.local_case_dir is None
            and self._practice_shared_verdicts_dir.is_dir()
        ):
            target_entries = sorted(entries_pulled)
            matches: list[tuple[str, PracticeLeadDecision, str]] = []
            for vpath in sorted(self._practice_shared_verdicts_dir.glob("*.json")):
                payload = _read_json_if_exists(vpath)
                if not isinstance(payload, dict):
                    continue
                if sorted(payload.get("entries_pulled") or []) == target_entries and "decision" in payload:
                    try:
                        dec = PracticeLeadDecision.model_validate(payload["decision"])
                        matches.append((str(payload.get("cached_at") or ""), dec, str(payload.get("model") or "practice-cache")))
                    except Exception:
                        continue
            if matches:
                # Prefer pre-conviction `accuse` evaluations over post-conviction `already_found_culprits` re-runs.
                matches.sort(key=lambda item: (1 if item[1].decision == "accuse" else 0, item[0]), reverse=True)
                return matches[0][1], matches[0][2]

        return None

    def evaluate(
        self,
        *,
        lead: dict[str, Any],
        entries_pulled: Sequence[str],
        ledger_rows: Sequence[dict[str, Any]],
        documents: Sequence[dict[str, Any]],
        staff_index: StaffAndPolicyIndex,
        already_accused_names: Sequence[str],
        can_pull_more: bool,
        evidence_gaps: Sequence[dict[str, Any]] = (),
    ) -> tuple[PracticeLeadDecision, list[dict[str, Any]], str, bool]:
        """Evaluate pulled PBC documents and return `(decision, prepared_docs, model_used, from_cache)`."""
        self.preflight()
        prepared_docs: list[dict[str, Any]] = []
        all_texts: list[str] = []
        for doc in documents:
            text, mime_type, sha256, raw_bytes = extract_document_text(doc)
            prepared_docs.append(
                {
                    "document_id": str(doc.get("document_id") or ""),
                    "transaction_id": doc.get("transaction_id"),
                    "transaction_ids": doc.get("transaction_ids") or [],
                    "filename": str(doc.get("filename") or ""),
                    "mime_type": mime_type,
                    "sha256": sha256,
                    "text": text,
                    "raw_bytes": raw_bytes,
                }
            )
            all_texts.append(text)

        lead_id = str(lead.get("lead_id") or "lead")
        doc_shas = [d["sha256"] for d in prepared_docs]
        cached_hit = self._find_cached_decision(
            lead_id=lead_id,
            entries_pulled=entries_pulled,
            doc_shas=doc_shas,
            evidence_gaps=evidence_gaps,
            can_pull_more=can_pull_more,
        )
        if cached_hit is not None:
            return cached_hit[0], prepared_docs, cached_hit[1], True

        if self.deterministic_only:
            det_dec = evaluate_lead_deterministic(
                lead=lead,
                entries_pulled=entries_pulled,
                prepared_docs=prepared_docs,
                staff_index=staff_index,
                evidence_gaps=evidence_gaps,
            )
            return det_dec, prepared_docs, "deterministic-fallback", False

        seed_names: list[str] = []
        pp = lead.get("primary_person") or {}
        if pp.get("name"):
            seed_names.append(str(pp["name"]))
        for rp in (lead.get("related_people") or []) + (lead.get("candidate_actors") or []):
            if isinstance(rp, dict) and rp.get("name"):
                seed_names.append(str(rp["name"]))
        for lr in ledger_rows:
            for col in ("Preparer", "Approver"):
                if lr.get(col):
                    seed_names.append(str(lr[col]))

        mentioned_staff = staff_index.find_mentioned_staff(all_texts, seed_names=seed_names)
        mentioned_pids = {_norm(s.get("person_id")) for s in mentioned_staff if s.get("person_id")}
        relevant_disclosures = [
            {
                "Filed on": d.get("Filed on"),
                "Employee": d.get("Employee"),
                "Supplier": d.get("Supplier"),
                "Supplier ID": d.get("Supplier ID"),
                "Nature": d.get("Nature"),
            }
            for d in staff_index.disclosures
            if _norm(d.get("person_id")) in mentioned_pids
        ]
        relevant_delegations = _relevant_delegations(staff_index, ledger_rows, prepared_docs)
        policy_summaries = {
            k: v[:1200] for k, v in (staff_index.records.get("policies", {}).get("policy_texts") or {}).items()
        }

        context_payload = {
            "company": self.company_name,
            "lead": {
                "lead_id": lead.get("lead_id"),
                "title": lead.get("title"),
                "typologies": lead.get("typologies"),
                "exposure_amount": lead.get("exposure_amount"),
                "distinct_entry_count": lead.get("distinct_entry_count"),
                "primary_person": lead.get("primary_person"),
                "candidate_actors": (lead.get("candidate_actors") or [])[:15],
                "related_people": (lead.get("related_people") or [])[:15],
                "entity_name": lead.get("entity_name"),
                "entity_id": lead.get("entity_id"),
                "signals": lead.get("signals"),
                "ap_clerk_trap_warning": lead.get("ap_clerk_trap_warning"),
            },
            "entries_pulled": list(entries_pulled),
            "can_pull_more_entries": can_pull_more,
            "known_evidence_gaps": list(evidence_gaps),
            "ledger_lines_for_pulled_entries": list(ledger_rows)[:40],
            "mentioned_staff_directory_rows": mentioned_staff,
            "relevant_disclosures_all_csv": relevant_disclosures,
            "relevant_delegations_all_csv": relevant_delegations,
            "company_policies": policy_summaries,
            "pbc_documents": [
                {
                    "document_id": d["document_id"],
                    "filename": d["filename"],
                    "mime_type": d["mime_type"],
                    "transaction_ids": d["transaction_ids"],
                    "extracted_text": d["text"][:16000],
                }
                for d in prepared_docs
            ],
        }

        system_instruction = (
            f"You are a senior forensic auditor investigating {self.company_name}.\n"
            "Precision comes first: zero wrong accusations is mandatory. Examine the held PBC documents alongside "
            "the ledger lines, company/staff-directory.csv, policies, delegations/all.csv, and disclosures/all.csv "
            "to decide: `accuse`, `clear`, or `need_more`.\n\n"
            "CRITICAL AUDIT RULES:\n"
            "1. FOLLOW DOCUMENTARY ACTIONS, NEVER LEDGER POSTING ALONE: Routine AP/GL/AR/payroll clerks key entries "
            "as their job. Identify who actually requested the PO, signed false goods receipts, filed bank-detail "
            "changes (`entry_change_history`), sent instructing emails (`entry_correspondence`), owned an undisclosed "
            "counterparty (`registry_extract`) while acting on the transaction, tampered with receipts, or overrode holds.\n"
            "2. NEVER ACCUSE PASSIVE SHAREHOLDERS OR ROUTINE CLERKS: Passive ownership in `registry_extract` without "
            "an active role on the transaction is innocent (`clear`). Routine clerks without direct override/diversion "
            "evidence must have `is_only_routine_clerk=true`.\n"
            "3. CHECK DISCLOSURES, DELEGATIONS & TRAVEL POLICY: Prior disclosures in `disclosures/all.csv` (filed on "
            "or before the posting date), valid delegations in `delegations/all.csv`, and compliant receipt-free "
            "daily travel allowances paid to the employee's registered account must be marked `clear`.\n"
            "4. STRICT CITATIONS: Put exact PBC `document_id`s in `proving_or_clearing_document_ids`, and write "
            "`evidence_reasoning` (120-2000 chars) citing exact filenames, document IDs, and `records/` paths.\n"
            "For every material nearby person, explain the documented action, quote the cited record, "
            "and explain why that action does or does not identify the originator. Mark uncertainty explicitly.\n"
            "5. EVIDENCE GAPS: Treat unavailable notices as missing evidence. If a gap leaves the claim "
            "unresolved, return `need_more`. When can_pull_more_entries is true, this requests the next "
            "planned related entry. Otherwise leave the lead unresolved."
        )

        prompt_text = (
            "Evaluate this audit lead and its held PBC documents. Return strict JSON matching the schema.\n\n"
            + json.dumps(context_payload, indent=2, ensure_ascii=False, default=str)
        )
        contents: list[Any] = [prompt_text]
        attached_binary_count = 0
        for doc in prepared_docs:
            raw = doc.get("raw_bytes")
            mime = doc["mime_type"]
            needs_visual = mime.startswith("image/") or (mime == "application/pdf" and len(doc["text"]) < 120)
            if needs_visual and isinstance(raw, bytes) and 0 < len(raw) <= 8 * 1024 * 1024:
                contents.append(f"Visual attachment for {doc['document_id']} ({doc['filename']}):")
                contents.append(types.Part.from_bytes(data=raw, mime_type=mime))
                attached_binary_count += 1

        gen_config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=self.cfg.gemini_temperature,
            response_mime_type="application/json",
            response_schema=PracticeLeadDecision,
            thinking_config=types.ThinkingConfig(thinking_budget=self.cfg.gemini_thinking_budget),
            max_output_tokens=GEMINI_MAX_RESPONSE_TOKENS,
        )

        canonical = {
            "v": 3,
            "company": self.company_name,
            "entries_pulled": sorted(entries_pulled),
            "doc_shas": sorted(doc_shas),
        }
        if evidence_gaps:
            canonical.update(evidence_gaps=list(evidence_gaps), can_pull_more=can_pull_more)
        digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:20]
        cache_path = self.verdicts_dir / f"{lead_id}_{digest}.json"

        active_chain = [m for m in self.model_chain if m not in self._demoted_models] + [
            m for m in self.model_chain if m in self._demoted_models
        ]

        try:
            client = self._get_client()
            last_exc: Exception | None = None
            for model_idx, model_name in enumerate(active_chain):
                for attempt in range(self.cfg.gemini_max_retries + 1):
                    call_num = self._counter.consume(model_name, self.cfg.max_gemini_calls)
                    t0 = time.perf_counter()
                    try:
                        response = client.models.generate_content(
                            model=model_name,
                            contents=contents,
                            config=gen_config,
                        )
                        parsed = getattr(response, "parsed", None)
                        if isinstance(parsed, PracticeLeadDecision):
                            decision = parsed
                        elif isinstance(parsed, dict):
                            decision = PracticeLeadDecision.model_validate(parsed)
                        else:
                            decision = PracticeLeadDecision.model_validate_json(getattr(response, "text", "") or "")

                        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                        _append_genai_log(
                            self._genai_log_path,
                            {
                                "call_number": call_num,
                                "lead_id": lead_id,
                                "model": model_name,
                                "attempt": attempt + 1,
                                "latency_ms": latency_ms,
                                "prompt_chars": len(prompt_text),
                                "doc_count": len(prepared_docs),
                                "binary_attachments": attached_binary_count,
                                "output": decision.model_dump(),
                            },
                        )
                        _atomic_write_json(
                            cache_path,
                            {
                                "lead_id": lead_id,
                                "company": self.company_name,
                                "model": model_name,
                                "entries_pulled": list(entries_pulled),
                                "decision": decision.model_dump(),
                                "cached_at": _utc_now(),
                            },
                        )
                        return decision, prepared_docs, model_name, False
                    except GeminiCallLimitError:
                        raise
                    except Exception as exc:
                        last_exc = exc
                        _append_genai_log(
                            self._genai_log_path,
                            {
                                "call_number": call_num,
                                "lead_id": lead_id,
                                "model": model_name,
                                "attempt": attempt + 1,
                                "error_type": type(exc).__name__,
                                "error": str(exc)[:300],
                            },
                        )
                        if _is_model_unavailable_error(exc) and model_idx + 1 < len(active_chain):
                            self._demoted_models.add(model_name)
                            break
                        if _is_transient_gemini_error(exc):
                            if attempt < self.cfg.gemini_max_retries:
                                delay = min(
                                    self.cfg.gemini_backoff_base_seconds * (2**attempt),
                                    self.cfg.gemini_backoff_max_seconds,
                                )
                                self._sleep(delay)
                                continue
                            self._demoted_models.add(model_name)
                            if model_idx + 1 < len(active_chain):
                                break
                        raise
            if last_exc is not None:
                raise last_exc
        except Exception as exc:
            if self.fallback_deterministic_on_error:
                det_dec = evaluate_lead_deterministic(
                    lead=lead,
                    entries_pulled=entries_pulled,
                    prepared_docs=prepared_docs,
                    staff_index=staff_index,
                    evidence_gaps=evidence_gaps,
                )
                return det_dec, prepared_docs, f"deterministic-fallback({type(exc).__name__})", False
            raise

        raise RuntimeError("Unreachable investigator state.")


# ==============================================================================
# Stage 1: `download`
# ==============================================================================


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> int:
    """Extract `records.zip` into `dest_dir` with strict path-traversal protection."""
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    extracted_files = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            target = (dest_resolved / member.filename).resolve()
            if not str(target).startswith(str(dest_resolved) + os.sep):
                raise FinalSafetyError(f"Unsafe zip member path rejected: {member.filename!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(target, "wb") as dst:
                dst.write(src.read())
            extracted_files += 1
    return extracted_files


def _verify_dataset_files(dataset_dir: Path, *, is_local_case: bool) -> dict[str, Any]:
    """Verify ledger bytes, row count, unique entries, columns, and corporate records."""
    ledger_gz = dataset_dir / "ledger.csv.gz"
    ledger_csv = dataset_dir / "ledger.csv"
    ledger_path = ledger_gz if ledger_gz.is_file() else ledger_csv
    if not ledger_path.is_file():
        raise FileNotFoundError(f"Ledger file missing in {dataset_dir}")

    records_dir = dataset_dir / "records"

    if is_local_case:
        manifest_path = dataset_dir / "documents" / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Local case documents/manifest.json missing in {dataset_dir}")

    open_fn = (
        (lambda p: gzip.open(p, "rt", encoding="utf-8", errors="replace", newline=""))
        if ledger_path.suffix == ".gz"
        else (lambda p: open(p, "r", encoding="utf-8", errors="replace", newline=""))
    )
    row_count = 0
    unique_entries: set[str] = set()
    sample_dates: list[str] = []
    companies: set[str] = set()
    with open_fn(ledger_path) as fh:
        reader = csv.reader(fh)
        for i, header in enumerate(reader):
            cols = [col.strip() for col in header]
            resolved = resolve_headers(cols, LEDGER_FIELDS)
            if REQUIRED_LEDGER_FIELDS <= resolved.keys():
                break
            if i >= 31:
                raise ValueError("Ledger header is missing required fields.")
        else:
            raise ValueError(f"Empty or unrecognized ledger file: {ledger_path}")
        missing_cols = sorted(set(LEDGER_FIELDS) - resolved.keys())
        extra_cols = sorted(set(cols) - set(resolved.values()))
        entry_idx = cols.index(resolved["Entry number"])
        date_idx = cols.index(resolved["Posting date"])
        comp_idx = cols.index(resolved["Company"]) if "Company" in resolved else -1
        for row in reader:
            if not row:
                continue
            row_count += 1
            if entry_idx < len(row) and row[entry_idx]:
                unique_entries.add(row[entry_idx])
            if len(sample_dates) < 5 and 0 <= date_idx < len(row) and row[date_idx]:
                sample_dates.append(row[date_idx])
            if len(companies) < 3 and 0 <= comp_idx < len(row) and row[comp_idx]:
                companies.add(row[comp_idx])

    records = load_records(str(dataset_dir), force_reload=True)
    records_file_count = len(records["record_profile"]["found"])

    return {
        "ledger_path": str(ledger_path),
        "ledger_bytes": ledger_path.stat().st_size,
        "ledger_rows": row_count,
        "unique_entries": len(unique_entries),
        "columns": cols,
        "resolved_columns": resolved,
        "missing_expected_columns": missing_cols,
        "extra_columns": extra_cols,
        "sample_posting_dates": sample_dates,
        "companies": sorted(companies),
        "records_dir": str(records_dir),
        "records_files": records_file_count,
        "index_rows": len(records["index"]),
        "staff_rows": len(records["staff"]),
    }


def run_download_stage(
    cfg: FinalRunConfig,
    *,
    force: bool = False,
    offline: bool = False,
    dry_run: bool = False,
    allow_practice_requests: bool = False,
    injected_client: Any | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """Download (or verify pre-existing/local) ledger and corporate records and persist verification stats."""
    t0 = time.perf_counter()
    dataset_dir = _resolve_dataset_dir(cfg)
    ledger_dest = dataset_dir / "ledger.csv.gz"
    records_zip_dest = dataset_dir / "records.zip"
    records_dir = dataset_dir / "records"
    state_path = cfg.state_dir / "download_state.json"

    if offline and force:
        raise FinalSafetyError("--offline and --force cannot be combined.")

    ledger_present = ledger_dest.is_file() or (dataset_dir / "ledger.csv").is_file()
    records_present = (records_dir / "company" / "staff-directory.csv").is_file()
    already_present = ledger_present and records_present

    if dry_run:
        summary = {
            "stage": "download",
            "dry_run": True,
            "dataset": "local" if cfg.local_case_dir else cfg.dataset,
            "target_dir": str(dataset_dir),
            "already_present": already_present,
            "would_download": not offline and cfg.local_case_dir is None and (
                force or not ledger_present or (not records_present and not records_zip_dest.is_file())
            ),
            "would_extract_local_records": not force and not records_present and records_zip_dest.is_file(),
        }
        if already_present:
            summary["verification"] = _verify_dataset_files(
                dataset_dir, is_local_case=cfg.local_case_dir is not None
            )
        summary["elapsed_seconds"] = round(time.perf_counter() - t0, 3)
        if verbose:
            print(f"[DRY-RUN download] {json.dumps(summary, indent=2)}")
        return summary

    need_ledger = force or not ledger_present
    need_archive = force or (not records_present and not records_zip_dest.is_file())
    downloaded_network = cfg.local_case_dir is None and (need_ledger or need_archive)
    if downloaded_network:
        if offline:
            raise FinalSafetyError(f"Local ledger or records missing at {dataset_dir} (--offline).")
        if cfg.dataset == PRACTICE_DATASET and not allow_practice_requests:
            raise FinalSafetyError(
                f"Practice files missing at {dataset_dir} and --allow-practice-requests not set."
            )
        dataset_dir.mkdir(parents=True, exist_ok=True)
        client = _build_client(
            cfg,
            allow_practice_requests=allow_practice_requests,
            i_am_sure_final=True,
            injected_client=injected_client,
        )
        try:
            if need_ledger:
                client.download_file("ledger", dest_path=ledger_dest)
            if need_archive:
                client.download_file("records", dest_path=records_zip_dest)
        finally:
            client.close()
    if (force or not records_present) and records_zip_dest.is_file():
        _safe_extract_zip(records_zip_dest, records_dir)

    verification = _verify_dataset_files(dataset_dir, is_local_case=cfg.local_case_dir is not None)
    elapsed = round(time.perf_counter() - t0, 3)
    result = {
        "stage": "download",
        "dataset": "local" if cfg.local_case_dir else cfg.dataset,
        "downloaded_from_network": downloaded_network,
        "skipped_existing": not downloaded_network,
        "elapsed_seconds": elapsed,
        "verified_at": _utc_now(),
        **verification,
    }
    _atomic_write_json(state_path, result)
    if verbose:
        mode_tag = "DOWNLOADED" if downloaded_network else "VERIFIED-EXISTING"
        print(
            f"[{mode_tag}] {result['ledger_rows']:,} ledger rows | {result['unique_entries']:,} entries | "
            f"{result['ledger_bytes']:,} bytes | staff={result['staff_rows']} | "
            f"missing_cols={result['missing_expected_columns']} | {elapsed:.3f}s"
        )
    return result


# ==============================================================================
# Stage 2: `scan`
# ==============================================================================


def _merge_detector_and_reconciler_leads(
    detector_leads: list[dict[str, Any]],
    reconciler_leads: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Combine detector leads with non-duplicate corporate-records reconciler leads."""
    covered_diag: set[str] = set()
    for lead in detector_leads:
        covered_diag.update(str(tx) for tx in (lead.get("diagnostic_transaction_ids") or []))

    merged = [dict(item) for item in detector_leads]
    for rec in reconciler_leads:
        rec_diag = [str(tx) for tx in (rec.get("diagnostic_transaction_ids") or []) if str(tx)]
        if not rec_diag:
            continue
        if all(tx in covered_diag for tx in rec_diag):
            continue
        covered_diag.update(rec_diag)
        merged.append(dict(rec))

    merged.sort(
        key=lambda x: (
            -float(x.get("evoi_score") or 0.0),
            -float(x.get("risk_score") or 0.0),
            -float(x.get("exposure_amount") or 0.0),
            str(x.get("entity_id") or ""),
            str(x.get("title") or ""),
        )
    )
    for idx, item in enumerate(merged, start=1):
        item["rank"] = idx
        if not item.get("lead_id"):
            item["lead_id"] = f"lead-{idx:03d}"
    return merged


def run_scan_stage(
    cfg: FinalRunConfig,
    *,
    include_reconcilers: bool = True,
    dry_run: bool = False,
    verbose: bool = True,
    stage_a: bool = False,
) -> dict[str, Any]:
    """Run the zero-PBC forensic scan + records reconcilers, write ranked leads, and report timings."""
    t0 = time.perf_counter()
    dataset_dir = _resolve_dataset_dir(cfg)
    scanner_key = _resolve_scanner_dataset_key(cfg)
    scan_out_path = cfg.state_dir / "scan_leads.json"

    if dry_run:
        res = {
            "stage": "scan",
            "dry_run": True,
            "dataset_dir": str(dataset_dir),
            "would_write": str(scan_out_path),
            "include_reconcilers": include_reconcilers,
            "elapsed_seconds": round(time.perf_counter() - t0, 3),
        }
        if verbose:
            print(f"[DRY-RUN scan] Would scan {dataset_dir} -> {scan_out_path}")
        return res

    t_det = time.perf_counter()
    default_raw = (Path(__file__).resolve().parent.parent / "raw_data").resolve()
    if cfg.local_case_dir is None and cfg.raw_data_dir.resolve() == default_raw:
        det_bundle = run_zero_pbc_scan(cfg.dataset)
    else:
        det_bundle = run_all_detectors(scanner_key)
    det_seconds = round(time.perf_counter() - t_det, 3)

    rec_leads: list[dict[str, Any]] = []
    rec_clears: list[dict[str, Any]] = []
    rec_seconds = 0.0
    if include_reconcilers:
        t_rec = time.perf_counter()
        rec_leads, rec_clears = run_reconcilers_with_clears(dataset_dir)
        rec_seconds = round(time.perf_counter() - t_rec, 3)

    merged_leads = _merge_detector_and_reconciler_leads(
        list(det_bundle.get("leads") or []),
        rec_leads,
    )
    from pbc_ai.stage_a_leads import apply_stage_a_leads, local_entry_numbers, stage_a_enabled  # opt-in; falls back on any error

    stage_a_info = None
    if stage_a_enabled(stage_a):
        merged_leads, stage_a_info = apply_stage_a_leads(
            cfg, merged_leads, ledger_rows=int(det_bundle.get("ledger_rows") or 0), verbose=verbose,
            known_entries=lambda ids: local_entry_numbers(scanner_key, ids),
        )
    merged_clears = list(det_bundle.get("cleared") or []) + rec_clears
    total_seconds = round(time.perf_counter() - t0, 3)

    payload = {
        "stage": "scan",
        "dataset": "local" if cfg.local_case_dir else cfg.dataset,
        "dataset_dir": str(dataset_dir),
        "generated_at": _utc_now(),
        "ledger_rows": det_bundle.get("ledger_rows", 0),
        "unique_entries": det_bundle.get("unique_entries", 0),
        "detector_leads_count": len(det_bundle.get("leads") or []),
        "reconciler_leads_count": len(rec_leads),
        "suspects_count": len(merged_leads),
        "cleared_count": len(merged_clears),
        "total_exposure": det_bundle.get("total_exposure", 0.0),
        "detector_seconds": det_seconds,
        "reconciler_seconds": rec_seconds,
        "runtime_seconds": total_seconds,
        "leads": merged_leads,
        "cleared": merged_clears,
    }
    if stage_a_info is not None:
        payload["stage_a"] = stage_a_info
    data_profile_path = cfg.state_dir / "data_profile.json"
    _atomic_write_json(data_profile_path, det_bundle["data_profile"])
    payload["data_profile_path"] = str(data_profile_path)
    _atomic_write_json(scan_out_path, payload)

    if verbose:
        print(
            f"[SCAN] {payload['ledger_rows']:,} rows ({payload['unique_entries']:,} entries) | "
            f"suspects={payload['suspects_count']} (detectors={payload['detector_leads_count']}, "
            f"reconcilers={payload['reconciler_leads_count']}) | auto_cleared={payload['cleared_count']} | "
            f"detectors={det_seconds:.3f}s reconcilers={rec_seconds:.3f}s total={total_seconds:.3f}s"
        )
        print(format_detector_metrics(det_bundle["data_profile"]["detectors"]))
        for item in merged_leads[:8]:
            typos = ",".join((item.get("typologies") or [])[:2])
            diags = (item.get("diagnostic_transaction_ids") or [])[:2]
            print(
                f"  #{item['rank']:02d} [{item['lead_id']}] EVOI={item.get('evoi_score')} "
                f"| {typos} | {item.get('entity_name') or 'N/A'} | diag={diags}"
            )
    return payload


# ==============================================================================
# Stage 3: `plan`
# ==============================================================================


def _existing_cached_entries(cfg: FinalRunConfig) -> set[str]:
    """Collect Entry numbers already cached on disk so `plan` prefers zero-cost held entries."""
    cache_root = cfg.raw_data_dir / "pbc_cache"
    if cfg.local_case_dir is not None:
        entries_dir = cache_root / f"local_{cfg.local_case_dir.name}" / "entries"
    else:
        entries_dir = cache_root / cfg.dataset / "entries"
    if not entries_dir.is_dir():
        return set()
    held: set[str] = set()
    for p in entries_dir.glob("*.json"):
        data = _read_json_if_exists(p)
        if isinstance(data, dict) and data.get("transaction_id"):
            held.add(str(data["transaction_id"]))
        else:
            held.add(p.stem)
    return held


def run_plan_stage(
    cfg: FinalRunConfig,
    *,
    max_entries_per_lead: int | None = None,
    allow_above_ceiling: bool = False,
    dry_run: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    """Select the single best initial Entry number and unit budget per lead at zero API cost."""
    t0 = time.perf_counter()
    ceiling = enforce_ceiling_configuration(cfg, allow_above_ceiling=allow_above_ceiling)
    scan_path = cfg.state_dir / "scan_leads.json"
    scan_data = _read_json_if_exists(scan_path)
    if not isinstance(scan_data, dict) or "leads" not in scan_data:
        raise FileNotFoundError(f"Scan output not found at {scan_path}; run 'scan' stage first.")

    leads: list[dict[str, Any]] = list(scan_data.get("leads") or [])
    held_entries = _existing_cached_entries(cfg)
    max_per_lead = max(1, max_entries_per_lead if max_entries_per_lead is not None else cfg.max_entries_per_lead)

    planned_first_entries: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    cumulative_new_units = 0

    profile = _read_json_if_exists(cfg.state_dir / "data_profile.json") or {}
    policies = profile.get("policies", {})
    for idx, lead in enumerate(leads, start=1):
        lead_id = str(lead.get("lead_id") or f"lead-{idx:03d}")
        rec_pbc = lead.get("recommended_pbc") or {}
        rec_entry = [str(rec_pbc["entry_number"]).strip()] if rec_pbc.get("entry_number") else []
        diag = [str(x).strip() for x in (lead.get("diagnostic_transaction_ids") or []) if str(x).strip()]
        all_tx = [str(x).strip() for x in (lead.get("all_transaction_ids") or []) if str(x).strip()]
        evidence = lead.get("evidence_by_entry") or {}
        policy_entries = [e for e in diag if evidence.get(e, {}).get("policy")]
        ordered_candidates = list(dict.fromkeys(rec_entry + policy_entries + diag + all_tx))
        if not ordered_candidates:
            continue

        # Prefer an entry already held in cache (0 new live units), else first unseen across earlier leads.
        cached_candidates = [tx for tx in ordered_candidates if tx in held_entries]
        unplanned_candidates = [tx for tx in ordered_candidates if tx not in planned_first_entries]

        shared_with: str | None = None
        if cached_candidates:
            first_entry = cached_candidates[0]
            already_cached = True
            est_cost = 0
        elif unplanned_candidates:
            first_entry = unplanned_candidates[0]
            already_cached = False
            est_cost = 1
            planned_first_entries[first_entry] = lead_id
        else:
            first_entry = ordered_candidates[0]
            already_cached = False
            shared_with = planned_first_entries.get(first_entry)
            est_cost = 0

        backups = [
            tx
            for tx in ordered_candidates
            if tx != first_entry and tx not in planned_first_entries
        ][: max(0, max_per_lead - 1)]

        typologies = list(lead.get("typologies") or [])
        target = evidence.get(first_entry)
        if not target:
            # A merged lead can contain unrelated purchases from the same vendor.
            target = evidence_target(typologies if not evidence else [], policies)
        if rec_pbc.get("entry_number") == first_entry and not target.get("policy"):
            target = rec_pbc
        is_noisy = bool(typologies) and all(t in NOISY_SINGLE_UNIT_TYPOLOGIES for t in typologies)
        lead_budget = 1 if is_noisy else min(max_per_lead, max(1, cfg.default_lead_unit_budget))

        cumulative_new_units += est_cost
        items.append(
            {
                "rank": idx,
                "lead_id": lead_id,
                "title": lead.get("title"),
                "typologies": typologies,
                "entity_name": lead.get("entity_name"),
                "evoi_score": lead.get("evoi_score"),
                "exposure_amount": lead.get("exposure_amount"),
                "first_entry": first_entry,
                "first_pull_evidence": {**target, "entry_number": first_entry},
                "backup_entries": backups,
                "lead_unit_budget": lead_budget,
                "already_cached": already_cached,
                "shared_with_lead_id": shared_with,
                "estimated_first_pull_units": est_cost,
                "cumulative_estimated_new_units": cumulative_new_units,
                "within_default_ceiling": cumulative_new_units <= ceiling,
            }
        )

    elapsed = round(time.perf_counter() - t0, 3)
    plan_payload = {
        "stage": "plan",
        "dataset": "local" if cfg.local_case_dir else cfg.dataset,
        "generated_at": _utc_now(),
        "elapsed_seconds": elapsed,
        "unit_ceiling": ceiling,
        "total_leads_planned": len(items),
        "already_cached_leads": sum(1 for x in items if x["already_cached"]),
        "leads_within_ceiling": sum(1 for x in items if x["within_default_ceiling"]),
        "total_estimated_first_pass_units": cumulative_new_units,
        "items": items,
    }

    plan_path = cfg.state_dir / "plan.json"
    if not dry_run:
        _atomic_write_json(plan_path, plan_payload)

    if verbose:
        prefix = "[DRY-RUN plan]" if dry_run else "[PLAN]"
        print(
            f"{prefix} planned={len(items)} leads | cached_hits={plan_payload['already_cached_leads']} | "
            f"est_new_units={cumulative_new_units} | ceiling={ceiling} | {elapsed:.3f}s"
        )
    return plan_payload


# ==============================================================================
# Stage 4: `investigate`
# ==============================================================================


def _nearby_dispositions(lead, staff_index, documents, cited_ids, accused_id):
    """Distinguish documented routine participation from unexplained involvement."""
    people = [lead.get("primary_person") or {}, *(lead.get("related_people") or []),
              *(lead.get("candidate_actors") or [])]
    names = [person["name"] for person in people if person.get("name")]
    staff = staff_index.find_mentioned_staff([doc["text"] for doc in documents], seed_names=names)
    results = []
    for person in staff:
        if person["employee_id"] == accused_id:
            continue
        name = person["name"]
        quotes = _extract_verbatim_quotes(name, person["person_id"], person["employee_id"],
                                          [d for d in documents if d["document_id"] in cited_ids])
        if not quotes:
            results.append({"text": f"{name}: unresolved; no cited record establishes their role."})
            continue
        q = quotes[0]
        # Only describe the specific documented act. Other involvement can remain open.
        routine = re.search(r"\b(prepared by|posted by|entered by|keyed by)\s*[:|,]\s*" + re.escape(name),
                            q["quote"], re.I)
        assessment = ("This records processing the entry; it does not establish originating the instruction."
                      if routine else "Responsibility remains unresolved from this mention.")
        results.append({"document_id": q["document_id"],
                        "text": f'{name}: [{q["document_id"]}] "{q["quote"]}". {assessment}'})
    return results


def _citation_review_reason(
    outcome: dict[str, Any], document_ids: Sequence[str], transaction_ids: Sequence[str]
) -> str | None:
    """Require a verified actor document and its linked entry to survive in the payload."""
    known_ids = {doc["document_id"] for doc in outcome.get("documents") or []}
    cited_ids = set(outcome.get("cited_document_ids") or [])
    retained_ids = cited_ids.intersection(document_ids)
    if cited_ids <= known_ids and any(
        proof["document_id"] in retained_ids and proof["transaction_id"] in transaction_ids
        for proof in outcome.get("actor_proof") or []
    ):
        return None
    return (
        f"Needs review: cite a held record showing what {outcome.get('candidate_name') or 'the candidate'} "
        f"did on an included Entry number for lead {outcome.get('lead_id')}."
    )


def parse_entries_file(entries_file: Path) -> list[tuple[str, str]]:
    """Parse an operator entries file (one Entry number per line, optional `# note`), preserving order."""
    if not entries_file.is_file():
        raise FileNotFoundError(f"Entries file not found: {entries_file}")
    parsed: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_line in entries_file.read_text(encoding="utf-8-sig").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        entry_part, sep, note_part = stripped.partition("#")
        entry_id = entry_part.strip()
        note = note_part.strip() if sep else ""
        if not entry_id or entry_id in seen:
            continue
        seen.add(entry_id)
        parsed.append((entry_id, note))
    if not parsed:
        raise ValueError(f"Entries file contains no Entry numbers: {entries_file}")
    return parsed


def _validate_entries_in_ledger(dataset_key: str, entry_numbers: Sequence[str]) -> list[str]:
    """Return any Entry numbers missing from the downloaded ledger, preserving input order."""
    clean_ids = list(dict.fromkeys(str(e).strip() for e in entry_numbers if str(e).strip()))
    if not clean_ids:
        return []
    con = get_ledger_connection(dataset_key)
    placeholders = ", ".join(["?"] * len(clean_ids))
    cur = con.cursor()
    try:
        cur.execute(
            f'SELECT DISTINCT "Entry number" FROM ledger WHERE "Entry number" IN ({placeholders})',
            clean_ids,
        )
        found = {str(row[0]).strip() for row in cur.fetchall() if row and row[0] is not None}
    finally:
        cur.close()
    return [eid for eid in clean_ids if eid not in found]


def _append_pull_log(path: Path, record: dict[str, Any]) -> None:
    """Append one structured pull event to an append-only JSONL log file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        fh.flush()


def _build_explicit_work_items(
    scanner_key: str,
    parsed_entries: Sequence[tuple[str, str]],
    scan_leads: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Build ordered per-entry plan items and lead contexts for `--entries-file` pulls."""
    entry_ids = [entry_id for entry_id, _ in parsed_entries]
    rows_by_entry: dict[str, list[dict[str, Any]]] = {}
    for row in _fetch_ledger_rows(scanner_key, entry_ids):
        en = str(row.get("Entry number") or "").strip()
        if en:
            rows_by_entry.setdefault(en, []).append(row)

    scan_by_diag: dict[str, dict[str, Any]] = {}
    scan_by_all: dict[str, dict[str, Any]] = {}
    for lead in scan_leads:
        for tx in lead.get("diagnostic_transaction_ids") or []:
            scan_by_diag.setdefault(str(tx).strip(), lead)
        for tx in lead.get("all_transaction_ids") or []:
            scan_by_all.setdefault(str(tx).strip(), lead)

    items: list[dict[str, Any]] = []
    leads_by_id: dict[str, dict[str, Any]] = {}

    for rank, (entry_id, note) in enumerate(parsed_entries, start=1):
        lead_id = f"entry-{_safe_cache_key(entry_id)}"
        matched_scan = scan_by_diag.get(entry_id) or scan_by_all.get(entry_id)
        entry_rows = rows_by_entry.get(entry_id) or []

        candidate_actors: list[dict[str, Any]] = []
        seen_actor_names: set[str] = set()
        if matched_scan:
            for actor in matched_scan.get("candidate_actors") or []:
                if isinstance(actor, dict) and actor.get("name"):
                    seen_actor_names.add(_norm(actor.get("name")))
                    candidate_actors.append(dict(actor))
        for row in entry_rows:
            for name_col, id_col, role_label in (
                ("Preparer", "Preparer ID", "preparer"),
                ("Approver", "Approver ID", "approver"),
            ):
                pname = str(row.get(name_col) or "").strip()
                if pname and _norm(pname) not in seen_actor_names:
                    seen_actor_names.add(_norm(pname))
                    candidate_actors.append(
                        {
                            "name": pname,
                            "person_id": str(row.get(id_col) or "").strip() or None,
                            "role": role_label,
                        }
                    )

        debit_sum = round(sum(float(r.get("Debit") or 0.0) for r in entry_rows), 2)
        credit_sum = round(sum(float(r.get("Credit") or 0.0) for r in entry_rows), 2)
        exposure = float(matched_scan.get("exposure_amount") or 0.0) if matched_scan else max(debit_sum, credit_sum)
        first_memo = next((str(r.get("Memo") or "").strip() for r in entry_rows if str(r.get("Memo") or "").strip()), "")
        first_src = next((str(r.get("Source") or "").strip() for r in entry_rows if str(r.get("Source") or "").strip()), "")
        entity_name = (
            str(matched_scan.get("entity_name") or "").strip()
            if matched_scan
            else (first_memo[:80] or first_src or entry_id)
        )
        typologies = list(matched_scan.get("typologies") or []) if matched_scan else ["explicit_plan_entry"]
        title = f"Explicit entry {entry_id}" + (f" ({note})" if note else "")

        signals = list(matched_scan.get("signals") or []) if matched_scan else []
        signals.append({"code": "EXPLICIT_ENTRY", "summary": note or f"Operator-specified entry {entry_id}"})

        lead_ctx = {
            "rank": rank,
            "lead_id": lead_id,
            "title": title,
            "typologies": typologies,
            "entity_name": entity_name,
            "entity_id": matched_scan.get("entity_id") if matched_scan else None,
            "evoi_score": matched_scan.get("evoi_score") if matched_scan else None,
            "risk_score": matched_scan.get("risk_score") if matched_scan else None,
            "exposure_amount": exposure,
            "distinct_entry_count": 1,
            "diagnostic_transaction_ids": [entry_id],
            "all_transaction_ids": [entry_id],
            "primary_person": dict(matched_scan.get("primary_person") or {}) if matched_scan else {},
            "candidate_actors": candidate_actors,
            "related_people": list(matched_scan.get("related_people") or []) if matched_scan else [],
            "signals": signals,
            "operator_note": note,
        }
        leads_by_id[lead_id] = lead_ctx
        items.append(
            {
                "rank": rank,
                "lead_id": lead_id,
                "title": title,
                "typologies": typologies,
                "entity_name": entity_name,
                "first_entry": entry_id,
                "backup_entries": [],
                "lead_unit_budget": 1,
                "already_cached": False,
                "estimated_first_pull_units": 1,
                "explicit_entry": True,
                "operator_note": note,
            }
        )

    return items, leads_by_id


@serialized_final
def run_investigate_stage(
    cfg: FinalRunConfig,
    *,
    budget: int | None = None,
    top_k: int | None = None,
    entries_file: Path | None = None,
    entries_only: bool = False,
    i_am_sure_final: bool = False,
    allow_practice_requests: bool = False,
    allow_above_ceiling: bool = False,
    deterministic_only: bool = False,
    fallback_deterministic_on_error: bool = True,
    force_reevaluate: bool = False,
    dry_run: bool = False,
    injected_client: Any | None = None,
    genai_client: Any | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """Execute planned or explicit `--entries-file` PBC pulls within budget/ceiling, cache docs, and run gate checks."""
    t0 = time.perf_counter()
    if entries_only and entries_file is None:
        raise ValueError("--entries-only requires --entries-file.")
    if budget is None:
        if entries_only:
            budget = cfg.unit_ceiling
        else:
            raise ValueError("--budget is required.")
    if budget < 0:
        raise ValueError("--budget must be >= 0.")
    if not entries_only:
        if top_k is None:
            raise ValueError("--top is required unless --entries-only is set.")
        if top_k < 1:
            raise ValueError("--top must be >= 1.")
    elif top_k is not None and top_k < 1:
        raise ValueError("--top must be >= 1.")

    enforce_final_live_gate(cfg, stage="investigate", i_am_sure_final=i_am_sure_final, dry_run=dry_run)
    if not dry_run and (ks := check_kill_switch(cfg)) is not None:
        raise FinalSafetyError(f"Kill switch active ({ks}); refusing investigate until cleared.")
    ceiling = enforce_ceiling_configuration(
        cfg,
        requested_budget=budget,
        allow_above_ceiling=allow_above_ceiling,
    )
    effective_cap = budget if allow_above_ceiling else min(budget, ceiling)

    scanner_key = _resolve_scanner_dataset_key(cfg)
    parsed_entries: list[tuple[str, str]] = []
    if entries_file is not None:
        parsed_entries = parse_entries_file(entries_file)
        missing_entries = _validate_entries_in_ledger(
            scanner_key, [entry_id for entry_id, _ in parsed_entries]
        )
        if missing_entries:
            preview = ", ".join(missing_entries[:10])
            suffix = f" (+{len(missing_entries) - 10} more)" if len(missing_entries) > 10 else ""
            raise FinalSafetyError(
                f"Refusing investigate: unknown Entry number(s) not in downloaded ledger: {preview}{suffix}."
            )

    plan_path = cfg.state_dir / "plan.json"
    scan_path = cfg.state_dir / "scan_leads.json"
    plan_data = _read_json_if_exists(plan_path)
    scan_data = _read_json_if_exists(scan_path)
    if not entries_only and (not isinstance(plan_data, dict) or not isinstance(scan_data, dict)):
        raise FileNotFoundError("Missing scan_leads.json or plan.json; run 'scan' and 'plan' first.")

    scan_leads: list[dict[str, Any]] = list((scan_data or {}).get("leads") or []) if isinstance(scan_data, dict) else []
    leads_by_id: dict[str, dict[str, Any]] = {str(l.get("lead_id")): l for l in scan_leads}
    planned_slice: list[dict[str, Any]] = []

    if parsed_entries:
        explicit_items, explicit_leads = _build_explicit_work_items(scanner_key, parsed_entries, scan_leads)
        leads_by_id.update(explicit_leads)
        planned_slice.extend(explicit_items)

    if not entries_only:
        explicit_entry_set = {entry_id for entry_id, _ in parsed_entries}
        assert top_k is not None
        for item in list((plan_data or {}).get("items") or [])[:top_k]:
            if str(item.get("first_entry") or "").strip() in explicit_entry_set:
                continue
            planned_slice.append(item)

    if dry_run:
        summary = {
            "stage": "investigate",
            "dry_run": True,
            "dataset": "local" if cfg.local_case_dir else cfg.dataset,
            "budget": budget,
            "effective_cap": effective_cap,
            "top_k": top_k,
            "entries_file": str(entries_file) if entries_file is not None else None,
            "entries_only": entries_only,
            "leads_selected": len(planned_slice),
            "first_entries_preview": [p["first_entry"] for p in planned_slice[:10]],
            "explicit_entries": [entry_id for entry_id, _ in parsed_entries],
            "elapsed_seconds": round(time.perf_counter() - t0, 3),
        }
        if verbose:
            print(f"[DRY-RUN investigate] {json.dumps(summary, indent=2)}")
        return summary

    state_path = cfg.state_dir / "investigation_state.json"
    pull_log_path = cfg.state_dir / "pull_log.jsonl"
    state = _read_json_if_exists(state_path) or {}
    outcomes_by_lead: dict[str, dict[str, Any]] = dict(state.get("outcomes_by_lead") or {})
    requested_entries_ledger: set[str] = set(state.get("requested_entries") or [])
    paid_entry_to_terminal_lead: dict[str, str] = {}
    for prev_lead_id, prev_out in outcomes_by_lead.items():
        if not isinstance(prev_out, dict):
            continue
        for ep in prev_out.get("entries_pulled") or []:
            ep_clean = str(ep).strip()
            if not ep_clean:
                continue
            requested_entries_ledger.add(ep_clean)
            if prev_out.get("verdict") in {"accuse_candidate", "gate_blocked", "cleared", "no_evidence"}:
                paid_entry_to_terminal_lead.setdefault(ep_clean, str(prev_lead_id))
    pull_log: list[dict[str, Any]] = list(state.get("pull_log") or [])
    units_spent_total = int(state.get("units_spent_total") or 0)
    stop_reason: str | None = None
    request_failure: Exception | None = None

    records = load_records(scanner_key)
    staff_index = StaffAndPolicyIndex(records)
    company_name = _detect_company_name(scanner_key, records)

    investigator = FinalLeadInvestigator(
        cfg,
        company_name=company_name,
        deterministic_only=deterministic_only,
        fallback_deterministic_on_error=fallback_deterministic_on_error,
        genai_client=genai_client,
    )

    investigator.preflight()

    def _checkpoint_state() -> None:
        _atomic_write_json(
            state_path,
            {
                "stage": "investigate",
                "dataset": "local" if cfg.local_case_dir else cfg.dataset,
                "company_name": company_name,
                "budget": budget,
                "unit_ceiling": ceiling,
                "effective_cap": effective_cap,
                "top_k": top_k,
                "entries_file": str(entries_file) if entries_file is not None else None,
                "entries_only": entries_only,
                "units_spent_total": units_spent_total,
                "requested_entries": sorted(requested_entries_ledger),
                "pull_log": pull_log,
                "gemini_calls_used": investigator.get_call_count(),
                "stop_reason": stop_reason,
                "outcomes_by_lead": outcomes_by_lead,
                "updated_at": _utc_now(),
            },
        )

    def _record_pull_event(
        *,
        rank: int,
        entry_number: str,
        lead_id: str,
        explicit_entry: bool,
        note: str,
        status: str,
        step_units: int,
        docs: Sequence[dict[str, Any]] = (),
        detail: str = "",
    ) -> None:
        event = {
            "timestamp": _utc_now(),
            "rank": rank,
            "entry_number": entry_number,
            "lead_id": lead_id,
            "source": "entries_file" if explicit_entry else "plan",
            "note": note,
            "status": status,
            "step_units": step_units,
            "units_spent_total": units_spent_total,
            "effective_cap": effective_cap,
            "documents_count": len(docs),
            "document_ids": [str(d.get("document_id") or "") for d in docs if d.get("document_id")],
        }
        if detail:
            event["detail"] = detail
        pull_log.append(event)
        _append_pull_log(pull_log_path, event)
        if verbose:
            note_tag = f" | note={note}" if note else ""
            detail_tag = f" | {detail}" if detail else ""
            print(
                f"[PULL #{rank:02d}] entry={entry_number} lead={lead_id} | status={status} | "
                f"docs={len(docs)} | step_units={step_units} | total={units_spent_total}/{effective_cap}"
                f"{note_tag}{detail_tag}"
            )

    person_screen_index = (
        build_person_screen_index(Path(records["records_dir"]).parent)
        if cfg.enable_appeal_court and not entries_only and records.get("records_dir")
        else {}
    )
    appeal_model_caller = None
    if cfg.enable_appeal_court and not entries_only and not deterministic_only and hasattr(investigator, "_get_client"):
        try:
            appeal_model_caller = make_gemini_free_text_caller(
                genai_client=investigator._get_client(),
                model_chain=investigator.model_chain,
                counter=getattr(investigator, "_counter", None),
                max_calls=cfg.max_gemini_calls,
                genai_log_path=cfg.state_dir / "genai_audit.jsonl",
                max_retries=cfg.gemini_max_retries,
            )
        except Exception:
            appeal_model_caller = None

    is_cache_only_practice = (
        cfg.local_case_dir is None
        and cfg.dataset == PRACTICE_DATASET
        and not allow_practice_requests
        and injected_client is None
    )

    client = _build_client(
        cfg,
        allow_practice_requests=allow_practice_requests,
        i_am_sure_final=i_am_sure_final,
        injected_client=injected_client,
    )
    try:
        authoritative = cfg.dataset == FINAL_DATASET or cfg.local_case_dir is not None
        if authoritative:
            units_spent_total = team_units(client)

        for plan_item in planned_slice:
            ks = check_kill_switch(cfg)
            if ks is not None:
                stop_reason = f"kill_switch ({ks})"
                if verbose:
                    print(f"[KILL-SWITCH] Stopping before next lead: {ks}")
                break

            lead_id = str(plan_item["lead_id"])
            lead = leads_by_id.get(lead_id)
            if lead is None:
                continue

            is_explicit = bool(plan_item.get("explicit_entry"))
            op_note = str(plan_item.get("operator_note") or "")
            existing = outcomes_by_lead.get(lead_id)
            if existing and not force_reevaluate and existing.get("verdict") in {
                "accuse_candidate",
                "gate_blocked",
                "cleared",
                "no_evidence",
            }:
                if is_explicit:
                    _record_pull_event(
                        rank=int(plan_item["rank"]),
                        entry_number=str(plan_item["first_entry"]),
                        lead_id=lead_id,
                        explicit_entry=True,
                        note=op_note,
                        status="skipped_already_paid",
                        step_units=0,
                        detail=f"already {existing['verdict']}",
                    )
                elif verbose:
                    print(f"[RESUME-SKIP] #{plan_item['rank']:02d} {lead_id}: already {existing['verdict']}")
                continue

            if is_explicit and not force_reevaluate:
                prior_terminal_lead = paid_entry_to_terminal_lead.get(str(plan_item["first_entry"]))
                if prior_terminal_lead is not None:
                    _record_pull_event(
                        rank=int(plan_item["rank"]),
                        entry_number=str(plan_item["first_entry"]),
                        lead_id=lead_id,
                        explicit_entry=True,
                        note=op_note,
                        status="skipped_already_paid",
                        step_units=0,
                        detail=f"already evaluated under {prior_terminal_lead}",
                    )
                    continue

            candidate_entries = (
                [plan_item["first_entry"]]
                if is_explicit
                else [plan_item["first_entry"], *(plan_item.get("backup_entries") or [])]
            )
            lead_budget = 1 if is_explicit else int(plan_item.get("lead_unit_budget") or 1)
            entries_pulled: list[str] = []
            lead_units = 0
            docs_by_id: dict[str, dict[str, Any]] = {}
            evidence_gaps: list[dict[str, Any]] = []
            cache_miss_skipped = False
            already_paid_uncached = False
            decision: PracticeLeadDecision | None = None
            prepared_docs: list[dict[str, Any]] = []
            model_used = "none"

            already_accused_names = [
                str(v.get("candidate_name"))
                for v in outcomes_by_lead.values()
                if v.get("verdict") == "accuse_candidate" and v.get("candidate_name")
            ]

            def _record_rejected_pull(tx_id: str, notices: Sequence[dict[str, Any]], spent: int) -> bool:
                """Checkpoint a scope rejection without recording the entry as pulled."""
                for notice in notices:
                    if notice.get("reference") == tx_id and notice.get("reason") == "too_broad":
                        gap = {"requested_entry": tx_id, "notice": notice}
                        if gap not in evidence_gaps:
                            evidence_gaps.append(gap)
                        _record_pull_event(
                            rank=int(plan_item["rank"]),
                            entry_number=tx_id,
                            lead_id=lead_id,
                            explicit_entry=is_explicit,
                            note=op_note,
                            status="skipped_too_broad",
                            step_units=spent,
                            detail="Cortea rejected this single-entry request with HTTP 422.",
                        )
                        _checkpoint_state()
                        return True
                return False

            rejected_scope = False
            for entry_idx, tx_id in enumerate(candidate_entries):
                ks = check_kill_switch(cfg)
                if ks is not None:
                    stop_reason = f"kill_switch ({ks})"
                    break

                already_in_state = tx_id in requested_entries_ledger
                cached_entry_obj = client.get_cached_entry(tx_id)
                already_requested = already_in_state or (
                    not is_cache_only_practice and cached_entry_obj is not None
                )

                if is_explicit and already_in_state and cached_entry_obj is None:
                    already_paid_uncached = True
                    _record_pull_event(
                        rank=int(plan_item["rank"]),
                        entry_number=tx_id,
                        lead_id=lead_id,
                        explicit_entry=True,
                        note=op_note,
                        status="skipped_already_paid",
                        step_units=0,
                        detail="recorded in requested_entries state; skipping duplicate pull",
                    )
                    break

                if is_cache_only_practice and cached_entry_obj is None:
                    # Try any other entry on this lead that exists in the Practice disk cache before skipping.
                    alt_cached = (
                        []
                        if is_explicit
                        else [
                            alt
                            for alt in (lead.get("all_transaction_ids") or [])
                            if client.get_cached_entry(str(alt)) is not None
                        ]
                    )
                    if alt_cached:
                        tx_id = str(alt_cached[0])
                        cached_entry_obj = client.get_cached_entry(tx_id)
                        already_requested = tx_id in requested_entries_ledger
                    else:
                        cache_miss_skipped = True
                        break

                will_cost_unit = cached_entry_obj is None
                if authoritative and will_cost_unit:
                    units_spent_total = team_units(client)
                if is_cache_only_practice:
                    will_cost_unit = (tx_id not in requested_entries_ledger) and (
                        (cached_entry_obj or {}).get("status") == "ready"
                    )

                if will_cost_unit:
                    if units_spent_total + 1 > effective_cap:
                        stop_reason = (
                            "unit_ceiling_reached"
                            if (not allow_above_ceiling and units_spent_total + 1 > ceiling and budget > ceiling)
                            else "budget_reached"
                        )
                        if not allow_above_ceiling and units_spent_total + 1 > ceiling and effective_cap == ceiling and budget >= ceiling:
                            stop_reason = "unit_ceiling_reached" if budget > ceiling or units_spent_total + 1 > ceiling else "budget_reached"
                        break
                    if lead_units + 1 > lead_budget and docs_by_id:
                        break

                try:
                    if already_requested and cached_entry_obj is not None:
                        # Hard guarantee: never send a second request for an already-requested entry.
                        raw_docs = cached_entry_obj.get("documents") or []
                        fetched_docs: list[dict[str, Any]] = []
                        for rd in raw_docs:
                            did = str(rd.get("document_id") or "")
                            if did:
                                fetched_docs.append({**rd, **client.get_document(did)})
                            else:
                                fetched_docs.append(rd)
                        pbc_res = {
                            "documents": fetched_docs,
                            "unavailable": cached_entry_obj.get("unavailable") or [],
                            "metered_units_spent": 0,
                            "from_cache": True,
                        }
                    else:
                        if (ks := check_kill_switch(cfg)) is not None:
                            stop_reason = f"kill_switch ({ks})"
                            break
                        pbc_res = client.request_pbc(
                            [tx_id],
                            confirm_live=True,
                            chunk_size=1,
                            download_documents=True,
                        )
                except CacheMissSkipError:
                    cache_miss_skipped = True
                    break
                except Exception as exc:
                    if authoritative:
                        units_spent_total = team_units(client)
                    if isinstance(exc, CorteaAPIError) and _is_operational_limit_error(exc):
                        stop_reason = f"operational_limit ({exc})"
                    else:
                        request_failure = exc
                        stop_reason = f"request_interrupted ({type(exc).__name__})"
                    break

                if is_cache_only_practice:
                    step_units = 1 if (will_cost_unit and pbc_res.get("documents")) else 0
                elif authoritative:
                    step_units = team_units(client) - units_spent_total
                elif already_requested:
                    step_units = 0
                else:
                    step_units = int(pbc_res.get("metered_units_spent") or 0)

                lead_units += step_units
                units_spent_total += step_units

                notices = pbc_res.get("unavailable") or []
                if _record_rejected_pull(tx_id, notices, step_units):
                    rejected_scope = True
                    continue

                requested_entries_ledger.add(tx_id)
                entries_pulled.append(tx_id)

                step_docs = list(pbc_res.get("documents") or [])
                pull_status = (
                    "cached"
                    if pbc_res.get("from_cache")
                    else ("paid" if step_docs else "no_evidence")
                )
                _record_pull_event(
                    rank=int(plan_item["rank"]),
                    entry_number=tx_id,
                    lead_id=lead_id,
                    explicit_entry=is_explicit,
                    note=op_note,
                    status=pull_status,
                    step_units=step_units,
                    docs=step_docs,
                )
                # Checkpoint state right after each pull so a mid-evaluation crash never repays.
                _checkpoint_state()

                for notice in notices:
                    gap = {"requested_entry": tx_id, "notice": notice}
                    if gap not in evidence_gaps:
                        evidence_gaps.append(gap)

                for doc in step_docs:
                    did = str(doc.get("document_id") or "")
                    if did:
                        docs_by_id[did] = doc

                if not docs_by_id:
                    # 0-cost `no_evidence`: try backup entry if available.
                    continue

                ledger_rows = _fetch_ledger_rows(scanner_key, entries_pulled)
                can_pull_more = (
                    (not is_explicit)
                    and (entry_idx + 1 < len(candidate_entries))
                    and (lead_units < lead_budget)
                    and (units_spent_total < effective_cap)
                )
                decision, prepared_docs, model_used, _from_cache = investigator.evaluate(
                    lead=lead,
                    entries_pulled=entries_pulled,
                    ledger_rows=ledger_rows,
                    documents=list(docs_by_id.values()),
                    staff_index=staff_index,
                    already_accused_names=already_accused_names,
                    can_pull_more=can_pull_more,
                    evidence_gaps=evidence_gaps,
                )
                if decision.decision == "need_more" and can_pull_more:
                    continue
                break

            if already_paid_uncached and not entries_pulled:
                _checkpoint_state()
                continue

            if stop_reason:
                # Cached entries reconstruct this lead on restart, including empty first pulls.
                if entries_pulled:
                    outcomes_by_lead[lead_id] = {"lead_id": lead_id, "verdict": "interrupted",
                                                 "entries_pulled": entries_pulled, "units_spent": lead_units}
                break

            if cache_miss_skipped and not entries_pulled:
                outcomes_by_lead[lead_id] = {
                    "rank": plan_item["rank"],
                    "lead_id": lead_id,
                    "title": lead.get("title"),
                    "typologies": lead.get("typologies") or [],
                    "entity_name": lead.get("entity_name"),
                    "verdict": "cache_miss_skipped",
                    "units_spent": 0,
                    "entries_pulled": [],
                    "documents": [],
                    "gate_allowed": False,
                    "gate_rules": ["cache_miss"],
                    "gate_reason": "Skipped in cache-only Practice rehearsal (entry not in on-disk cache).",
                    "updated_at": _utc_now(),
                }
                continue

            if not docs_by_id or decision is None:
                outcomes_by_lead[lead_id] = {
                    "rank": plan_item["rank"],
                    "lead_id": lead_id,
                    "title": lead.get("title"),
                    "typologies": lead.get("typologies") or [],
                    "entity_name": lead.get("entity_name"),
                    "verdict": "pbc_too_broad" if rejected_scope else "no_evidence",
                    "units_spent": lead_units,
                    "entries_pulled": entries_pulled,
                    "evidence_gaps": evidence_gaps,
                    "documents": [],
                    "gate_allowed": False,
                    "gate_rules": ["pbc_too_broad" if rejected_scope else "missing_documents"],
                    "gate_reason": (
                        "Cortea rejected a single-entry PBC request as too broad."
                        if rejected_scope else "No PBC documents were held for the requested entry."
                    ),
                    "updated_at": _utc_now(),
                }
            else:
                resolved_staff = staff_index.resolve_person(
                    name=decision.culprit_name,
                    employee_id=decision.culprit_employee_id,
                )
                canon_name = (
                    str(resolved_staff.get("Name") or "").strip()
                    if resolved_staff is not None
                    else (decision.culprit_name or None)
                )
                canon_emp = (
                    str(resolved_staff.get("Employee no") or "").strip()
                    if resolved_staff is not None
                    else (decision.culprit_employee_id or None)
                )
                canon_pid = (
                    str(resolved_staff.get("Person ID") or "").strip()
                    if resolved_staff is not None
                    else None
                )
                canon_title = (
                    str(resolved_staff.get("Title") or "").strip()
                    if resolved_staff is not None
                    else None
                )
                canon_dept = (
                    str(resolved_staff.get("Department") or "").strip()
                    if resolved_staff is not None
                    else None
                )

                ledger_rows_gate = _fetch_ledger_rows(scanner_key, entries_pulled)
                signed_for_claims = _extract_signed_for_claims(prepared_docs)
                gate_result = evaluate_accusation_gate(
                    lead=lead,
                    candidate_name=canon_name,
                    documents=prepared_docs,
                    disclosures=staff_index.disclosures,
                    ledger_rows=ledger_rows_gate,
                    candidate_person_id=canon_pid,
                    candidate_employee_id=canon_emp,
                    candidate_title=canon_title,
                    model_flagged_routine_clerk=decision.is_only_routine_clerk,
                    extracted_claims_by_doc=signed_for_claims,
                )

                gate_rules = list(gate_result.blocked_rules)
                gate_reasons = list(gate_result.reasons)
                gate_allowed = gate_result.allowed

                if resolved_staff is None and decision.decision == "accuse":
                    gate_allowed = False
                    if "not_in_staff_directory" not in gate_rules:
                        gate_rules.append("not_in_staff_directory")
                    gate_reasons.append(
                        f"Candidate {canon_name!r} ({canon_emp!r}) could not be resolved to company/staff-directory.csv."
                    )
                if decision.is_disclosed_interest and "prior_disclosure" not in gate_rules:
                    gate_allowed = False
                    gate_rules.append("prior_disclosure")
                    gate_reasons.append("Model flagged disclosed conflict of interest in disclosures/all.csv.")

                cited_ids = list(dict.fromkeys(decision.proving_or_clearing_document_ids))
                actor_proof = []
                if decision.decision == "accuse":
                    for doc in prepared_docs:
                        did = doc["document_id"]
                        if did not in cited_ids:
                            continue
                        owners = doc["transaction_ids"] or [doc["transaction_id"]]
                        linked_entries = [entry for entry in entries_pulled if entry in owners]
                        if not linked_entries:
                            continue
                        evidence = extract_actor_evidence(
                            canon_name or "",
                            [doc],
                            candidate_person_id=canon_pid,
                            candidate_employee_id=canon_emp,
                            company_name=company_name,
                            extracted_claims_by_doc=signed_for_claims,
                        )
                        if evidence.has_active_role:
                            actor_proof.extend(
                                {"document_id": did, "transaction_id": entry} for entry in linked_entries
                            )
                    review_reason = _citation_review_reason(
                        {
                            "candidate_name": canon_name,
                            "lead_id": lead_id,
                            "documents": prepared_docs,
                            "cited_document_ids": cited_ids,
                            "actor_proof": actor_proof,
                        },
                        cited_ids[:20],
                        entries_pulled[:100],
                    )
                    if review_reason:
                        gate_allowed = False
                        gate_rules.append("missing_cited_actor_proof")
                        gate_reasons.append(review_reason)

                threshold_ok = (
                    decision.decision == "accuse"
                    and decision.prosecutor_confidence >= cfg.accuse_min_confidence
                    and decision.defense_benign_score <= cfg.accuse_max_benign_score
                )

                if decision.decision == "accuse" and not gate_allowed:
                    verdict = "gate_blocked"
                    initial_appeal_dec: Literal["accuse", "clear", "need_more", "gate_blocked"] = "gate_blocked"
                elif threshold_ok and gate_allowed and resolved_staff is not None:
                    verdict = "accuse_candidate"
                    initial_appeal_dec = "accuse"
                elif decision.decision == "accuse":
                    verdict = "below_threshold"
                    initial_appeal_dec = "accuse"
                elif decision.decision == "need_more":
                    verdict = "need_more"
                    initial_appeal_dec = "need_more"
                else:
                    verdict = "cleared"
                    initial_appeal_dec = "clear"

                def _pull_one_final_appeal(req_tx: str) -> tuple[list[dict[str, Any]] | None, int]:
                    """Pull an appeal entry, reporting a rejected scope without attaching it to evidence."""
                    nonlocal lead_units, units_spent_total
                    if units_spent_total + 1 > effective_cap or check_kill_switch(cfg) is not None:
                        return [], 0
                    cached_obj = client.get_cached_entry(req_tx)
                    if is_cache_only_practice and cached_obj is None:
                        return [], 0
                    already_req = (req_tx in requested_entries_ledger) or (
                        not is_cache_only_practice and cached_obj is not None
                    )
                    if already_req and cached_obj is not None:
                        raw_d = cached_obj.get("documents") or []
                        fetched = [
                            {**rd, **client.get_document(str(rd["document_id"]))} if rd.get("document_id") else rd
                            for rd in raw_d
                        ]
                        spent = 0
                        notices = []
                    else:
                        res = client.request_pbc([req_tx], confirm_live=True, chunk_size=1, download_documents=True)
                        fetched = list(res.get("documents") or [])
                        notices = res.get("unavailable") or []
                        spent = (
                            1
                            if (is_cache_only_practice and fetched)
                            else int(res.get("metered_units_spent") or 0)
                        )
                    lead_units += spent
                    units_spent_total += spent
                    if _record_rejected_pull(req_tx, notices, spent):
                        return None, spent
                    requested_entries_ledger.add(req_tx)
                    for d in fetched:
                        did = str(d.get("document_id") or "")
                        if did:
                            docs_by_id[did] = d
                    return fetched, spent

                appeal_enabled = (
                    (not entries_only)
                    and (not is_explicit)
                    and cfg.enable_appeal_court
                    and "missing_cited_actor_proof" not in gate_rules
                )
                appeal_disp: AppealCourtDisposition = apply_appeal_court(
                    lead=lead,
                    original_decision=initial_appeal_dec,
                    clearing_summary=decision.proving_or_clearing_summary,
                    clearing_reasoning=decision.evidence_reasoning,
                    is_only_routine_clerk=decision.is_only_routine_clerk,
                    is_disclosed_interest=decision.is_disclosed_interest,
                    gate_result=gate_result,
                    candidate_row=resolved_staff if verdict == "accuse_candidate" else None,
                    cited_document_ids=cited_ids,
                    entries_pulled=entries_pulled,
                    documents=prepared_docs,
                    ledger_rows=ledger_rows_gate,
                    staff_index=staff_index,
                    fetch_ledger_rows_fn=lambda txs: _fetch_ledger_rows(scanner_key, txs),
                    pull_one_entry_fn=_pull_one_final_appeal,
                    find_person_payroll_entry_fn=lambda sr: find_person_payroll_entry(
                        get_ledger_connection(scanner_key), sr
                    ),
                    person_screen_index=person_screen_index,
                    model_caller=appeal_model_caller,
                    can_pull_more=(units_spent_total < effective_cap) and (check_kill_switch(cfg) is None),
                    enabled=appeal_enabled,
                )
                entries_pulled = list(appeal_disp.entries_pulled)
                cited_ids = list(appeal_disp.cited_document_ids) or cited_ids
                prepared_docs = list(appeal_disp.documents)
                if appeal_enabled and appeal_disp.gate_result is not None:
                    gate_result = appeal_disp.gate_result
                    gate_allowed = gate_result.allowed
                    gate_rules = list(gate_result.blocked_rules)
                    gate_reasons = list(gate_result.reasons)
                if appeal_enabled:
                    if appeal_disp.final_decision == "accuse" and appeal_disp.candidate_row is not None:
                        verdict = "accuse_candidate"
                        resolved_staff = appeal_disp.candidate_row
                        canon_name = str(resolved_staff.get("Name") or "").strip() or None
                        canon_emp = str(resolved_staff.get("Employee no") or "").strip() or None
                        canon_pid = str(resolved_staff.get("Person ID") or "").strip() or None
                        canon_title = str(resolved_staff.get("Title") or "").strip() or None
                        canon_dept = str(resolved_staff.get("Department") or "").strip() or None
                    elif appeal_disp.final_decision == "need_more":
                        verdict = "need_more"
                    elif appeal_disp.final_decision == "gate_blocked":
                        verdict = "gate_blocked"
                    else:
                        verdict = "cleared"
                        if appeal_disp.appeal_outcome == "downgraded":
                            gate_allowed = False
                            if "defence_appeal_downgraded" not in gate_rules:
                                gate_rules.append("defence_appeal_downgraded")
                            gate_reasons.append(appeal_disp.written_reason)

                quotes = _extract_verbatim_quotes(canon_name, canon_pid, canon_emp, prepared_docs)
                skeptic = _build_skeptic_counterargument(
                    lead=lead,
                    candidate_row=resolved_staff,
                    staff_index=staff_index,
                    gate_result=gate_result if not gate_allowed else None,
                    defense_benign_score=decision.defense_benign_score,
                    prepared_docs=prepared_docs,
                )
                plain_gate_reason = (
                    appeal_disp.written_reason
                    if (cfg.enable_appeal_court and appeal_disp.written_reason)
                    else (
                        " ".join(gate_reasons)
                        if gate_reasons
                        else (
                            f"Passed all gate rules; active roles in documents: "
                            f"{', '.join(gate_result.actor_evidence.roles) or 'verified'}."
                        )
                    )
                )

                outcomes_by_lead[lead_id] = {
                    "rank": plan_item["rank"],
                    "lead_id": lead_id,
                    "title": lead.get("title"),
                    "typologies": lead.get("typologies") or [],
                    "entity_name": lead.get("entity_name"),
                    "exposure_amount": lead.get("exposure_amount", 0.0),
                    "verdict": verdict,
                    "model_decision": decision.decision,
                    "candidate_name": canon_name,
                    "candidate_employee_id": canon_emp,
                    "candidate_person_id": canon_pid,
                    "candidate_title": canon_title,
                    "candidate_department": canon_dept,
                    "prosecutor_confidence": decision.prosecutor_confidence,
                    "defense_benign_score": decision.defense_benign_score,
                    "scheme_two_sentences": _two_sentence_scheme(
                        decision.proving_or_clearing_summary,
                        decision.evidence_reasoning,
                        decision.culprit_role_in_scheme,
                    ),
                    "proving_or_clearing_summary": decision.proving_or_clearing_summary,
                    "evidence_reasoning": decision.evidence_reasoning,
                    "skeptic_counterargument": skeptic,
                    "nearby_dispositions": _nearby_dispositions(lead, staff_index, prepared_docs, cited_ids, canon_emp),
                    "exact_quotes": quotes,
                    "entries_pulled": entries_pulled,
                    "evidence_gaps": evidence_gaps,
                    "cited_document_ids": cited_ids,
                    "actor_proof": actor_proof,
                    "documents": [
                        {
                            "document_id": d["document_id"],
                            "filename": d["filename"],
                            "mime_type": d["mime_type"],
                            "sha256": d["sha256"],
                        }
                        for d in prepared_docs
                    ],
                    "units_spent": lead_units,
                    "gate_allowed": gate_allowed,
                    "gate_rules": gate_rules if gate_rules else ["passed_all_rules"],
                    "gate_reason": plain_gate_reason,
                    "appeal_result": appeal_disp.to_appeal_record(),
                    "appeal_outcome": appeal_disp.appeal_outcome,
                    "appeal_checks": [c.to_dict() for c in appeal_disp.checks],
                    "appeal_units_spent": appeal_disp.units_spent,
                    "actor_roles": list(gate_result.actor_evidence.roles),
                    "model_used": model_used,
                    "updated_at": _utc_now(),
                }

                if verbose:
                    print(
                        f"[INVESTIGATE #{plan_item['rank']:02d}] {lead_id} -> {verdict} | "
                        f"person={canon_name or '-'} ({canon_emp or '-'}) | "
                        f"gate={outcomes_by_lead[lead_id]['gate_rules']} | "
                        f"units={lead_units} (total={units_spent_total}/{effective_cap}) | model={model_used}"
                    )

            if outcomes_by_lead.get(lead_id, {}).get("verdict") in {
                "accuse_candidate",
                "gate_blocked",
                "cleared",
                "no_evidence",
            }:
                for ep in entries_pulled:
                    paid_entry_to_terminal_lead.setdefault(ep, lead_id)

            # Persist resumable state after every single lead
            _checkpoint_state()

            if stop_reason:
                break
    finally:
        client.close()

    elapsed = round(time.perf_counter() - t0, 3)
    counts: dict[str, int] = {}
    for out in outcomes_by_lead.values():
        v = str(out.get("verdict") or "unknown")
        counts[v] = counts.get(v, 0) + 1

    final_state = {
        "stage": "investigate",
        "dataset": "local" if cfg.local_case_dir else cfg.dataset,
        "company_name": company_name,
        "budget": budget,
        "unit_ceiling": ceiling,
        "effective_cap": effective_cap,
        "top_k": top_k,
        "entries_file": str(entries_file) if entries_file is not None else None,
        "entries_only": entries_only,
        "units_spent_total": units_spent_total,
        "requested_entries": sorted(requested_entries_ledger),
        "pull_log": pull_log,
        "gemini_calls_used": investigator.get_call_count(),
        "verdict_counts": counts,
        "stop_reason": stop_reason,
        "elapsed_seconds": elapsed,
        "outcomes_by_lead": outcomes_by_lead,
        "updated_at": _utc_now(),
    }
    _atomic_write_json(state_path, final_state)
    if verbose:
        print(
            f"[INVESTIGATE DONE] units={units_spent_total}/{effective_cap} | "
            f"verdicts={counts} | stop_reason={stop_reason} | {elapsed:.3f}s"
        )
    if request_failure is not None:
        raise request_failure
    return final_state


# ==============================================================================
# Stage 5: `shortlist`
# ==============================================================================


def _evidence_strength_score(outcome: dict[str, Any]) -> float:
    """Compute a deterministic evidence-strength score for ranking accuse candidates."""
    conf = float(outcome.get("prosecutor_confidence") or 0.0)
    benign = float(outcome.get("defense_benign_score", 1.0))
    quotes_n = len(outcome.get("exact_quotes") or [])
    roles_n = len(outcome.get("actor_roles") or [])
    gate_bonus = 100.0 if outcome.get("gate_allowed") else 0.0
    return round(gate_bonus + (conf - benign) * 50.0 + min(quotes_n, 4) * 3.5 + min(roles_n, 4) * 2.5, 2)


def _render_candidate_sheet(rank: int, cand: dict[str, Any]) -> str:
    """Format a human-readable Markdown review sheet for one candidate."""
    docs_fmt = [f"`{d['document_id']}` ({d['filename']})" for d in (cand.get("documents") or [])]
    quotes_lines = [
        f"- **[{q['document_id']} · {q['filename']}]** \"{q['quote']}\""
        for q in (cand.get("exact_quotes") or [])
    ]
    if not quotes_lines:
        quotes_lines = ["- *(No verbatim name/ID line matched; inspect held documents manually before approving!)*"]

    gate_status = "ALLOWED" if cand.get("gate_allowed") else f"BLOCKED ({', '.join(cand.get('gate_rules') or [])})"
    lines = [
        f"## Candidate #{rank}: {cand['name']} (`{cand['employee_id']}`)",
        *(
            [f"> **WARNING — approval-limit bystander pattern:** {cand['approval_only_warning']}"]
            if cand.get("approval_only_warning")
            else []
        ),
        *(
            ["> **WARNING:** the gate BLOCKED this person on another lead; submit will refuse them."]
            if cand.get("also_gate_blocked_elsewhere")
            else []
        ),
        f"- **Title / Dept:** {cand.get('title') or 'Unknown'} · {cand.get('department') or 'Unknown'} (`{cand.get('person_id') or '-'}`)",
        f"- **Source Lead(s):** {', '.join(cand.get('lead_ids') or [])} (`{', '.join(cand.get('typologies') or [])}`)",
        f"- **Evidence Strength:** `{cand['strength_score']}` (confidence `{cand['prosecutor_confidence']:.2f}`, benign `{cand['defense_benign_score']:.2f}`)",
        f"- **Scheme (2 sentences):** {cand['scheme_two_sentences']}",
        f"- **Ledger Entries (`transaction_ids`):** {', '.join(f'`{e}`' for e in cand['transaction_ids'])}",
        f"- **Held Documents (`document_ids`):** {', '.join(docs_fmt)}",
        f"- **Exact submission reasoning:** {cand['reasoning']}",
        "- **Exact Quotes Showing Them Acting:**",
        *quotes_lines,
        f"- **What a Skeptic Would Say:** {cand['skeptic_counterargument']}",
        f"- **Gate Result:** **{gate_status}** — {cand['gate_reason']}",
        "",
    ]
    return "\n".join(lines)


def _approval_only_warning(cand: dict[str, Any]) -> str | None:
    """Return a warning when a candidate's only evidence of action is approving above a limit (bystander pattern)."""
    typologies = {str(t) for t in (cand.get("typologies") or []) if t}
    roles = {str(r) for r in (cand.get("actor_roles") or []) if r}
    if not typologies or not typologies <= FINAL_APPROVAL_ONLY_TYPOLOGIES:
        return None
    if not roles <= FINAL_APPROVAL_ONLY_ROLES:
        return None
    return (
        "Only evidence of action is approving or requesting a delivery above an approval limit "
        f"(typologies: {', '.join(sorted(typologies))}; roles: {', '.join(sorted(roles)) or 'none'}). "
        "No documented diversion, falsification or undisclosed ownership. A bare limit breach is not fraud: "
        "do not approve without independent evidence of covert benefit."
    )


def _derive_shortlist_candidates(
    inv_state: dict[str, Any],
    *,
    min_confidence: float,
    max_benign_score: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Derive ranked accuse candidates, gate-blocked outcomes and cleared leads from investigation state.

    Shared by `shortlist` (which writes them out for human review) and `submit` (which re-derives them
    from disk so nothing in the editable approvals file can widen what gets submitted).
    """
    outcomes = list((inv_state.get("outcomes_by_lead") or {}).values())
    grouped_eligible: dict[str, dict[str, Any]] = {}
    proof_outcomes: dict[str, list[dict[str, Any]]] = {}
    blocked_list: list[dict[str, Any]] = []
    cleared_list: list[dict[str, Any]] = []

    for out in sorted(outcomes, key=_evidence_strength_score, reverse=True):
        verdict = out.get("verdict")
        if verdict == "below_threshold" or (verdict == "cleared" and out.get("model_decision") == "accuse"):
            blocked_list.append({**out, "gate_rules": ["below_threshold"], "gate_reason": "Unresolved: accusation below threshold."})
            continue
        if verdict == "gate_blocked":
            blocked_list.append(out)
            continue
        if verdict == "cleared":
            cleared_list.append(
                {
                    "lead_id": out.get("lead_id"),
                    "person_or_entity": out.get("candidate_name") or out.get("entity_name") or out.get("title"),
                    "reason": out.get("proving_or_clearing_summary") or out.get("gate_reason"),
                }
            )
            continue
        if verdict != "accuse_candidate":
            continue
        conf = float(out.get("prosecutor_confidence") or 0.0)
        benign = float(out.get("defense_benign_score", 1.0))
        if conf < min_confidence or benign > max_benign_score:
            blocked_list.append({**out, "gate_rules": ["below_threshold"], "gate_reason": "Unresolved: accusation below threshold."})
            continue

        person_key = str(out.get("candidate_employee_id") or _norm(out.get("candidate_name")))
        strength = _evidence_strength_score(out)
        cited_docs = list(out.get("cited_document_ids") or [])
        all_doc_objs = list(out.get("documents") or [])
        doc_map = {d["document_id"]: d for d in all_doc_objs}
        cited_doc_objs = [doc_map[did] for did in dict.fromkeys(cited_docs) if did in doc_map]
        review_reason = _citation_review_reason(out, cited_docs[:20], (out.get("entries_pulled") or [])[:100])
        if review_reason:
            blocked_list.append({**out, "gate_rules": ["missing_cited_actor_proof"], "gate_reason": review_reason})
            continue
        proof_outcomes.setdefault(person_key, []).append(out)

        reasoning = str(out.get("evidence_reasoning") or out.get("scheme_two_sentences") or "").strip()
        if len(reasoning) < 50:
            reasoning = (
                f"Held PBC documents {', '.join(d['document_id'] for d in cited_doc_objs)} on entries "
                f"{', '.join(out.get('entries_pulled') or [])} and company/staff-directory.csv establish active "
                f"wrongdoing by {out.get('candidate_name')} ({out.get('candidate_employee_id')}): {reasoning}"
            )
        reasoning = reasoning[:3950]

        existing = grouped_eligible.get(person_key)
        if existing is None:
            grouped_eligible[person_key] = {
                "candidate_id": f"cand-{person_key}",
                "approved": False,
                "approved_by": None,
                "name": out.get("candidate_name"),
                "employee_id": out.get("candidate_employee_id"),
                "person_id": out.get("candidate_person_id"),
                "title": out.get("candidate_title"),
                "department": out.get("candidate_department"),
                "lead_ids": [out.get("lead_id")],
                "typologies": list(out.get("typologies") or []),
                "strength_score": strength,
                "prosecutor_confidence": conf,
                "defense_benign_score": benign,
                "scheme_two_sentences": out.get("scheme_two_sentences") or "",
                "transaction_ids": list(out.get("entries_pulled") or [])[:100],
                "document_ids": [d["document_id"] for d in cited_doc_objs][:20],
                "documents": cited_doc_objs[:20],
                "exact_quotes": [q for q in out.get("exact_quotes") or [] if q["document_id"] in cited_docs[:20]],
                "skeptic_counterargument": out.get("skeptic_counterargument") or "",
                "gate_allowed": bool(out.get("gate_allowed")),
                "gate_rules": list(out.get("gate_rules") or []),
                "gate_reason": out.get("gate_reason") or "",
                "reasoning": reasoning,
                "actor_roles": list(out.get("actor_roles") or []),
            }
        else:
            existing["actor_roles"] = list(dict.fromkeys([*existing["actor_roles"], *(out.get("actor_roles") or [])]))
            existing["lead_ids"] = list(dict.fromkeys([*existing["lead_ids"], out.get("lead_id")]))
            existing["typologies"] = list(dict.fromkeys([*existing["typologies"], *(out.get("typologies") or [])]))
            existing["transaction_ids"] = list(
                dict.fromkeys([*existing["transaction_ids"], *(out.get("entries_pulled") or [])])
            )[:100]
            merged_doc_ids = list(
                dict.fromkeys([*existing["document_ids"], *[d["document_id"] for d in cited_doc_objs]])
            )[:20]
            existing["document_ids"] = merged_doc_ids
            doc_map = {d["document_id"]: d for d in [*existing["documents"], *cited_doc_objs]}
            existing["documents"] = [doc_map[did] for did in merged_doc_ids if did in doc_map]

    for person_key, lead_outcomes in proof_outcomes.items():
        candidate = grouped_eligible[person_key]
        dispositions = [item for out in lead_outcomes for item in out.get("nearby_dispositions", [])]
        notes = list(dict.fromkeys(item["text"] for item in dispositions))
        candidate["reasoning"] += "\nNearby people: " + (" ".join(notes) if notes else
            "No alternative actor disposition documented; other involvement remains unresolved.")
        if len(candidate["reasoning"]) > 4000 or any(
            d.get("document_id") and d["document_id"] not in candidate["document_ids"] for d in dispositions
        ):
            blocked_list.append({**lead_outcomes[0], "gate_rules": ["nearby_evidence_limit"],
                                 "gate_reason": "Needs review: nearby actor evidence exceeds payload limits."})
            del grouped_eligible[person_key]
            continue
        for out in lead_outcomes:
            reason = _citation_review_reason(out, candidate["document_ids"], candidate["transaction_ids"])
            if reason:
                blocked_list.append({**out, "gate_rules": ["missing_cited_actor_proof"], "gate_reason": reason})
                del grouped_eligible[person_key]
                break

    blocked_person_keys = {
        str(b.get("candidate_employee_id") or _norm(b.get("candidate_name")))
        for b in blocked_list
        if b.get("candidate_employee_id") or b.get("candidate_name")
    }
    for cand in grouped_eligible.values():
        cand["approval_only_warning"] = _approval_only_warning(cand)
        person_key = str(cand.get("employee_id") or _norm(cand.get("name")))
        cand["also_gate_blocked_elsewhere"] = person_key in blocked_person_keys
    ranked = sorted(
        grouped_eligible.values(),
        key=lambda c: (
            bool(c.get("approval_only_warning")),
            -float(c["strength_score"]),
            -float(c["prosecutor_confidence"]),
            str(c["name"] or ""),
        ),
    )
    for idx, cand in enumerate(ranked, start=1):
        cand["rank"] = idx
    return ranked, blocked_list, cleared_list


def run_shortlist_stage(
    cfg: FinalRunConfig,
    *,
    min_confidence: float | None = None,
    max_benign_score: float | None = None,
    dry_run: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    """Rank accuse candidates by evidence strength and write human review sheets + `approvals.json`."""
    t0 = time.perf_counter()
    inv_path = cfg.state_dir / "investigation_state.json"
    inv_state = _read_json_if_exists(inv_path)
    if not isinstance(inv_state, dict) or "outcomes_by_lead" not in inv_state:
        raise FileNotFoundError(f"Investigation state not found at {inv_path}; run 'investigate' first.")

    eff_min_conf = min_confidence if min_confidence is not None else cfg.accuse_min_confidence
    eff_max_benign = max_benign_score if max_benign_score is not None else cfg.accuse_max_benign_score

    ranked, blocked_list, cleared_list = _derive_shortlist_candidates(
        inv_state, min_confidence=eff_min_conf, max_benign_score=eff_max_benign
    )

    # Preserve blocked candidates in `approvals.json` with `gate_allowed=False` so `submit` can verify & refuse them
    blocked_entries = [
        {
            "candidate_id": f"blocked-{b.get('lead_id')}",
            "approved": False,
            "name": b.get("candidate_name"),
            "employee_id": b.get("candidate_employee_id"),
            "lead_ids": [b.get("lead_id")],
            "transaction_ids": list(b.get("entries_pulled") or []),
            "document_ids": list(b.get("cited_document_ids") or []),
            "gate_allowed": False,
            "gate_rules": list(b.get("gate_rules") or []),
            "gate_reason": b.get("gate_reason") or "",
            "reasoning": b.get("evidence_reasoning") or "Blocked by accusation gate.",
        }
        for b in blocked_list
    ]

    sheets_dir = cfg.state_dir / "sheets"
    shortlist_md_path = cfg.state_dir / "SHORTLIST.md"
    approvals_path = cfg.state_dir / "approvals.json"

    md_sections = [
        f"# Audit Clue Accusation Shortlist (`{inv_state.get('dataset')}`)",
        f"- Generated: `{_utc_now()}`",
        f"- Units spent: `{inv_state.get('units_spent_total', 0)}` | Eligible candidates: `{len(ranked)}` | "
        f"Blocked by gate: `{len(blocked_entries)}` | Exonerated/cleared leads: `{len(cleared_list)}`",
        "- **Action required:** Review each sheet below, then set `\"approved\": true` in `approvals.json` ONLY for verified culprits.",
        "",
    ]
    for cand in ranked:
        sheet_text = _render_candidate_sheet(cand["rank"], cand)
        md_sections.append(sheet_text)
        if not dry_run:
            sheets_dir.mkdir(parents=True, exist_ok=True)
            slug = _safe_cache_key(f"{cand['rank']:02d}_{cand['employee_id']}_{cand['name']}")
            (sheets_dir / f"{slug}.md").write_text(sheet_text, encoding="utf-8")

    if blocked_entries:
        md_sections.append("## Blocked by Deterministic Gate (Do Not Approve)")
        for b in blocked_entries:
            md_sections.append(
                f"- **{b.get('name') or 'Unknown'} (`{b.get('employee_id') or '-'}`)** on `{b['lead_ids']}` — "
                f"`{', '.join(b['gate_rules'])}`: {b['gate_reason']}"
            )
        md_sections.append("")

    if cleared_list:
        md_sections.append("## Exonerated / Cleared Leads (Demo Video Proof)")
        for c in cleared_list[:25]:
            md_sections.append(f"- **`{c['lead_id']}` ({c['person_or_entity']})**: {c['reason']}")
        md_sections.append("")

    approvals_payload = {
        "stage": "shortlist",
        "dataset": inv_state.get("dataset"),
        "generated_at": _utc_now(),
        "units_spent_total": inv_state.get("units_spent_total", 0),
        "candidates_count": len(ranked),
        "gate_blocked_count": len(blocked_entries),
        "cleared_count": len(cleared_list),
        "candidates": ranked + blocked_entries,
        "cleared_people": cleared_list,
    }

    elapsed = round(time.perf_counter() - t0, 3)
    approvals_payload["elapsed_seconds"] = elapsed

    if not dry_run:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        shortlist_md_path.write_text("\n".join(md_sections), encoding="utf-8")
        _atomic_write_json(approvals_path, approvals_payload)

    if verbose:
        tag = "[DRY-RUN shortlist]" if dry_run else "[SHORTLIST]"
        print(
            f"{tag} eligible={len(ranked)} | gate_blocked={len(blocked_entries)} | "
            f"cleared={len(cleared_list)} | approvals={approvals_path} | {elapsed:.3f}s"
        )
    return approvals_payload


# ==============================================================================
# Stage 6: `submit`
# ==============================================================================


def _standing_claims(client):
    """Index the service snapshot, refusing unidentified or duplicate receipts."""
    rows = client.list_accusations()
    standing = {row["accusation_id"]: row for row in rows}
    if len(rows) != len(standing) or not all(isinstance(i, str) and i for i in standing):
        raise FinalSafetyError("Invalid standing accusation IDs")
    return standing


def _submission_journal(path):
    """Fail closed on unreadable receipts. Only a missing file starts a new journal."""
    if not path.exists():
        return {"submitted": []}
    journal = json.loads(path.read_text())
    if not isinstance(journal["submitted"], list):
        raise FinalSafetyError("Invalid submission journal")
    return journal


def _approved_candidates(cfg: FinalRunConfig, approve_file: Path) -> list[dict[str, Any]]:
    """Re-derive approved shortlist entries from the gate-checked investigation state."""
    if not approve_file.is_file():
        raise FileNotFoundError(f"Approval file not found: {approve_file}")
    approval_data = json.loads(approve_file.read_text(encoding="utf-8"))
    raw_candidates = approval_data.get("candidates") if isinstance(approval_data, dict) else approval_data
    if not isinstance(raw_candidates, list):
        raise ValueError(f"Invalid approval file structure in {approve_file}")

    approved_ids: list[str] = []
    approved_rows: dict[str, dict[str, Any]] = {}
    for c in raw_candidates:
        if not isinstance(c, dict) or c.get("approved") is not True:
            continue
        cid = str(c.get("candidate_id") or "").strip()
        if not cid:
            raise FinalSafetyError(
                f"Refusing submit: an approved row in {approve_file} has no candidate_id ({c.get('name')!r})."
            )
        if cid not in approved_rows:
            approved_ids.append(cid)
            approved_rows[cid] = c
    if not approved_ids:
        raise FinalSafetyError(
            f"Refusing submit: zero candidates marked \"approved\": true in {approve_file}."
        )

    # The approvals file contributes ONLY `approved: true` per candidate_id. Every other field (person,
    # entries, documents, gate verdict, reasoning) is re-derived from the investigation state on disk.
    inv_path = cfg.state_dir / "investigation_state.json"
    inv_state = _read_json_if_exists(inv_path)
    if not isinstance(inv_state, dict) or "outcomes_by_lead" not in inv_state:
        raise FinalSafetyError(f"Refusing submit: investigation state not found at {inv_path}.")
    recorded, _blocked, _cleared = _derive_shortlist_candidates(
        inv_state,
        min_confidence=cfg.accuse_min_confidence,
        max_benign_score=cfg.accuse_max_benign_score,
    )
    recorded_by_id = {str(r["candidate_id"]): r for r in recorded}

    approved_candidates: list[dict[str, Any]] = []
    for cid in approved_ids:
        row = approved_rows[cid]
        rec = recorded_by_id.get(cid)
        if rec is None:
            raise FinalSafetyError(
                f"Refusing gate-blocked or unknown candidate {cid!r} ({row.get('name')!r}): no allowed "
                "accuse_candidate verdict for this person in investigation_state.json."
            )
        review_fields = ("name", "employee_id", "transaction_ids", "document_ids", "reasoning",
                         "documents", "exact_quotes", "scheme_two_sentences", "skeptic_counterargument")
        mismatches = [key for key in review_fields if row.get(key) != rec.get(key)]
        if mismatches:
            raise FinalSafetyError(
                f"Refusing candidate {cid!r}: approvals.json does not match the recorded verdict ({'; '.join(mismatches)})."
            )
        blocked_rules = [r for r in (rec.get("gate_rules") or []) if r != "passed_all_rules"]
        if rec.get("gate_allowed") is not True or blocked_rules or rec.get("also_gate_blocked_elsewhere"):
            raise FinalSafetyError(
                f"Refusing gate-blocked candidate {rec.get('name')!r} ({rec.get('employee_id')!r}): recorded "
                f"rules={blocked_rules or ['gate_not_allowed']}"
                f"{' and blocked on another lead' if rec.get('also_gate_blocked_elsewhere') else ''}."
            )
        approved_candidates.append(rec)
    return approved_candidates


def _operator_claims(cfg: FinalRunConfig, claims_file: Path, drop_list: Path) -> list[dict[str, Any]]:
    """Validate every hand-verified claim against local evidence before any service call."""
    try:
        lines = claims_file.read_text(encoding="utf-8-sig").splitlines()
        drop_names = {
            name.strip().casefold() for name in drop_list.read_text(encoding="utf-8-sig").splitlines()
            if name.strip()
        }
    except (OSError, UnicodeError) as exc:
        raise FinalSafetyError("Could not read the claims file or drop list as UTF-8.") from exc

    scanner_key = _resolve_scanner_dataset_key(cfg)
    staff = load_records(scanner_key).get("staff") or []
    cache_key = f"local_{cfg.local_case_dir.name}" if cfg.local_case_dir is not None else cfg.dataset
    documents_dir = cfg.raw_data_dir / "pbc_cache" / cache_key / "documents"
    candidates = []
    seen_employees = set()
    for line_no, line in enumerate(lines, 1):
        if not line.strip():
            continue
        label = f"Claim line {line_no}"
        try:
            draft = AccusationDraft.model_validate_json(line, strict=True).model_dump()
        except ValidationError as exc:
            fields = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            raise FinalSafetyError(f"{label}: invalid claim schema ({', '.join(sorted(fields)) or 'JSON object expected'}).") from None
        name, employee = draft["name"], draft["employee_id"]
        if name.casefold() in drop_names:
            raise FinalSafetyError(f"{label}: name is on the drop list.")
        matches = [row for row in staff if row.get("Employee no") == employee]
        if len(matches) != 1 or matches[0].get("Name") != name:
            raise FinalSafetyError(f"{label}: name and employee ID must match one staff-directory row exactly.")
        if employee in seen_employees:
            raise FinalSafetyError(f"{label}: employee already occurs in the claims file.")
        seen_employees.add(employee)
        if re.search(r"\[CONFIRM:|TODO", json.dumps(draft, ensure_ascii=False), re.IGNORECASE):
            raise FinalSafetyError(f"{label}: contains [CONFIRM: or TODO.")
        if len(draft["reasoning"]) > 3800:
            raise FinalSafetyError(f"{label}: reasoning must be 50–3800 characters.")
        if any(not tx.startswith("GJ-") or len(tx) == 3 for tx in draft["transaction_ids"]):
            raise FinalSafetyError(f"{label}: transaction IDs must be GJ- Entry numbers.")
        for doc_id in draft["document_ids"]:
            stem = _safe_cache_key(doc_id)
            meta = _read_json_if_exists(_resolve_within(documents_dir, f"{stem}.meta.json"))
            body = _resolve_within(documents_dir, f"{stem}.bin")
            if not isinstance(meta, dict) or meta.get("document_id") != doc_id or not body.is_file():
                raise FinalSafetyError(f"{label}: document {doc_id!r} is not held in the PBC cache.")
        candidates.append(draft)

    if not candidates:
        raise FinalSafetyError("Claims file contains no claims.")
    entry_ids = [tx for claim in candidates for tx in claim["transaction_ids"]]
    try:
        missing = _validate_entries_in_ledger(scanner_key, entry_ids)
    except (OSError, ValueError) as exc:
        raise FinalSafetyError("Could not validate claims against the downloaded ledger.") from exc
    if missing:
        raise FinalSafetyError(f"Entry numbers missing from the downloaded ledger: {', '.join(missing)}.")
    return candidates


def _confirm_operator_claim(payload: dict[str, Any]) -> None:
    """Present one validated claim and require its exact confirmation in a terminal."""
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    confirmation = f"SUBMIT {payload['employee_id']}"
    try:
        typed = input(f"Type {confirmation} to submit this claim: ")
    except EOFError:
        typed = ""
    if typed != confirmation:
        raise FinalSafetyError("Claim was not confirmed. No further claims were sent.")


@serialized_final
def run_submit_stage(
    cfg: FinalRunConfig,
    *,
    approve_file: Path | None = None,
    claims_file: Path | None = None,
    drop_list: Path | None = None,
    i_am_sure_final: bool = False,
    allow_practice_requests: bool = False,
    dry_run: bool = False,
    injected_client: Any | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """Submit approved shortlist entries or explicitly confirmed hand-verified claims."""
    t0 = time.perf_counter()
    enforce_final_live_gate(cfg, stage="submit", i_am_sure_final=i_am_sure_final, dry_run=dry_run)
    if not dry_run and (ks := check_kill_switch(cfg)) is not None:
        raise FinalSafetyError(f"Kill switch active ({ks}); refusing submit until cleared.")
    if approve_file is not None and claims_file is None and drop_list is None:
        approved_candidates = _approved_candidates(cfg, approve_file)
    elif approve_file is None and claims_file is not None and drop_list is not None:
        approved_candidates = _operator_claims(cfg, claims_file, drop_list)
        if not dry_run:
            if not sys.stdin.isatty():
                raise FinalSafetyError("Hand-verified claims require an interactive terminal.")
            if (cfg.dataset == PRACTICE_DATASET and cfg.local_case_dir is None
                    and not allow_practice_requests and injected_client is None):
                raise FinalSafetyError("Practice CLI writes require --allow-practice-requests or --local-case.")
    else:
        raise FinalSafetyError("Provide either --approve or --claims-file with --drop-list.")

    if dry_run:
        summary = {
            "stage": "submit",
            "dry_run": True,
            "dataset": "local" if cfg.local_case_dir else cfg.dataset,
            "would_submit_count": len(approved_candidates),
            "would_submit_people": [
                {"name": c.get("name"), "employee_id": c.get("employee_id"), "entries": len(c.get("transaction_ids") or [])}
                for c in approved_candidates
            ],
            "elapsed_seconds": round(time.perf_counter() - t0, 3),
        }
        if claims_file is not None:
            summary["claims"] = approved_candidates
        if verbose:
            print(f"[DRY-RUN submit] {json.dumps(summary, indent=2)}")
        return summary

    submissions_path = cfg.state_dir / "submissions.json"
    journal = _submission_journal(submissions_path)
    submitted_records = journal["submitted"]

    client = _build_client(
        cfg,
        allow_practice_requests=allow_practice_requests,
        i_am_sure_final=i_am_sure_final,
        injected_client=injected_client,
    )
    new_receipts: list[dict[str, Any]] = []
    stop_reason: str | None = None
    try:
        pending_employee = (journal.get("pending", {}).get("payload") or {}).get("employee_id")
        for cand in sorted(approved_candidates, key=lambda c: c["employee_id"] != pending_employee):
            ks = check_kill_switch(cfg)
            if ks is not None:
                stop_reason = f"kill_switch ({ks})"
                break

            payload = {
                "name": str(cand["name"]).strip(),
                "employee_id": str(cand.get("employee_id") or "").strip(),
                "transaction_ids": list(cand["transaction_ids"])[:100],
                "document_ids": list(cand["document_ids"])[:20],
                "reasoning": str(cand["reasoning"]).strip()[:4000],
            }
            standing = _standing_claims(client)
            pending = journal.get("pending")
            employee = payload["employee_id"]
            if not employee:
                raise FinalSafetyError("Missing canonical employee ID")
            if pending and pending["op"] == "withdraw":
                raise FinalSafetyError("Resume the pending withdrawal before submitting")
            if pending and pending["payload"]["employee_id"] != employee:
                raise FinalSafetyError("Pending submission requires reconciliation")
            if any(not row.get("employee_id") and _norm(row.get("name")) == _norm(payload["name"])
                   for row in standing.values()):
                raise FinalSafetyError("Standing claim for this name lacks a canonical employee ID")
            matching = [i for i, row in standing.items() if str(row.get("employee_id")) == employee]
            if pending:
                before = set(pending["before"])
                added = standing.keys() - before
                if before - standing.keys() or (added and (len(added) != 1 or set(matching) != added)):
                    raise FinalSafetyError("Unexpected change in standing IDs during submit")
                if added:
                    claim_id = next(iter(added))
                    server = standing[claim_id]
                    original = pending["payload"]
                    if server.get("name") != original["name"] or set(server["transaction_ids"]) != set(original["transaction_ids"]):
                        raise FinalSafetyError("Standing claim differs from pending intent")
                    submitted_records.append({**original, "accusation_id": claim_id, "withdrawn": False})
                    journal.pop("pending")
                    _atomic_write_json(submissions_path, journal)
                    continue
                if pending["payload"] != payload:
                    raise FinalSafetyError("Pending payload differs from current approval")
            prior = [r for r in submitted_records if str(r.get("employee_id")) == employee]
            if prior:
                expected = {r["accusation_id"] for r in prior if not r.get("withdrawn")}
                if set(matching) != expected:
                    raise FinalSafetyError("Standing IDs disagree with local receipts")
                continue  # Includes withdrawal tombstones: stale approvals cannot resurrect claims.
            if matching:
                if claims_file is not None and all(standing[i].get("name") == payload["name"] for i in matching):
                    if verbose:
                        print(f"[SKIPPED] {payload['name']} ({employee}) already has a standing claim.")
                    continue
                raise FinalSafetyError("Unjournaled standing claim for employee")
            if claims_file is not None:
                if any(_norm(row.get("name")) == _norm(payload["name"]) for row in standing.values()):
                    raise FinalSafetyError("A standing claim for this name has a different employee ID.")
                _confirm_operator_claim(payload)
                if _standing_claims(client) != standing:
                    raise FinalSafetyError("Standing claims changed during confirmation. Rerun submit to reconcile.")
            if (ks := check_kill_switch(cfg)) is not None:
                stop_reason = f"kill_switch ({ks})"
                break
            journal["pending"] = {"op": "submit", "payload": payload, "before": sorted(standing)}
            _atomic_write_json(submissions_path, journal)
            resp = client.submit_accusation(payload, confirm_submit=True)
            if not resp.get("accusation_id") or resp["accusation_id"] in standing or resp.get("recorded") is False:
                raise FinalSafetyError("Unconfirmed accusation receipt")
            rec = {**resp, **payload, "submitted_at": _utc_now(), "withdrawn": False}
            submitted_records.append(rec)
            journal.pop("pending")
            new_receipts.append(rec)
            _atomic_write_json(submissions_path, journal)

            if verbose:
                print(
                    f"[SUBMITTED] {rec['name']} ({rec['employee_id']}) -> "
                    f"accusation_id={rec['accusation_id']} remaining={rec.get('remaining')}"
                )
    finally:
        client.close()

    elapsed = round(time.perf_counter() - t0, 3)
    out = {
        "stage": "submit",
        "dataset": "local" if cfg.local_case_dir else cfg.dataset,
        "submitted_this_run": len(new_receipts),
        "total_recorded": len([r for r in submitted_records if not r.get("withdrawn")]),
        "receipts": new_receipts,
        "stop_reason": stop_reason,
        "elapsed_seconds": elapsed,
    }
    if verbose and stop_reason:
        print(f"[KILL-SWITCH] {stop_reason}")
    return out


# ==============================================================================
# Stage 7 & 8: `withdraw` and `status`
# ==============================================================================


@serialized_final
def run_withdraw_stage(
    cfg: FinalRunConfig,
    *,
    accusation_id: str,
    i_am_sure_final: bool = False,
    dry_run: bool = False,
    injected_client: Any | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """Withdraw a standing Final accusation (`DELETE /api/final/accuse/{id}`) and update local log."""
    clean_id = str(accusation_id or "").strip()
    if not clean_id:
        raise ValueError("--id accusation_id must not be empty.")

    enforce_final_live_gate(cfg, stage="withdraw", i_am_sure_final=i_am_sure_final, dry_run=dry_run)
    ks = check_kill_switch(cfg)
    if ks is not None and not dry_run:
        raise FinalSafetyError(f"Kill switch active ({ks}); refusing withdraw until cleared.")

    if dry_run:
        res = {
            "stage": "withdraw",
            "dry_run": True,
            "dataset": "local" if cfg.local_case_dir else cfg.dataset,
            "would_withdraw_id": clean_id,
        }
        if verbose:
            print(f"[DRY-RUN withdraw] {json.dumps(res, indent=2)}")
        return res

    client = _build_client(
        cfg,
        allow_practice_requests=True,
        i_am_sure_final=i_am_sure_final,
        injected_client=injected_client,
    )
    try:
        submissions_path = cfg.state_dir / "submissions.json"
        journal = _submission_journal(submissions_path)
        pending = journal.get("pending")
        intent = {"op": "withdraw", "id": clean_id}
        if pending and pending != intent:
            raise FinalSafetyError("Another accusation intent needs reconciliation")
        standing = _standing_claims(client)
        receipt = next((r for r in journal["submitted"] if r["accusation_id"] == clean_id), None)
        if clean_id in standing:
            if receipt is None:
                receipt = dict(standing[clean_id])
                journal["submitted"].append(receipt)
            if (ks := check_kill_switch(cfg)) is not None:
                raise FinalSafetyError(f"Kill switch active ({ks}); refusing withdraw until cleared.")
            journal["pending"] = intent
            _atomic_write_json(submissions_path, journal)
            client.withdraw_accusation(clean_id)
            if clean_id in _standing_claims(client):
                raise FinalSafetyError("Withdrawal still standing")
        elif not receipt or not (pending or receipt.get("withdrawn")):
            raise FinalSafetyError("Unknown standing ID")
        receipt.update(withdrawn=True, withdrawn_at=_utc_now())
        journal.pop("pending", None)
        _atomic_write_json(submissions_path, journal)
        api_res = {"withdrawn": True}
    finally:
        client.close()

    if verbose:
        print(f"[WITHDRAWN] accusation_id={clean_id} -> {api_res}")
    return {"stage": "withdraw", "accusation_id": clean_id, **api_res}


def run_status_stage(
    cfg: FinalRunConfig,
    *,
    offline: bool = False,
    dry_run: bool = False,
    injected_client: Any | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    """Report standing accusations, metered units used, remaining allowance, and local stage counts."""
    inv_state = _read_json_if_exists(cfg.state_dir / "investigation_state.json", {})
    approvals_state = _read_json_if_exists(cfg.state_dir / "approvals.json", {})
    sub_state = _read_json_if_exists(cfg.state_dir / "submissions.json", {})

    usage: dict[str, Any] = {}
    standing: list[dict[str, Any]] = []
    source = "local_state"

    if not dry_run and not offline:
        client = (
            injected_client
            if injected_client is not None
            else (
                LocalGymCaseClient(cfg.local_case_dir, cache_root=cfg.raw_data_dir / "pbc_cache")
                if cfg.local_case_dir is not None
                else CorteaClient(dataset=cfg.dataset, base_url=cfg.base_url, cache_root=cfg.raw_data_dir / "pbc_cache")
            )
        )
        try:
            usage = client.get_usage()
            standing = client.list_accusations()
            source = "local_gym_api" if cfg.local_case_dir is not None else "cortea_live_api"
        finally:
            if injected_client is None:
                client.close()
    else:
        usage = {"metered_units": inv_state.get("units_spent_total", 0)}
        standing = [r for r in (sub_state.get("submitted") or []) if not r.get("withdrawn")]

    units_used = int(usage.get("metered_units") or usage.get("transaction_units") or 0)
    remaining_accusations = max(0, cfg.max_standing_accusations - len(standing))
    remaining_unit_ceiling = max(0, cfg.unit_ceiling - units_used)

    report = {
        "stage": "status",
        "source": source,
        "dataset": "local" if cfg.local_case_dir else cfg.dataset,
        "dry_run": dry_run,
        "standing_accusations_count": len(standing),
        "standing_ids": [row["accusation_id"] for row in standing],
        "remaining_accusation_allowance": remaining_accusations,
        "metered_units_used": units_used,
        "unit_ceiling": cfg.unit_ceiling,
        "remaining_unit_ceiling": remaining_unit_ceiling,
        "standing_accusations": standing,
        "usage": usage,
        "local_summary": {
            "investigated_leads": len(inv_state.get("outcomes_by_lead") or {}),
            "shortlisted_candidates": approvals_state.get("candidates_count", 0),
            "gate_blocked_candidates": approvals_state.get("gate_blocked_count", 0),
            "cleared_leads": approvals_state.get("cleared_count", 0),
        },
    }
    if verbose:
        print(
            f"[STATUS ({source})] dataset={report['dataset']} | units_used={units_used} "
            f"(ceiling_rem={remaining_unit_ceiling}/{cfg.unit_ceiling}) | "
            f"standing_accusations={len(standing)} (allowance_rem={remaining_accusations}/{cfg.max_standing_accusations}) | "
            f"standing_ids={report['standing_ids']} | local={report['local_summary']}"
        )
    return report


# ==============================================================================
# CLI Entrypoint
# ==============================================================================


def _build_common_parser(*, suppress_defaults: bool) -> argparse.ArgumentParser:
    """Create shared CLI flags usable either before or after the stage subcommand."""
    default_val = argparse.SUPPRESS if suppress_defaults else None
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument(
        "--dataset",
        choices=[PRACTICE_DATASET, FINAL_DATASET],
        default=argparse.SUPPRESS if suppress_defaults else PRACTICE_DATASET,
        help="Target Cortea dataset ('practice' or 'final').",
    )
    p.add_argument(
        "--local-case",
        type=Path,
        default=default_val,
        help="Run offline against a generated Gym case directory (reads documents/manifest.json, never truth.json).",
    )
    p.add_argument("--raw-data-dir", type=Path, default=default_val, help="Override raw_data root directory.")
    p.add_argument("--state-dir", type=Path, default=default_val, help="Override stage state output directory.")
    p.add_argument("--unit-ceiling", type=int, default=default_val, help="Global unit ceiling (default: 60).")
    p.add_argument(
        "--allow-above-ceiling",
        "--override-unit-ceiling",
        dest="allow_above_ceiling",
        action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="Explicit second flag required to exceed the global 60-unit ceiling.",
    )
    p.add_argument("--kill-switch-file", type=Path, default=default_val, help="Custom kill-switch file path.")
    p.add_argument(
        "--i-am-sure-final",
        action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="Explicit operator confirmation required for live Final investigate/submit/withdraw.",
    )
    p.add_argument(
        "--allow-practice-requests",
        action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="Allow live network calls on --dataset practice (otherwise cache-only).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS if suppress_defaults else False,
        help="Preview actions without spending units, writing stage mutations, or submitting accusations.",
    )
    return p


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI parser with all eight Final-day subcommands."""
    root_common = _build_common_parser(suppress_defaults=False)
    sub_common = _build_common_parser(suppress_defaults=True)

    parser = argparse.ArgumentParser(
        prog="python -m pbc_ai.final_run",
        description="Final-day staged driver and rehearsal runner for Cortea Audit Clue.",
        parents=[root_common],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_dl = sub.add_parser("download", parents=[sub_common], help="Download or verify ledger and corporate records.")
    p_dl.add_argument("--offline", action="store_true", help="Verify local files and extract a local records archive without network.")
    p_dl.add_argument("--force", action="store_true", help="Re-download even if files already exist locally.")

    p_scan = sub.add_parser("scan", parents=[sub_common], help="Run zero-PBC forensic scan and write ranked leads.")
    p_scan.add_argument("--no-reconcilers", action="store_true", help="Skip corporate-records reconcilers.")
    p_scan.add_argument("--stage-a", action="store_true", help="Add ClickHouse Stage A leads (or AUDIT_CLUE_STAGE_A=1).")

    p_plan = sub.add_parser("plan", parents=[sub_common], help="Build zero-cost per-lead entry and unit plan.")
    p_plan.add_argument("--max-entries-per-lead", type=int, default=None, help="Max entries planned per lead.")

    p_inv = sub.add_parser("investigate", parents=[sub_common], help="Pull PBC bundles per plan or --entries-file within budget.")
    p_inv.add_argument(
        "--budget",
        type=int,
        default=None,
        help="Cumulative PBC unit budget for this run (defaults to --unit-ceiling when --entries-only is set).",
    )
    p_inv.add_argument(
        "--top",
        type=int,
        default=None,
        dest="top_k",
        help="Investigate at most top K ranked leads (required unless --entries-only is set).",
    )
    p_inv.add_argument(
        "--entries-file",
        type=Path,
        default=None,
        help="File with explicit Entry numbers (one per line, optional '# note') pulled in exact order.",
    )
    p_inv.add_argument(
        "--entries-only",
        action="store_true",
        help="Pull ONLY Entry numbers from --entries-file; do not add planner leads or follow-up pulls.",
    )
    p_inv.add_argument(
        "--deterministic-only",
        action="store_true",
        help="Skip Gemini API calls and use the deterministic document reader.",
    )
    p_inv.add_argument(
        "--no-gemini-fallback",
        action="store_true",
        help="Raise on Gemini errors instead of falling back to deterministic evaluation.",
    )
    p_inv.add_argument("--force-reevaluate", action="store_true", help="Re-evaluate leads already in disk state.")

    p_short = sub.add_parser("shortlist", parents=[sub_common], help="Rank candidates and write human approval sheets.")
    p_short.add_argument("--min-confidence", type=float, default=None, help="Minimum prosecutor confidence.")
    p_short.add_argument("--max-benign", type=float, default=None, help="Maximum defense benign score.")

    p_sub = sub.add_parser("submit", parents=[sub_common], help="Submit approved or hand-verified claims.")
    submit_source = p_sub.add_mutually_exclusive_group(required=True)
    submit_source.add_argument("--approve", type=Path, dest="approve_file", help="Path to edited approvals.json.")
    submit_source.add_argument("--claims-file", type=Path, help="Hand-verified claims as JSON Lines.")
    p_sub.add_argument("--drop-list", type=Path, help="Required with --claims-file. One excluded staff name per line.")

    p_wd = sub.add_parser("withdraw", parents=[sub_common], help="Withdraw a standing Final accusation by ID.")
    p_wd.add_argument("--id", type=str, required=True, dest="accusation_id", help="Accusation ID to withdraw.")

    p_st = sub.add_parser("status", parents=[sub_common], help="Show standing accusations, units used, and allowances.")
    p_st.add_argument("--offline", action="store_true", help="Read local disk state only without calling API.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning exit code 0 on success or 2 on safety-rail refusal."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    cfg = load_final_config(
        dataset=args.dataset,
        local_case_dir=args.local_case,
        raw_data_dir=args.raw_data_dir,
        state_dir=args.state_dir,
        unit_ceiling=args.unit_ceiling,
        kill_switch_path=args.kill_switch_file,
    )

    try:
        if args.command == "download":
            run_download_stage(
                cfg,
                force=args.force,
                offline=args.offline,
                dry_run=args.dry_run,
                allow_practice_requests=args.allow_practice_requests,
            )
        elif args.command == "scan":
            run_scan_stage(
                cfg,
                include_reconcilers=not args.no_reconcilers,
                dry_run=args.dry_run,
                stage_a=args.stage_a,
            )
        elif args.command == "plan":
            run_plan_stage(
                cfg,
                max_entries_per_lead=args.max_entries_per_lead,
                allow_above_ceiling=args.allow_above_ceiling,
                dry_run=args.dry_run,
            )
        elif args.command == "investigate":
            run_investigate_stage(
                cfg,
                budget=args.budget,
                top_k=args.top_k,
                entries_file=args.entries_file,
                entries_only=args.entries_only,
                i_am_sure_final=args.i_am_sure_final,
                allow_practice_requests=args.allow_practice_requests,
                allow_above_ceiling=args.allow_above_ceiling,
                deterministic_only=args.deterministic_only,
                fallback_deterministic_on_error=not args.no_gemini_fallback,
                force_reevaluate=args.force_reevaluate,
                dry_run=args.dry_run,
            )
        elif args.command == "shortlist":
            run_shortlist_stage(
                cfg,
                min_confidence=args.min_confidence,
                max_benign_score=args.max_benign,
                dry_run=args.dry_run,
            )
        elif args.command == "submit":
            run_submit_stage(
                cfg,
                approve_file=args.approve_file,
                claims_file=args.claims_file,
                drop_list=args.drop_list,
                i_am_sure_final=args.i_am_sure_final,
                allow_practice_requests=args.allow_practice_requests,
                dry_run=args.dry_run,
            )
        elif args.command == "withdraw":
            run_withdraw_stage(
                cfg,
                accusation_id=args.accusation_id,
                i_am_sure_final=args.i_am_sure_final,
                dry_run=args.dry_run,
            )
        elif args.command == "status":
            run_status_stage(
                cfg,
                offline=args.offline,
                dry_run=args.dry_run,
            )
    except (FinalSafetyError, ModelPreflightError) as exc:
        print(f"[SAFETY-BLOCK] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
