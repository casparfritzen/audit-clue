"""Dispatch a frozen Final batch only after the private War-Room stores live SMS proof."""

from __future__ import annotations

import os
import re
import time
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend import accuse, config, cortea
from backend.schemas import AccusationDraft, ConfirmResponse
from backend.security import ApiError
from pbc_ai.cortea_client import CorteaClient

_DATASET = "final"
_CHALLENGE_NAME = "workbench-sms/challenge.json"
_METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
_BUCKET_RE = re.compile(r"[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]")
_PROVIDER_ID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
_MAX_CHALLENGE_BYTES = 512 * 1024 + 4096
_PROOF_WINDOW_MS = 3 * 60 * 1000
_STORAGE_TIMEOUT_S = 6.0
_DISPATCH_TIMEOUT_S = 5.0

router = APIRouter(prefix="/api/datasets/final/accuse/verified-batch", include_in_schema=False)


class PrepareBatch(BaseModel):
    """Only the draft batch can be supplied at preflight."""

    model_config = ConfigDict(extra="forbid")
    drafts: list[AccusationDraft] = Field(min_length=1, max_length=10)


class SubmitBatch(BaseModel):
    """Only the opaque ID may reach dispatch. Drafts must come from private storage."""

    model_config = ConfigDict(extra="forbid")
    challenge_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def _bucket() -> str:
    """Return the one configured state bucket only when real dispatch is enabled."""
    bucket = os.getenv("WORKBENCH_BATCH_SMS_BUCKET", "").strip()
    if (os.getenv("WORKBENCH_BATCH_SUBMIT_ENABLED", "").strip().lower() != "true"
            or not _BUCKET_RE.fullmatch(bucket) or not config.cortea_token_configured()):
        return ""
    return bucket


def _require_enabled() -> str:
    """Fail closed at both write entry points when live dispatch is unavailable."""
    bucket = _bucket()
    if not bucket:
        raise ApiError(403, "accusation_locked", "Live Final sign-off is unavailable.")
    return bucket


