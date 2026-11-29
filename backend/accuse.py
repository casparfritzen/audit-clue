"""Batched two-factor accusation sign-off (CONTRACT.md section 4.9).

Overview:
    Factor 1 is the operator passphrase (`OPERATOR_PASSPHRASE`, constant-time compare).
    Factor 2 is a Vonage Verify OTP sent to the server-enrolled `VONAGE_TO_NUMBER` through one
    singleton `VonageGuard`; without Vonage credentials the guard runs its sandbox, and the
    sandbox code goes to server stderr only, never into an HTTP response.
    `start-2fa` validates every draft (canonical staff row, Entry numbers in the ledger, held
    document IDs, no duplicate standing claim) and freezes the batch in memory under its
    `request_id`. `confirm` submits exactly that frozen batch, one draft at a time. Final
    submission stays locked unless `ALLOW_SUBMIT_ACCUSATION=true`.

Use cases:
    - Sign-off modal: passphrase -> OTP -> per-draft receipts from Cortea's own answers.
    - A lost answer stops the batch: later drafts are `not_sent` until claims are reconciled.
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from backend import config, cortea, held, ledger
from backend.security import ApiError, sanitize_error_message

logger = logging.getLogger(__name__)


@dataclass
class FrozenBatch:
    """A validated batch waiting for its OTP."""

    dataset: str
    drafts: list[dict[str, Any]]
    expires_at: float
    vonage_request_id: str


_GUARD: Any = None
_BATCHES: dict[str, FrozenBatch] = {}
_LOCK = threading.Lock()


def reset() -> None:
    """Drop the guard singleton and all frozen batches (used by tests)."""
    global _GUARD
    with _LOCK:
        _GUARD = None
        _BATCHES.clear()


def get_guard() -> Any:
    """Singleton `VonageGuard` so sandbox sessions survive between start and confirm."""
    global _GUARD
    with _LOCK:
        if _GUARD is None:
            from pbc_ai.vonage_guard import VonageGuard

            _GUARD = VonageGuard(ttl_seconds=config.TWO_FA_TTL_SECONDS)
        return _GUARD


def check_passphrase(supplied: str) -> None:
    """401 `bad_passphrase` unless the passphrase matches the server's configured one."""
    expected = config.operator_passphrase()
    if not expected:
        raise ApiError(401, "bad_passphrase", "OPERATOR_PASSPHRASE is not configured on this server; sign-off is refused.")
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        raise ApiError(401, "bad_passphrase", "Passphrase rejected. No code was sent.")


def _staff_rows(dataset: str) -> list[dict[str, str]]:
    """Staff directory rows for a dataset."""
    from forensics.records_parser import load_records

    return list(load_records(dataset).get("staff") or [])


