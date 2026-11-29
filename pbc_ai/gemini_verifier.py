"""Tier-3 Gemini PBC evidence verifier with call budget cap, SHA-256 cache, and Prosecutor/Defense gate."""

from __future__ import annotations

import csv
import fcntl
import hashlib
import io
import json
import os
import sys
import re
import tempfile
import threading
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field, field_validator

from forensics.case_ids import split_person_reference

from .accusation_gate import evaluate_accusation_gate
from .config import (
    GEMINI_BACKOFF_BASE_SECONDS,
    GEMINI_BACKOFF_MAX_SECONDS,
    GEMINI_FALLBACK_MODEL,
    GEMINI_HTTP_TIMEOUT_MS,
    GEMINI_LAST_FALLBACK_MODEL,
    GEMINI_PRIMARY_MODEL,
    GEMINI_TEMPERATURE,
    GEMINI_THINKING_BUDGET,
    GEMINI_MAX_RESPONSE_TOKENS,
)
from .cortea_client import _extract_document_text
from .model_preflight import configured_gemini_key, preflight_primary_model

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PRIMARY_MODEL = GEMINI_PRIMARY_MODEL
DEFAULT_FALLBACK_MODEL = GEMINI_FALLBACK_MODEL
# 0 means no call budget. Set MAX_GEMINI_CALLS to a positive number to enforce one.
DEFAULT_MAX_GEMINI_CALLS = 0

_DISCLOSURE_BENIGN_FLOOR = 0.75
_NO_CULPRIT_CLERK_BENIGN_FLOOR = 0.45
_REVERSAL_BENIGN_FLOOR = 0.40
_CLEAR_INNOCENT_THRESHOLD = 0.25

_AP_CLERK_TITLES = (
    "accounts payable specialist",
    "accounts payable clerk",
    "ap clerk",
    "general ledger accountant",
    "gl accountant",
)
_REVERSAL_MARKERS = (
    "credit memo",
    "credit note",
    "reversal",
    "reversed entry",
    "refunded in full",
    "voided",
    "clerical error",
    "duplicate entry corrected",
    "reclassed",
    "reclassified",
)
_STRONG_FRAUD_MARKERS = (
    "beneficial owner",
    "kickback",
    "shell company",
    "self-approved",
    "self approved",
    "forged",
    "personal iban",
    "undisclosed conflict",
    "split invoice",
    "split po",
)


class GeminiCallLimitError(RuntimeError):
    """Raised when the persistent MAX_GEMINI_CALLS budget has been exhausted."""


class ExtractedClaims(BaseModel):
    requester: str | None = None
    approver: str | None = None
    receiver: str | None = None
    beneficial_owner: str | None = None
    amount: float | None = None
    iban: str | None = None


class DocumentHighlight(BaseModel):
    label: str
    quote: str
    bbox: list[int] = Field(min_length=4, max_length=4)

    @field_validator("bbox")
    @classmethod
    def _validate_bbox(cls, coords: list[int]) -> list[int]:
        if len(coords) != 4:
            raise ValueError("bbox must contain exactly 4 coordinates [ymin, xmin, ymax, xmax].")
        clamped = [max(0, min(1000, int(c))) for c in coords]
        ymin, xmin, ymax, xmax = clamped
        if ymin > ymax:
            ymin, ymax = ymax, ymin
        if xmin > xmax:
            xmin, xmax = xmax, xmin
        return [ymin, xmin, ymax, xmax]


class DocumentEvidence(BaseModel):
    document_id: str
    transaction_id: str | None = None
    filename: str
    mime_type: str
    sha256: str
    text_excerpt: str
    extracted_claims: ExtractedClaims = Field(default_factory=ExtractedClaims)
    highlights: list[DocumentHighlight] = Field(default_factory=list)


class ProsecutorDefenseVerdict(BaseModel):
    prosecutor_confidence: float = Field(ge=0.0, le=1.0)
    defense_benign_score: float = Field(ge=0.0, le=1.0)
    recommended_action: Literal["accuse", "pull_1_more_pbc", "clear_innocent"]
    culprit_name: str | None = None
    culprit_employee_id: str | None = None
    prosecutor_summary: str
    defense_counterargument: str
    ap_clerk_cleared: bool = False
    cited_document_ids: list[str] = Field(default_factory=list)
    cited_record_paths: list[str] = Field(default_factory=list)


class _GeminiDocAnalysis(BaseModel):
    document_id: str
    extracted_claims: ExtractedClaims = Field(default_factory=ExtractedClaims)
    highlights: list[DocumentHighlight] = Field(default_factory=list)


