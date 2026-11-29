"""Pydantic v2 wire models for CONTRACT.md section 4, mirroring `frontend/src/types/contract.ts`.

Overview:
    Request bodies use `extra="forbid"` and strict field validators, so a stray field such as
    a deleted `confirm_live` or a caller-supplied `phone` is a 422, not silently ignored.
    Response models are the FastAPI `response_model`s: they filter any internal field and
    fail loudly in tests if a route drifts from the UI types. Deleted contract fields
    (scores, verdicts, `bbox`, `html_preview`, sandbox OTPs) do not exist here.

Use cases:
    - Validating `/pbc/request`, `/reading`, `/accuse/start-2fa` and `/accuse/confirm` bodies.
    - Guaranteeing every JSON answer matches the TypeScript types field by field.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.security import ENTRY_NUMBER_RE, SAFE_ID_RE

DatasetName = Literal["practice", "final"]


def _safe_id(value: str, label: str) -> str:
    """Allowlist identifier check shared by request validators."""
    cleaned = value.strip()
    if not cleaned or ".." in cleaned or not SAFE_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {label}.")
    return cleaned


def _entry_number(value: str) -> str:
    """Ledger Entry number check; Line IDs (`JEL-*`) are refused."""
    cleaned = value.strip()
    if not cleaned or ".." in cleaned or not ENTRY_NUMBER_RE.fullmatch(cleaned):
        raise ValueError("Invalid Entry number.")
    if cleaned.upper().startswith("JEL-"):
        raise ValueError("This is a Line ID (JEL-*). Send the ledger Entry number.")
    return cleaned


class _Strict(BaseModel):
    """Base for request bodies: unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")


class _Wire(BaseModel):
    """Base for response models: only declared fields are serialized."""

    model_config = ConfigDict(extra="ignore")


# ----------------------------------------------------------------- shared shapes


class Person(_Wire):
    person_id: str | None
    employee_id: str
    name: str
    title: str | None
    department: str | None


class LedgerActor(Person):
    ledger_role: Literal["preparer", "approver"]


class Entity(_Wire):
    id: str | None
    name: str | None
    kind: Literal["supplier", "customer", "employee", "none"]


class Claim(_Wire):
    accusation_id: str
    name: str
    employee_id: str
    transaction_ids: list[str]
    document_ids: list[str]
    status: Literal["correct", "wrong", "recorded", "withdrawn"]
    submitted_at: str | None
    entries_matched: int | None
    entries_cited: int | None


class DocMeta(_Wire):
    document_id: str
    entry_number: str
    filename: str
    content_type: str
    sha256: str


# ------------------------------------------------------------------- 4.1 health


class EngineStatus(_Wire):
    name: Literal["clickhouse"]
    location: Literal["local", "cloud", "unknown"]
    scan_seconds: float | None


class GeminiStatus(_Wire):
    model: str
    reachable: bool | None


class CorteaStatus(_Wire):
    token_expires_at: str | None


class Locks(_Wire):
    final_pbc: bool
    final_accuse: bool


class HealthResponse(_Wire):
    engine: EngineStatus
    gemini: GeminiStatus
    cortea: CorteaStatus
    locks: Locks
    datasets: list[DatasetName]


# ----------------------------------------------------------------- 4.2 overview


class OverviewResponse(_Wire):
    dataset: Annotated[str, Field(pattern=r"^(?:practice|final|case-[0-9a-f]{16})$")]
    ledger_rows: int
    unique_entries: int
    usage: dict[str, Any] | None
    usage_fetched_at: str | None
    claims: list[Claim] | None
    claims_fetched_at: str | None


# -------------------------------------------------------------- 4.3 / 4.4 leads


class LeadSummary(_Wire):
    lead_id: str
    title: str
    typologies: list[str]
    entity: Entity
    ledger_actors: list[LedgerActor]
    entry_count: int
    exposure_amount: float
    held_entry_count: int
    state: Literal["no_docs", "docs_held", "actor_named", "accused", "lookalike"]
    named_actor: Person | None
    cleared_reason: str | None


class LeadsResponse(_Wire):
    leads: list[LeadSummary]
    lookalikes: list[LeadSummary]


class LeadSignal(_Wire):
    code: str
    summary: str
    record_paths: list[str]


class LeadEntry(_Wire):
    entry_number: str
    posting_date: str
    source: str
    document_number: str
    memo: str
    amount: float
    preparer: str
    approver: str
    diagnostic: bool
    pull: Literal["not_pulled", "held", "no_evidence", "unavailable"]
    document_ids: list[str]


class ReadingQuote(_Wire):
    document_id: str
    text: str
    supports: Literal["actor", "scheme", "innocent"]
    verified: Literal["text_match", "model_read_image", "not_found"]


class ReadingCheck(_Wire):
    code: Literal[
        "ACTOR_IN_DIRECTORY", "ACTOR_IN_DOCUMENTS", "ACTOR_NOT_ONLY_LEDGER", "DISCLOSURE",
        "POLICY_OR_DELEGATION", "ENABLING_RIGHT", "REVERSED_IN_LEDGER", "DOCS_HELD", "ALREADY_CLAIMED",
    ]
    status: Literal["pass", "fail", "warn", "unknown"]
    detail: str
    source: str | None