def validate_drafts(dataset: str, drafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per-draft semantic errors as `{index, field, message}` (empty list means valid)."""
    errors: list[dict[str, Any]] = []
    staff = _staff_rows(dataset)
    cited = [tx for d in drafts for tx in d["transaction_ids"]]
    in_ledger = ledger.existing_entries(dataset, cited)
    claims, _ = cortea.fetch_claims(dataset)
    standing = {c["employee_id"]: c["accusation_id"] for c in claims or [] if c.get("status") != "withdrawn" and c.get("employee_id")}
    seen_people: set[str] = set()

    for index, draft in enumerate(drafts):
        def fail(field: str, message: str, _i: int = index) -> None:
            errors.append({"index": _i, "field": field, "message": message})

        emp = draft["employee_id"]
        matches = [r for r in staff if str(r.get("Employee no") or "").strip() == emp or str(r.get("Person ID") or "").strip() == emp]
        if len(matches) != 1:
            fail("employee_id", f"{emp} matches {len(matches)} rows in records/company/staff-directory.csv (needs exactly 1).")
        elif str(matches[0].get("Name") or "").strip() != draft["name"]:
            fail("name", f"Does not match the staff-directory name \"{matches[0].get('Name')}\".")
        canonical = str(matches[0].get("Employee no") or emp) if len(matches) == 1 else emp
        if canonical in seen_people:
            fail("employee_id", "The same person appears twice in this batch.")
        seen_people.add(canonical)

        missing = [tx for tx in draft["transaction_ids"] if tx not in in_ledger]
        if missing:
            fail("transaction_ids", f"Not in the ledger: {', '.join(missing[:5])}.")
        not_held = [d for d in draft["document_ids"] if not held.is_held_document(dataset, d)]
        if not_held:
            fail("document_ids", f"Not held Cortea documents: {', '.join(not_held[:5])}.")

        if claims is None:
            if dataset == "final":
                fail("employee_id", "Standing claims are unavailable, so a duplicate Final claim cannot be ruled out.")
        elif canonical in standing or emp in standing:
            fail("employee_id", f"Duplicate of standing claim {standing.get(canonical) or standing.get(emp)}.")
    return errors


def _destination_hint(mode: str) -> str:
    """Masked destination: last 4 digits of the enrolled number, or the sandbox note."""
    if mode != "live":
        return "Sandbox: code written to the server log"
    digits = "".join(ch for ch in os.environ.get("VONAGE_TO_NUMBER", "") if ch.isdigit())
    return f"SMS to ***{digits[-4:]}" if digits else "SMS to the enrolled number"


def start_2fa(dataset: str, passphrase: str, drafts: list[dict[str, Any]]) -> dict[str, Any]:
    """Check factor 1, validate and freeze the batch, send one OTP."""
    check_passphrase(passphrase)
    if dataset == "final" and not config.allow_submit_accusation():
        raise ApiError(403, "accusation_locked", "Final accusations are locked (ALLOW_SUBMIT_ACCUSATION=false).")
    errors = validate_drafts(dataset, drafts)
    if errors:
        raise DraftErrors(errors)

    started = get_guard().start_2fa(None)
    vonage_id = str(started.get("request_id") or "")
    if not vonage_id or started.get("status") == "error":
        raise ApiError(502, "otp_send_failed", str(started.get("hint") or "Vonage did not start a verification."))
    mode = "live" if started.get("mode") == "live" else "sandbox"
    if mode == "sandbox" and started.get("sandbox_code"):
        # CONTRACT 4.9: sandbox OTP goes to server stderr only, never to the browser.
        print(f"[audit-clue sandbox 2FA] request {vonage_id[:12]} code {started['sandbox_code']}", file=sys.stderr, flush=True)

    request_id = f"req_{secrets.token_hex(12)}"
    expires = time.time() + config.TWO_FA_TTL_SECONDS
    with _LOCK:
        now = time.time()
        for key in [k for k, b in _BATCHES.items() if b.expires_at < now]:
            _BATCHES.pop(key, None)
        _BATCHES[request_id] = FrozenBatch(dataset=dataset, drafts=[dict(d) for d in drafts], expires_at=expires, vonage_request_id=vonage_id)
    return {
        "request_id": request_id,
        "channel": "sms" if mode == "live" else "sandbox",
        "destination_hint": _destination_hint(mode),
        "expires_at": datetime.fromtimestamp(expires, tz=timezone.utc).isoformat(),
        "drafts": drafts,
    }


class DraftErrors(Exception):
    """422 with the contract `{ errors: [...] }` body."""

    def __init__(self, errors: list[dict[str, Any]]) -> None:
        """Store per-draft errors."""
        super().__init__("draft_errors")
        self.errors = errors


def _receipt(index: int, draft: dict[str, Any], outcome: str, message: str, answer: dict[str, Any] | None = None) -> dict[str, Any]:
    """Contract receipt for one draft."""
    answer = answer or {}
    matched = answer.get("entries_matched")
    cited = answer.get("entries_cited")
    return {
        "index": index,
        "name": draft["name"],
        "employee_id": draft["employee_id"],
        "outcome": outcome,
        "accusation_id": str(answer["accusation_id"]) if answer.get("accusation_id") else None,
        "entries_matched": matched if isinstance(matched, int) else None,
        "entries_cited": cited if isinstance(cited, int) else None,
        "message": sanitize_error_message(message),
    }


def _submit_one(dataset: str, client: Any, index: int, draft: dict[str, Any]) -> dict[str, Any]:
    """Send one draft to Cortea and map the answer (or failure) to a receipt."""
    from pbc_ai.cortea_client import CorteaAPIError, CorteaError, CorteaSafetyLockError

    try:
        answer = client.submit_accusation(draft, confirm_submit=True)
    except CorteaSafetyLockError as exc:
        return _receipt(index, draft, "not_sent", f"Blocked by a safety lock: {exc}")
    except (CorteaAPIError, ValueError) as exc:
        message = exc.message if isinstance(exc, CorteaAPIError) else str(exc)
        return _receipt(index, draft, "rejected", f"Cortea rejected the accusation: {message}")
    except CorteaError as exc:
        logger.warning("Accusation delivery unknown for draft %d: %s", index, type(exc).__name__)
        return _receipt(index, draft, "delivery_unknown", "Cortea did not answer. Reconcile standing claims before any resend.")
    correct = answer.get("correct")
    if dataset == "final" or correct is None:
        outcome = "recorded"
    else:
        outcome = "correct" if correct is True else "wrong"
    return _receipt(index, draft, outcome, str(answer.get("message") or outcome), answer)


def confirm(dataset: str, request_id: str, code: str) -> dict[str, Any]:
    """Verify the OTP for a frozen batch and submit it."""
    with _LOCK:
        batch = _BATCHES.get(request_id)
    if batch is None or batch.dataset != dataset:
        raise ApiError(404, "unknown_request", "Unknown sign-off request. Start a new sign-off.")
    if time.time() > batch.expires_at:
        with _LOCK:
            _BATCHES.pop(request_id, None)
        raise ApiError(410, "request_expired", "The code expired. Start a new sign-off.")

    verdict = get_guard().verify_2fa(batch.vonage_request_id, code)
    if not verdict.get("verified"):
        return {
            "verified": False,
            "receipts": [_receipt(i, d, "not_sent", "Code not verified. Nothing was sent to Cortea.") for i, d in enumerate(batch.drafts)],
        }
    with _LOCK:
        if _BATCHES.pop(request_id, None) is None:
            raise ApiError(409, "request_already_used", "This sign-off was already submitted.")

    if dataset == "final" and not config.allow_submit_accusation():
        message = "Final accusations are locked (ALLOW_SUBMIT_ACCUSATION=false). Nothing was sent."
        return {"verified": True, "receipts": [_receipt(i, d, "not_sent", message) for i, d in enumerate(batch.drafts)]}
    if not config.cortea_token_configured():
        message = "CORTEA_API_TOKEN is not configured. Nothing was sent."
        return {"verified": True, "receipts": [_receipt(i, d, "not_sent", message) for i, d in enumerate(batch.drafts)]}

    client = cortea.get_client(dataset)
    receipts: list[dict[str, Any]] = []
    halted = False
    for index, draft in enumerate(batch.drafts):
        if halted:
            receipts.append(_receipt(index, draft, "not_sent", "Not sent: an earlier draft's delivery is unknown. Reconcile standing claims first."))
            continue
        receipt = _submit_one(dataset, client, index, draft)
        halted = receipt["outcome"] == "delivery_unknown"
        receipts.append(receipt)
    cortea.invalidate(dataset)
    return {"verified": True, "receipts": receipts}