class _GeminiVerificationResponse(BaseModel):
    document_analyses: list[_GeminiDocAnalysis] = Field(default_factory=list)
    verdict: ProsecutorDefenseVerdict


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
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


def _parse_csv_with_metadata_header(raw_text: str) -> str:
    """Format Cortea records CSV (metadata block, blank line, table rows) cleanly."""
    lines = raw_text.splitlines()
    blank_idx: int | None = None
    for idx, line in enumerate(lines):
        if not line.strip():
            blank_idx = idx
            break
    if blank_idx is not None and blank_idx + 1 < len(lines):
        meta = "\n".join(lines[:blank_idx]).strip()
        table_lines = lines[blank_idx + 1 :]
        reader = csv.reader(io.StringIO("\n".join(table_lines)))
        formatted_rows = [" | ".join(cell.strip() for cell in row) for row in reader if any(c.strip() for c in row)]
        if formatted_rows:
            return f"{meta}\n\n" + "\n".join(formatted_rows) if meta else "\n".join(formatted_rows)
    return raw_text.strip()


def extract_document_text(document: dict[str, Any]) -> tuple[str, str, str, bytes | None]:
    """Resolve (text, mime_type, sha256, raw_bytes) from a cached or in-memory PBC document."""
    filename = str(document.get("filename") or document.get("document_id") or "document.bin")
    mime_type = (
        str(document.get("mime_type") or document.get("content_type") or "").split(";", 1)[0].strip().lower()
    )

    raw_bytes: bytes | None = None
    for key in ("content_bytes", "raw_bytes", "bytes_data"):
        candidate = document.get(key)
        if isinstance(candidate, (bytes, bytearray)):
            raw_bytes = bytes(candidate)
            break

    if raw_bytes is None:
        local_path = document.get("local_path") or document.get("path")
        if local_path:
            path_obj = Path(str(local_path))
            if path_obj.is_file():
                raw_bytes = path_obj.read_bytes()

    if not mime_type:
        suffix = Path(filename).suffix.lower()
        mime_type = {
            ".pdf": "application/pdf",
            ".html": "text/html",
            ".htm": "text/html",
            ".csv": "text/csv",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }.get(suffix, "text/plain")

    text = ""
    for text_key in ("extracted_text", "text", "content", "text_excerpt"):
        val = document.get(text_key)
        if isinstance(val, str) and val.strip():
            text = val.strip()
            break

    if not text and raw_bytes is not None:
        text = _extract_document_text(raw_bytes, mime_type, filename)
        if (mime_type == "text/csv" or Path(filename).suffix.lower() == ".csv") and text:
            text = _parse_csv_with_metadata_header(text)
    elif text and (mime_type == "text/csv" or Path(filename).suffix.lower() == ".csv"):
        text = _parse_csv_with_metadata_header(text)

    sha256 = str(document.get("sha256") or "").strip().lower()
    if not sha256:
        hash_source = raw_bytes if raw_bytes is not None else text.encode("utf-8")
        sha256 = hashlib.sha256(hash_source).hexdigest()

    return text, mime_type, sha256, raw_bytes


class _PersistentCallCounter:
    """Thread- and process-safe persistent Gemini API call budget counter."""

    def __init__(self, counter_path: Path) -> None:
        self._path = counter_path
        self._lock_path = counter_path.with_suffix(".lock")
        self._thread_lock = threading.Lock()
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def _read_unlocked(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"count": 0, "history": []}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"count": 0, "history": []}
        if not isinstance(data, dict):
            return {"count": 0, "history": []}
        return {"count": int(data.get("count", 0)), "history": list(data.get("history") or [])}

    def get_count(self) -> int:
        with self._thread_lock:
            return self._read_unlocked()["count"]

    def consume(self, model: str, max_calls: int) -> int:
        with self._thread_lock:
            with open(self._lock_path, "a+", encoding="utf-8") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    state = self._read_unlocked()
                    current = int(state["count"])
                    if max_calls > 0 and current >= max_calls:
                        raise GeminiCallLimitError(
                            f"Persistent Gemini call budget exhausted ({current}/{max_calls})."
                        )
                    new_count = current + 1
                    history = state["history"][-49:]
                    history.append(
                        {
                            "n": new_count,
                            "model": model,
                            "ts": datetime.now(timezone.utc).isoformat(),
                        }
                    )
                    _atomic_write_json(self._path, {"count": new_count, "history": history})
                    return new_count
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _is_transient_gemini_error(exc: Exception) -> bool:
    """Return True for retryable Gemini 503/429/unavailable/timeout errors."""
    if isinstance(exc, TimeoutError):
        return True
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in {408, 429, 500, 502, 503, 504}:
        return True
    text = f"{type(exc).__name__} {getattr(exc, 'status', '')} {exc}".upper()
    return any(
        marker in text
        for marker in (
            "503",
            "429",
            "UNAVAILABLE",
            "OVERWHELMED",
            "RESOURCE_EXHAUSTED",
            "DEADLINE_EXCEEDED",
            "TIMEOUT",
            "TIMED OUT",
            "INTERNAL",
        )
    )