class Reading(_Wire):
    model: str
    prompt_version: str
    read_at: str
    cached: bool
    named_actor: Person | None
    quotes: list[ReadingQuote]
    checks: list[ReadingCheck]
    draft_reasoning: str


class LeadDetail(LeadSummary):
    signals: list[LeadSignal]
    entries: list[LeadEntry]
    documents: list[DocMeta]
    reading: Reading | None
    claims: list[Claim]


# ------------------------------------------------------------------ 4.5 entries


class EntryLookupResponse(_Wire):
    entry_number: str
    columns: list[str]
    rows: list[dict[str, Any]]


# ---------------------------------------------------------------------- 4.6 PBC


class PbcRequestBody(_Strict):
    lead_id: str = Field(min_length=1, max_length=128)
    transaction_id: str = Field(min_length=1, max_length=64)

    @field_validator("lead_id")
    @classmethod
    def _lead(cls, value: str) -> str:
        """Allowlisted lead ID."""
        return _safe_id(value, "lead_id")

    @field_validator("transaction_id")
    @classmethod
    def _tx(cls, value: str) -> str:
        """Entry number, never a Line ID."""
        return _entry_number(value)


class PbcUnavailable(_Wire):
    reference: str
    status: Literal["partial", "unavailable", "poor_quality", "download_failed"]
    reason: str


class PbcRequestResponse(_Wire):
    transaction_id: str
    outcome: Literal["fetched", "cached", "no_evidence", "unavailable"]
    units_charged: int
    documents: list[DocMeta]
    unavailable: list[PbcUnavailable]
    usage: dict[str, Any] | None
    usage_fetched_at: str | None
    lead: LeadDetail


# ---------------------------------------------------------------- 4.7 doc views


class ParagraphBlock(_Wire):
    type: Literal["p"]
    text: str


class RowBlock(_Wire):
    type: Literal["row"]
    cells: list[str]


class TableDocView(_Wire):
    kind: Literal["table"]
    meta: list[tuple[str, str]]
    columns: list[str]
    rows: list[list[str]]
    truncated: bool


class TextDocView(_Wire):
    kind: Literal["text"]
    blocks: list[Annotated[ParagraphBlock | RowBlock, Field(discriminator="type")]]


class ImageDocView(_Wire):
    kind: Literal["image"]
    pages: list[str]
    text: str | None


class DocViewResponse(DocMeta):
    view: Annotated[TableDocView | TextDocView | ImageDocView, Field(discriminator="kind")]


# ------------------------------------------------------------------ 4.8 reading


class ReadingRequestBody(_Strict):
    force: bool = False


# -------------------------------------------------------------- 4.9 accusations


class AccusationDraft(_Strict):
    name: str = Field(min_length=2, max_length=120)
    employee_id: str = Field(min_length=1, max_length=64)
    transaction_ids: list[str] = Field(min_length=1, max_length=100)
    document_ids: list[str] = Field(min_length=1, max_length=20)
    reasoning: str = Field(min_length=50, max_length=4000)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        """Trimmed name, at least 2 characters."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("name must be at least 2 characters.")
        return cleaned

    @field_validator("employee_id")
    @classmethod
    def _emp(cls, value: str) -> str:
        """Allowlisted employee number or person ID."""
        return _safe_id(value, "employee_id")

    @field_validator("transaction_ids")
    @classmethod
    def _txs(cls, value: list[str]) -> list[str]:
        """Entry numbers only, de-duplicated in order."""
        return list(dict.fromkeys(_entry_number(v) for v in value))

    @field_validator("document_ids")
    @classmethod
    def _docs(cls, value: list[str]) -> list[str]:
        """Allowlisted document IDs, de-duplicated in order."""
        return list(dict.fromkeys(_safe_id(v, "document_id") for v in value))

    @field_validator("reasoning")
    @classmethod
    def _reasoning(cls, value: str) -> str:
        """Plain-text reasoning, 50..4000 characters after trimming."""
        cleaned = value.strip()
        if len(cleaned) < 50:
            raise ValueError("reasoning must be at least 50 characters.")
        return cleaned


class Start2faRequest(_Strict):
    operator_passphrase: str = Field(min_length=1, max_length=256)
    drafts: list[AccusationDraft] = Field(min_length=1, max_length=10)


class Start2faResponse(_Wire):
    request_id: str
    channel: Literal["sms", "sandbox"]
    destination_hint: str
    expires_at: str
    drafts: list[AccusationDraft]


class ConfirmRequest(_Strict):
    request_id: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=32)

    @field_validator("request_id")
    @classmethod
    def _req(cls, value: str) -> str:
        """Allowlisted request ID."""
        return _safe_id(value, "request_id")

    @field_validator("code")
    @classmethod
    def _code(cls, value: str) -> str:
        """OTP: 4..12 alphanumerics."""
        cleaned = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9]{4,12}", cleaned):
            raise ValueError("Invalid verification code format.")
        return cleaned


class Receipt(_Wire):
    index: int
    name: str
    employee_id: str
    outcome: Literal["correct", "wrong", "recorded", "rejected", "delivery_unknown", "not_sent"]
    accusation_id: str | None
    entries_matched: int | None
    entries_cited: int | None
    message: str


class ConfirmResponse(_Wire):
    verified: bool
    receipts: list[Receipt]


class AccusationsResponse(_Wire):
    claims: list[Claim]
    fetched_at: str