def _metadata_token(client: httpx.Client) -> str:
    """Read the runtime service identity's access token without logging it."""
    result = client.get(_METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
    result.raise_for_status()
    token = result.json().get("access_token")
    if not isinstance(token, str) or not token or any(c.isspace() for c in token):
        raise ValueError("Metadata returned no valid access token")
    return token


def _unverified() -> ApiError:
    """Return the same failure for missing, expired, consumed or unrelated proof."""
    return ApiError(409, "batch_not_verified", "There is no active verified SMS code for this batch.")


def _frozen_drafts(state: dict[str, Any], challenge_id: str) -> list[dict[str, Any]]:
    """Validate the server-written proof and require the exact normalized draft packet."""
    verified_at = state.get("verifiedAt")
    expires_at = state.get("expiresAt")
    provider_id = state.get("providerId")
    now_ms = time.time_ns() // 1_000_000
    if (state.get("id") != challenge_id or state.get("purpose") != "batch" or state.get("state") != "verified"
            or not isinstance(provider_id, str) or not _PROVIDER_ID.fullmatch(provider_id)
            or type(verified_at) is not int or type(expires_at) is not int
            or not verified_at <= now_ms < expires_at <= verified_at + _PROOF_WINDOW_MS):
        raise _unverified()
    raw_drafts = state.get("drafts")
    try:
        batch = PrepareBatch.model_validate({"drafts": raw_drafts})
    except ValidationError:
        raise _unverified() from None
    drafts = [draft.model_dump() for draft in batch.drafts]
    if drafts != raw_drafts:
        raise _unverified()
    return drafts


def _take_verified_batch(bucket: str, challenge_id: str) -> tuple[list[dict[str, Any]], int]:
    """Consume the proof with a GCS generation precondition before any accusation write."""
    bucket_path = quote(bucket, safe="")
    object_path = quote(_CHALLENGE_NAME, safe="")
    read_url = f"https://storage.googleapis.com/storage/v1/b/{bucket_path}/o/{object_path}"
    write_url = f"https://storage.googleapis.com/upload/storage/v1/b/{bucket_path}/o"
    try:
        with httpx.Client(timeout=_STORAGE_TIMEOUT_S, follow_redirects=False, trust_env=False) as client:
            headers = {"Authorization": f"Bearer {_metadata_token(client)}"}
            response = client.get(read_url, params={"alt": "media"}, headers=headers)
            if response.status_code == 404:
                raise _unverified()
            response.raise_for_status()
            generation = response.headers.get("x-goog-generation", "")
            if not re.fullmatch(r"[1-9][0-9]{0,39}", generation) or len(response.content) > _MAX_CHALLENGE_BYTES:
                raise ValueError("Invalid challenge object")
            state = response.json()
            if not isinstance(state, dict):
                raise ValueError("Invalid challenge state")
            drafts = _frozen_drafts(state, challenge_id)
            state["state"] = "consumed"
            del state["drafts"]
            consumed = client.post(
                write_url,
                params={"uploadType": "media", "name": _CHALLENGE_NAME, "ifGenerationMatch": generation},
                headers=headers,
                json=state,
            )
            if consumed.status_code == 412:
                raise _unverified()
            consumed.raise_for_status()
    except (httpx.HTTPError, ValueError, AttributeError):
        raise ApiError(503, "batch_proof_unavailable", "Unable to confirm one-time batch approval.") from None
    return drafts, state["expiresAt"]


def _check_drafts(drafts: list[dict[str, Any]]) -> None:
    """Apply the application's Final ledger, held-document and standing-claim rules."""
    cortea.invalidate(_DATASET)
    errors = accuse.validate_drafts(_DATASET, drafts)
    if errors:
        raise accuse.DraftErrors(errors)


@router.get("/status")
def batch_status() -> dict[str, bool]:
    """Let the authenticated War-Room surface report whether live sign-off is available."""
    return {"available": bool(_bucket())}


@router.post("/prepare")
def prepare_batch(body: PrepareBatch) -> dict[str, list[dict[str, Any]]]:
    """Validate and normalize the exact batch before the operator receives an SMS."""
    _require_enabled()
    drafts = [draft.model_dump() for draft in body.drafts]
    _check_drafts(drafts)
    return {"drafts": drafts}


@router.post("/submit", response_model=ConfirmResponse)
def submit_verified_batch(body: SubmitBatch) -> dict[str, Any]:
    """Submit only the claimed, freshly verified batch, and halt on ambiguous delivery."""
    drafts, expires_at = _take_verified_batch(_require_enabled(), body.challenge_id)
    _check_drafts(drafts)
    if time.time_ns() // 1_000_000 >= expires_at:
        raise _unverified()
    receipts: list[dict[str, Any]] = []
    halted = False
    try:
        with CorteaClient(
            dataset=_DATASET,
            cache_root=config.PBC_CACHE_ROOT,
            allow_main_case_pbc=False,
            allow_submit_accusation=True,
            demo_mode=False,
            timeout=_DISPATCH_TIMEOUT_S,
            load_env=False,
        ) as client:
            for index, draft in enumerate(drafts):
                if halted:
                    receipt = accuse._receipt(index, draft, "not_sent", "Reconcile the earlier delivery before resending.")
                else:
                    receipt = accuse._submit_one(_DATASET, client, index, draft)
                    halted = receipt["outcome"] == "delivery_unknown"
                receipts.append(receipt)
    finally:
        cortea.invalidate(_DATASET)
    return {"verified": True, "receipts": receipts}


def main() -> None:
    """Register the private authorization routes before the hosted workbench mounts static files."""
    from backend.main import app
    from evals.cloud_workbench import main as serve_workbench

    app.include_router(router)
    serve_workbench()


if __name__ == "__main__":
    main()