def _is_model_unavailable_error(exc: Exception) -> bool:
    """Return True if a Gemini model identifier is 404/unsupported and should fall back."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in {400, 404}:
        text = str(exc).upper()
        if "NOT_FOUND" in text or "NOT FOUND" in text or "MODEL" in text:
            return True
    return False


def _norm_str(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _extract_person_id_from_disclosure(employee_field: str) -> str | None:
    match = re.search(r"\((p-\d+)\)", employee_field or "", re.IGNORECASE)
    return match.group(1).lower() if match else None


def _strip_paren_id(employee_field: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*", " ", employee_field or "").strip().lower()


def _find_matching_disclosures(
    lead: dict[str, Any],
    culprit_name: str | None,
    disclosures: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Check disclosures/all.csv rows for a match against the lead's people and entity."""
    primary = lead.get("primary_person") or {}
    candidate_names = {
        _norm_str(primary.get("name")),
        _norm_str(culprit_name),
    } - {""}
    candidate_person_ids = {
        _norm_str(primary.get("person_id")),
    } - {""}

    entity_id = _norm_str(lead.get("entity_id"))
    entity_name = _norm_str(lead.get("entity_name"))

    matches: list[dict[str, Any]] = []
    for row in disclosures:
        if not isinstance(row, dict):
            continue
        emp_raw = str(row.get("Employee") or row.get("employee") or row.get("employee_name") or "")
        emp_pid = _extract_person_id_from_disclosure(emp_raw) or _norm_str(row.get("person_id"))
        emp_name = _strip_paren_id(emp_raw)

        person_match = (emp_pid and emp_pid in candidate_person_ids) or (emp_name and emp_name in candidate_names)
        if not person_match:
            continue

        sup_id = _norm_str(row.get("Supplier ID") or row.get("supplier_id"))
        sup_name = _norm_str(row.get("Supplier") or row.get("supplier"))
        nature = _norm_str(row.get("Nature") or row.get("nature"))

        entity_match = False
        if entity_id and sup_id and entity_id == sup_id:
            entity_match = True
        elif entity_name and sup_name and sup_name not in {"-", "none", "n/a"}:
            entity_match = entity_name in sup_name or sup_name in entity_name
        elif entity_name and nature:
            tokens = [t for t in re.split(r"[^a-z0-9]+", entity_name) if len(t) >= 4]
            if tokens and any(tok in nature for tok in tokens):
                entity_match = True
        elif sup_id in {"", "-"} and sup_name in {"", "-"}:
            if entity_id.startswith("customer") and "customer" in nature:
                entity_match = True
            elif not entity_id and not entity_name and nature:
                entity_match = True

        if entity_match:
            matches.append(row)
    return matches


def _collect_ap_clerks(lead: dict[str, Any]) -> set[str]:
    clerks: set[str] = set()
    for person in lead.get("related_people") or []:
        if not isinstance(person, dict):
            continue
        role = _norm_str(person.get("role"))
        title = _norm_str(person.get("title"))
        note = _norm_str(person.get("note"))
        name = _norm_str(person.get("name"))
        if (
            "ap_clerk" in role
            or "clerk" in role
            or any(t in title for t in _AP_CLERK_TITLES)
            or "posted ap line only" in note
        ) and name:
            clerks.add(name)

    warning = str(lead.get("ap_clerk_trap_warning") or "")
    m = re.search(r"Preparer\s+([A-Z][A-Za-z.\-']+(?:\s+[A-Z][A-Za-z.\-']+)+)", warning)
    if m:
        clerks.add(_norm_str(m.group(1)))

    primary = lead.get("primary_person") or {}
    if any(t in _norm_str(primary.get("title")) for t in _AP_CLERK_TITLES) and primary.get("name"):
        clerks.add(_norm_str(primary.get("name")))
    return clerks


def _extract_claims_regex(text: str) -> tuple[ExtractedClaims, list[DocumentHighlight]]:
    patterns = {
        "requester": r"(?:Requested\s*by|Requester|Requisitioner)\s*[:\-]\s*([^\n\r;|]+)",
        "approver": r"(?:Approved\s*by|Approver|Authori[sz]ed\s*by|Signed(?:\s*by)?)\s*[:\-]\s*([^\n\r;|]+)",
        "receiver": r"(?:Received\s*by|Receiver|Goods\s*received\s*by|Delivery\s*signed(?:\s*by)?)\s*[:\-]\s*([^\n\r;|]+)",
        "beneficial_owner": r"(?:Beneficial\s*owner|UBO|Owner|Director)\s*[:\-]\s*([^\n\r;|]+)",
        "iban": r"\b([A-Z]{2}\d{2}[A-Z0-9]{10,30})\b",
        "amount": r"(?:Total|Amount|Invoice\s*Total|Payment\s*Amount|USD|\$)\s*[:\-]?\s*\$?\s*([0-9][0-9,]*(?:\.[0-9]{2})?)",
    }

    extracted: dict[str, Any] = {}
    highlights: list[DocumentHighlight] = []
    lines = text.splitlines() or [text]
    total_lines = max(1, len(lines))

    def _bbox_for_quote(quote: str) -> list[int]:
        q_low = quote.lower()
        for idx, line in enumerate(lines):
            if q_low in line.lower():
                ymin = int((idx / total_lines) * 900) + 40
                ymax = min(980, ymin + max(35, int(900 / total_lines)))
                pos = line.lower().find(q_low)
                line_len = max(1, len(line))
                xmin = max(20, int((pos / line_len) * 800))
                xmax = min(960, max(xmin + 120, int(((pos + len(quote)) / line_len) * 920)))
                return [ymin, xmin, ymax, xmax]
        return [100, 80, 160, 720]

    for field, pat in patterns.items():
        match = re.search(pat, text, re.IGNORECASE)
        if not match:
            continue
        raw_val = match.group(1).strip()
        if field == "amount":
            try:
                extracted["amount"] = float(raw_val.replace(",", ""))
            except ValueError:
                continue
        else:
            extracted[field] = raw_val
        quote = match.group(0).strip()[:180]
        highlights.append(
            DocumentHighlight(
                label=field.replace("_", " ").title(),
                quote=quote,
                bbox=_bbox_for_quote(quote),
            )
        )

    return ExtractedClaims(**extracted), highlights


class GeminiEvidenceVerifier:
    """Tier-3 Gemini PBC evidence verifier with strict budget cap and Defense Skeptic gate."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        primary_model: str | None = None,
        fallback_models: Sequence[str] = (DEFAULT_FALLBACK_MODEL,),
        max_calls: int | None = None,
        cache_dir: str | Path | None = None,
        genai_client: Any | None = None,
        load_env: bool = True,
    ) -> None:
        self._api_key = configured_gemini_key(api_key=api_key, load_env=load_env)
        self._primary_ready = False
        self._preflight_lock = threading.Lock()
        self.primary_model = (
            primary_model or os.environ.get("GEMINI_MODEL", DEFAULT_PRIMARY_MODEL)
        ).strip()
        chain = [self.primary_model, *[m.strip() for m in fallback_models if m and m.strip()]]
        if DEFAULT_FALLBACK_MODEL not in chain:
            chain.append(DEFAULT_FALLBACK_MODEL)
        chain.append(GEMINI_LAST_FALLBACK_MODEL)
        self.model_chain: list[str] = list(dict.fromkeys(chain))

        if max_calls is None:
            raw_cap = os.environ.get("MAX_GEMINI_CALLS", str(DEFAULT_MAX_GEMINI_CALLS)).strip()
            max_calls = int(raw_cap or DEFAULT_MAX_GEMINI_CALLS)
        if max_calls < 0:
            raise ValueError("max_calls must be >= 0.")
        self.max_calls = max_calls

        self.cache_dir = Path(cache_dir) if cache_dir is not None else (PROJECT_ROOT / "raw_data" / "pbc_cache" / "gemini")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._counter = _PersistentCallCounter(self.cache_dir / "call_counter.json")
        self._injected_client = genai_client
        self._client: Any | None = None

    def __repr__(self) -> str:
        return (
            f"GeminiEvidenceVerifier(primary_model={self.primary_model!r}, "
            f"max_calls={self.max_calls!r}, api_key_configured={bool(self._api_key)!r})"
        )

    def get_call_count(self) -> int:
        return self._counter.get_count()

    def get_remaining_calls(self) -> int:
        if self.max_calls <= 0:
            return sys.maxsize
        return max(0, self.max_calls - self._counter.get_count())

    def _get_genai_client(self) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        if self._client is None:
            self._client = genai.Client(api_key=self._api_key, http_options=types.HttpOptions(timeout=GEMINI_HTTP_TIMEOUT_MS))
        return self._client

    def _compute_cache_path(
        self,
        *,
        mode: str,
        lead: dict[str, Any],
        prepared_docs: list[dict[str, Any]],
        disclosures: Sequence[dict[str, Any]],
    ) -> Path:
        canonical = {
            "mode": mode,
            "primary_model": self.primary_model if mode == "live" else "offline",
            "lead": {
                "lead_id": lead.get("lead_id"),
                "entity_id": lead.get("entity_id"),
                "entity_name": lead.get("entity_name"),
                "primary_person": lead.get("primary_person"),
                "related_people": lead.get("related_people"),
                "typologies": lead.get("typologies"),
                "signals": lead.get("signals"),
                "risk_score": lead.get("risk_score"),
                "ap_clerk_trap_warning": lead.get("ap_clerk_trap_warning"),
            },
            "documents": [
                {
                    "document_id": d["document_id"],
                    "transaction_id": d["transaction_id"],
                    "filename": d["filename"],
                    "mime_type": d["mime_type"],
                    "sha256": d["sha256"],
                    "text": d["text"],
                }
                for d in prepared_docs
            ],
            "disclosures": list(disclosures),
        }
        digest = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()
        return self.cache_dir / f"{mode}_{digest}.json"

    def _build_gemini_contents(
        self,
        lead: dict[str, Any],
        prepared_docs: list[dict[str, Any]],
        disclosures: Sequence[dict[str, Any]],
    ) -> list[Any]:
        context_payload = {
            "lead": {
                "lead_id": lead.get("lead_id"),
                "title": lead.get("title"),
                "primary_person": lead.get("primary_person"),
                "related_people": lead.get("related_people"),
                "entity_name": lead.get("entity_name"),
                "entity_id": lead.get("entity_id"),
                "typologies": lead.get("typologies"),
                "risk_score": lead.get("risk_score"),
                "exposure_amount": lead.get("exposure_amount"),
                "signals": lead.get("signals"),
                "ap_clerk_trap_warning": lead.get("ap_clerk_trap_warning"),
            },
            "disclosures": list(disclosures),
            "documents": [
                {
                    "document_id": d["document_id"],
                    "transaction_id": d["transaction_id"],
                    "filename": d["filename"],
                    "mime_type": d["mime_type"],
                    "text": d["text"][:15000],
                }
                for d in prepared_docs
            ],
        }
        contents: list[Any] = [
            "Analyze the audit lead, PBC documents, and disclosures below.\n"
            + json.dumps(context_payload, indent=2, default=str)
        ]
        for doc in prepared_docs:
            raw = doc.get("raw_bytes")
            mime = doc["mime_type"]
            if isinstance(raw, bytes) and 0 < len(raw) <= 10 * 1024 * 1024 and (
                mime.startswith("image/") or mime == "application/pdf"
            ):
                contents.append(f"Binary attachment for {doc['document_id']} ({doc['filename']}):")
                contents.append(types.Part.from_bytes(data=raw, mime_type=mime))
        return contents

    def _invoke_gemini(
        self,
        lead: dict[str, Any],
        prepared_docs: list[dict[str, Any]],
        disclosures: Sequence[dict[str, Any]],
    ) -> tuple[_GeminiVerificationResponse, str]:
        """Try each model with bounded thinking and fall back to local evidence checks."""
        system_instruction = (
            "You are a Tier-3 forensic audit verifier running two adversarial roles:\n"
            "1. PROSECUTOR: Extract requester, approver, receiver, beneficial_owner, amount, iban, "
            "and normalized [ymin, xmin, ymax, xmax] bounding boxes (integers 0-1000) for key quotes.\n"
            "2. DEFENSE SKEPTIC: Rigorously test innocent explanations: (a) check disclosures/all.csv "
            "for already-disclosed conflicts, (b) distinguish routine AP/GL clerks who only posted ledger lines "
            "from the actual requester/approver/beneficial owner, and (c) look for credit memos, reversals, "
            "refunds, or honest clerical mistakes.\n"
            "Set recommended_action='clear_innocent' whenever defense_benign_score >= 0.25."
        )
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=GEMINI_TEMPERATURE,
            thinking_config=types.ThinkingConfig(thinking_budget=GEMINI_THINKING_BUDGET),
            max_output_tokens=GEMINI_MAX_RESPONSE_TOKENS,
            response_mime_type="application/json",
            response_schema=_GeminiVerificationResponse,
        )
        contents = self._build_gemini_contents(lead, prepared_docs, disclosures)
        client = self._get_genai_client()

        for idx, model_name in enumerate(self.model_chain):
            self._counter.consume(model_name, self.max_calls)
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                if _is_model_unavailable_error(exc):
                    continue
                if _is_transient_gemini_error(exc):
                    if idx + 1 < len(self.model_chain):
                        time.sleep(min(GEMINI_BACKOFF_BASE_SECONDS * 2**idx, GEMINI_BACKOFF_MAX_SECONDS))
                    continue
                raise

            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, _GeminiVerificationResponse):
                return parsed, model_name
            if isinstance(parsed, dict):
                return _GeminiVerificationResponse.model_validate(parsed), model_name
            raw_text = getattr(response, "text", None)
            if isinstance(raw_text, str) and raw_text.strip():
                return _GeminiVerificationResponse.model_validate_json(raw_text), model_name
            raise RuntimeError(f"Gemini model {model_name} returned an empty or unparseable response.")

        return self._verify_offline(lead, prepared_docs, disclosures), "offline-heuristic"

    def _verify_offline(
        self,
        lead: dict[str, Any],
        prepared_docs: list[dict[str, Any]],
        disclosures: Sequence[dict[str, Any]],
    ) -> _GeminiVerificationResponse:
        doc_analyses: list[_GeminiDocAnalysis] = []
        combined_text_parts: list[str] = []

        for doc in prepared_docs:
            claims, highlights = _extract_claims_regex(doc["text"])
            doc_analyses.append(
                _GeminiDocAnalysis(
                    document_id=doc["document_id"],
                    extracted_claims=claims,
                    highlights=highlights,
                )
            )
            combined_text_parts.append(doc["text"])

        combined_text = "\n".join(combined_text_parts).lower()
        primary = lead.get("primary_person") or {}
        primary_name = str(primary.get("name") or "").strip() or None
        primary_emp_id = str(primary.get("employee_id") or "").strip() or None

        prosecutor_score = 0.0
        prosecutor_reasons: list[str] = []

        risk_score = float(lead.get("risk_score") or 0.0)
        if risk_score >= 85.0:
            prosecutor_score += 0.35
            prosecutor_reasons.append(f"High analytical risk score ({risk_score:.1f})")
        elif risk_score >= 60.0:
            prosecutor_score += 0.20

        typologies = [str(t) for t in (lead.get("typologies") or [])]
        if typologies:
            prosecutor_score += min(0.25, 0.12 * len(typologies))
            prosecutor_reasons.append(f"Typologies flagged: {', '.join(typologies)}")

        signals = lead.get("signals") or []
        if signals:
            prosecutor_score += min(0.20, 0.08 * len(signals))

        strong_hits = [m for m in _STRONG_FRAUD_MARKERS if m in combined_text]
        if strong_hits:
            prosecutor_score += min(0.35, 0.15 * len(strong_hits))
            prosecutor_reasons.append(f"Documentary markers found: {', '.join(strong_hits[:3])}")

        for analysis in doc_analyses:
            c = analysis.extracted_claims
            if c.requester and c.approver and _norm_str(c.requester) == _norm_str(c.approver):
                prosecutor_score += 0.25
                prosecutor_reasons.append(f"Self-approval detected ({c.requester})")
            if c.requester and c.receiver and _norm_str(c.requester) == _norm_str(c.receiver):
                prosecutor_score += 0.20
                prosecutor_reasons.append(f"Self-receipt detected ({c.receiver})")
            if c.beneficial_owner:
                prosecutor_score += 0.25
                prosecutor_reasons.append(f"Beneficial owner named ({c.beneficial_owner})")

        prosecutor_confidence = round(min(0.98, max(0.05, prosecutor_score)), 4)

        benign_score = 0.05
        defense_notes: list[str] = []
        if not prepared_docs:
            benign_score = max(benign_score, 0.20)
            defense_notes.append("No PBC source documents have been reviewed yet.")
        if any(m in combined_text for m in _REVERSAL_MARKERS) and not strong_hits:
            benign_score = max(benign_score, _REVERSAL_BENIGN_FLOOR)
            defense_notes.append("Documents indicate reversal/credit memo/clerical correction.")

        cited_doc_ids = [d["document_id"] for d in prepared_docs if d.get("document_id")]
        action: Literal["accuse", "pull_1_more_pbc", "clear_innocent"]
        if benign_score >= _CLEAR_INNOCENT_THRESHOLD:
            action = "clear_innocent"
        elif prosecutor_confidence >= 0.75 and primary_name and cited_doc_ids:
            action = "accuse"
        else:
            action = "pull_1_more_pbc"

        verdict = ProsecutorDefenseVerdict(
            prosecutor_confidence=prosecutor_confidence,
            defense_benign_score=round(min(1.0, benign_score), 4),
            recommended_action=action,
            culprit_name=primary_name,
            culprit_employee_id=primary_emp_id,
            prosecutor_summary="; ".join(prosecutor_reasons) or "Preliminary ledger signals require documentary corroboration.",
            defense_counterargument=" ".join(defense_notes) or "No benign explanation established from reviewed documents.",
            ap_clerk_cleared=False,
            cited_document_ids=cited_doc_ids,
            cited_record_paths=[],
        )
        return _GeminiVerificationResponse(document_analyses=doc_analyses, verdict=verdict)

    def _enforce_prosecutor_defense_gate(
        self,
        *,
        lead: dict[str, Any],
        prepared_docs: list[dict[str, Any]],
        disclosures: Sequence[dict[str, Any]],
        raw_result: _GeminiVerificationResponse,
    ) -> tuple[list[dict[str, Any]], ProsecutorDefenseVerdict]:
        """Apply deterministic Prosecutor vs. Defense Skeptic guardrails to model or fallback output."""
        analysis_by_id = {a.document_id: a for a in raw_result.document_analyses}
        doc_evidences: list[DocumentEvidence] = []
        for doc in prepared_docs:
            doc_id = doc["document_id"]
            analysis = analysis_by_id.get(doc_id)
            if analysis is None:
                claims, highlights = _extract_claims_regex(doc["text"])
            else:
                claims = analysis.extracted_claims
                highlights = analysis.highlights
            doc_evidences.append(
                DocumentEvidence(
                    document_id=doc_id,
                    transaction_id=doc.get("transaction_id"),
                    filename=doc["filename"],
                    mime_type=doc["mime_type"],
                    sha256=doc["sha256"],
                    text_excerpt=doc["text"][:2000],
                    extracted_claims=claims,
                    highlights=highlights,
                )
            )

        verdict = raw_result.verdict.model_copy(deep=True)
        if not verdict.cited_document_ids:
            verdict.cited_document_ids = [d.document_id for d in doc_evidences]

        defense_notes = [verdict.defense_counterargument.strip()] if verdict.defense_counterargument.strip() else []
        record_paths = list(dict.fromkeys(verdict.cited_record_paths))

        # 1. AP-clerk distinction check: never blame a routine AP/GL clerk without direct actor evidence,
        #    and NEVER transfer blame to the first other name found in the documents.
        ap_clerks = _collect_ap_clerks(lead)
        clerk_acting_directly = False
        for ev in doc_evidences:
            for actor in (
                ev.extracted_claims.approver,
                ev.extracted_claims.requester,
                ev.extracted_claims.receiver,
            ):
                norm_actor = _norm_str(actor)
                if norm_actor and norm_actor in ap_clerks:
                    clerk_acting_directly = True

        if ap_clerks:
            culprit_norm = _norm_str(verdict.culprit_name)
            if culprit_norm in ap_clerks:
                if not clerk_acting_directly:
                    verdict.culprit_name = None
                    verdict.culprit_employee_id = None
                    verdict.ap_clerk_cleared = True
                    verdict.defense_benign_score = max(verdict.defense_benign_score, _NO_CULPRIT_CLERK_BENIGN_FLOOR)
                    defense_notes.append(
                        "Routine AP/GL clerk cleared; blame is not transferred to another name in the documents "
                        "without an independent verdict naming that person as an active actor."
                    )
                else:
                    verdict.ap_clerk_cleared = False
            else:
                verdict.ap_clerk_cleared = True

        # 2. Deterministic post-model accusation gate (active actor, POL-EXP allowance, prior disclosure before posting date).
        extracted_claims_by_doc = {
            ev.document_id: ev.extracted_claims.model_dump() for ev in doc_evidences
        }
        gate_target = verdict.culprit_name or str((lead.get("primary_person") or {}).get("name") or "").strip() or None
        gate_result = evaluate_accusation_gate(
            lead=lead,
            candidate_name=gate_target,
            documents=prepared_docs,
            disclosures=disclosures,
            extracted_claims_by_doc=extracted_claims_by_doc,
        )
        matched_disclosures = list(gate_result.matched_disclosures)
        # Also check lead primary_person disclosure when the model's culprit name had no active role in docs.
        if not matched_disclosures and not gate_result.actor_evidence.has_active_role:
            primary_name = str((lead.get("primary_person") or {}).get("name") or "").strip()
            if primary_name and _norm_str(primary_name) != _norm_str(gate_target):
                primary_gate = evaluate_accusation_gate(
                    lead=lead,
                    candidate_name=primary_name,
                    documents=prepared_docs,
                    disclosures=disclosures,
                    extracted_claims_by_doc=extracted_claims_by_doc,
                )
                matched_disclosures = list(primary_gate.matched_disclosures)

        if matched_disclosures:
            verdict.defense_benign_score = max(verdict.defense_benign_score, _DISCLOSURE_BENIGN_FLOOR)
            if "disclosures/all.csv" not in record_paths:
                record_paths.append("disclosures/all.csv")

        if verdict.recommended_action == "accuse" and not gate_result.allowed:
            if verdict.defense_benign_score < _CLEAR_INNOCENT_THRESHOLD:
                verdict.defense_benign_score = max(verdict.defense_benign_score, _NO_CULPRIT_CLERK_BENIGN_FLOOR)
            verdict.recommended_action = "clear_innocent"
            for reason in gate_result.reasons:
                defense_notes.append(f"Accusation gate blocked: {reason}")
        elif matched_disclosures:
            for reason in gate_result.reasons:
                if "disclosure" in reason.lower():
                    defense_notes.append(reason)

        # 3. Innocent mistake / reversal check when no strong fraud indicators exist.
        combined_text = "\n".join(d["text"] for d in prepared_docs).lower()
        strong_hits = [m for m in _STRONG_FRAUD_MARKERS if m in combined_text]
        if any(m in combined_text for m in _REVERSAL_MARKERS) and not strong_hits:
            verdict.defense_benign_score = max(verdict.defense_benign_score, _REVERSAL_BENIGN_FLOOR)
            defense_notes.append("Reviewed documents show reversal/credit-memo/clerical correction indicators.")

        # 4. Hard Prosecutor vs. Defense Skeptic verdict rule.
        verdict.defense_benign_score = round(max(0.0, min(1.0, verdict.defense_benign_score)), 4)
        verdict.prosecutor_confidence = round(max(0.0, min(1.0, verdict.prosecutor_confidence)), 4)
        if verdict.defense_benign_score >= _CLEAR_INNOCENT_THRESHOLD:
            verdict.recommended_action = "clear_innocent"
        elif verdict.recommended_action == "accuse" and (
            verdict.prosecutor_confidence < 0.75 or not verdict.culprit_name or not verdict.cited_document_ids
        ):
            verdict.recommended_action = "pull_1_more_pbc"

        verdict.cited_record_paths = record_paths
        verdict.defense_counterargument = " ".join(dict.fromkeys(n for n in defense_notes if n))
        return [d.model_dump() for d in doc_evidences], verdict

    def verify_lead(
        self,
        lead: dict[str, Any],
        documents: Sequence[dict[str, Any]],
        disclosures: Sequence[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Verify a lead against PBC documents and disclosures with Prosecutor vs. Defense gate."""
        disclosures_list = list(disclosures or [])
        prepared_docs: list[dict[str, Any]] = []
        for idx, doc in enumerate(documents):
            text, mime_type, sha256, raw_bytes = extract_document_text(doc)
            doc_id = str(doc.get("document_id") or f"DOC-{idx + 1:03d}")
            prepared_docs.append(
                {
                    "document_id": doc_id,
                    "transaction_id": doc.get("transaction_id"),
                    "filename": str(doc.get("filename") or f"{doc_id}.bin"),
                    "mime_type": mime_type,
                    "sha256": sha256,
                    "text": text,
                    "raw_bytes": raw_bytes,
                }
            )

        is_live = bool(self._api_key) or (self._injected_client is not None)
        if is_live and self._injected_client is None and not self._primary_ready:
            with self._preflight_lock:
                if not self._primary_ready:
                    preflight_primary_model(self._get_genai_client(), self.primary_model)
                    self._primary_ready = True
        mode = "live" if is_live else "offline"
        cache_path = self._compute_cache_path(
            mode=mode,
            lead=lead,
            prepared_docs=prepared_docs,
            disclosures=disclosures_list,
        )

        if cache_path.is_file():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    return {**cached, "from_cache": True}
            except (OSError, json.JSONDecodeError):
                pass

        if is_live:
            raw_result, model_used = self._invoke_gemini(lead, prepared_docs, disclosures_list)
        else:
            raw_result = self._verify_offline(lead, prepared_docs, disclosures_list)
            model_used = "offline-heuristic"

        doc_evidences, verdict = self._enforce_prosecutor_defense_gate(
            lead=lead,
            prepared_docs=prepared_docs,
            disclosures=disclosures_list,
            raw_result=raw_result,
        )
        verdict_dict = verdict.model_dump()
        flat_highlights = [
            {**hl, "document_id": doc["document_id"]}
            for doc in doc_evidences
            for hl in doc.get("highlights", [])
        ]

        result = {
            **verdict_dict,
            "verdict": verdict_dict,
            "documents": doc_evidences,
            "highlights": flat_highlights,
            "model": model_used,
            "mode": mode,
            "from_cache": False,
        }
        if not is_live or model_used != "offline-heuristic":
            _atomic_write_json(cache_path, result)
        return result
