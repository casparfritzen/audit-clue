"""Vonage Verify v2 'Senior Partner Sign-Off' 2FA guard with cryptographic sandbox fallback."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .cortea_client import _maybe_load_dotenv

DEFAULT_VONAGE_BASE_URL = "https://api.nexmo.com"
_PHONE_STRIP_RE = re.compile(r"[\s+\-().]+")


def _normalize_phone(value: str | None) -> str | None:
    if not value:
        return None
    stripped = _PHONE_STRIP_RE.sub("", value.strip())
    if stripped.isdigit() and 8 <= len(stripped) <= 15:
        return stripped
    return None


@dataclass
class _SandboxSession:
    salt: bytes
    code_hash: bytes
    expires_at: float
    attempts: int = 0
    used: bool = False


class VonageGuard:
    """Two-factor sign-off guard using Vonage Verify v2 or local cryptographic OTP fallback."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        brand_name: str | None = None,
        default_to: str | None = None,
        base_url: str = DEFAULT_VONAGE_BASE_URL,
        ttl_seconds: int = 300,
        max_attempts: int = 5,
        timeout: float = 15.0,
        fallback_on_error: bool = True,
        client: httpx.Client | None = None,
        clock_fn: Callable[[], float] | None = None,
        load_env: bool = True,
    ) -> None:
        if load_env:
            _maybe_load_dotenv()

        self._api_key = (api_key if api_key is not None else os.environ.get("VONAGE_API_KEY", "")).strip()
        self._api_secret = (
            api_secret if api_secret is not None else os.environ.get("VONAGE_API_SECRET", "")
        ).strip()
        self.brand_name = (
            brand_name or os.environ.get("VONAGE_BRAND_NAME", "AuditClue")
        ).strip() or "AuditClue"
        self.default_to = (default_to if default_to is not None else os.environ.get("VONAGE_TO_NUMBER", "")).strip()
        self.base_url = base_url.rstrip("/")
        self.ttl_seconds = max(30, int(ttl_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self.fallback_on_error = bool(fallback_on_error)
        self._clock = clock_fn or time.monotonic

        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout)
        self._lock = threading.Lock()
        self._sandbox_sessions: dict[str, _SandboxSession] = {}
        self._live_sessions: set[str] = set()

    def __repr__(self) -> str:
        configured = bool(self._api_key and self._api_secret)
        return f"VonageGuard(brand_name={self.brand_name!r}, live_configured={configured!r})"

    def __enter__(self) -> VonageGuard:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _has_live_creds(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _start_sandbox_session(self, label: str, *, fallback_reason: str | None = None) -> dict[str, Any]:
        request_id = f"sbx-{secrets.token_hex(12)}"
        code = f"{secrets.randbelow(1_000_000):06d}"
        salt = secrets.token_bytes(16)
        code_hash = hashlib.sha256(salt + code.encode("utf-8")).digest()
        session = _SandboxSession(
            salt=salt,
            code_hash=code_hash,
            expires_at=self._clock() + self.ttl_seconds,
        )
        with self._lock:
            self._sandbox_sessions[request_id] = session

        hint = f"Sandbox Senior Partner OTP ({label}): {code}"
        if fallback_reason:
            hint = f"{hint} [{fallback_reason}]"
        return {
            "request_id": request_id,
            "mode": "sandbox",
            "status": "pending",
            "hint": hint,
            "sandbox_code": code,
        }

    def start_2fa(self, phone_or_label: str | None = None) -> dict[str, Any]:
        """Initiate a Senior Partner Sign-Off 2FA challenge via Vonage Verify v2 or sandbox OTP."""
        label = (phone_or_label or "").strip() or "Senior Partner"
        phone = _normalize_phone(phone_or_label) or _normalize_phone(self.default_to)

        if self._has_live_creds() and phone:
            payload = {
                "brand": self.brand_name,
                "workflow": [{"channel": "sms", "to": phone}],
            }
            try:
                response = self._client.post(
                    f"{self.base_url}/v2/verify",
                    json=payload,
                    auth=(self._api_key, self._api_secret),
                )
                if 200 <= response.status_code < 300:
                    data = response.json() if response.content else {}
                    request_id = str(data.get("request_id") or "").strip()
                    if request_id:
                        with self._lock:
                            self._live_sessions.add(request_id)
                        return {
                            "request_id": request_id,
                            "mode": "live",
                            "status": "pending",
                            "hint": f"Verification code sent via Vonage Verify v2 SMS to ***{phone[-4:]}",
                        }
                if not self.fallback_on_error:
                    return {
                        "request_id": "",
                        "mode": "live",
                        "status": "error",
                        "hint": f"Vonage Verify v2 returned HTTP {response.status_code}",
                    }
                return self._start_sandbox_session(
                    label,
                    fallback_reason=f"vonage HTTP {response.status_code}",
                )
            except (httpx.HTTPError, ValueError) as exc:
                if not self.fallback_on_error:
                    raise
                return self._start_sandbox_session(
                    label,
                    fallback_reason=f"vonage fallback ({type(exc).__name__})",
                )

        return self._start_sandbox_session(label)

    def verify_2fa(self, request_id: str, code: str) -> dict[str, Any]:
        """Verify a 2FA code against Vonage Verify v2 or the local sandbox OTP store."""
        clean_req = str(request_id or "").strip()
        clean_code = str(code or "").strip()
        if not clean_req or not clean_code:
            mode = "live" if self._has_live_creds() and not clean_req.startswith("sbx-") else "sandbox"
            return {"verified": False, "mode": mode, "status": "invalid_input"}

        with self._lock:
            is_known_live = clean_req in self._live_sessions
            is_sandbox = clean_req in self._sandbox_sessions

        if is_known_live or (not is_sandbox and self._has_live_creds() and not clean_req.startswith("sbx-")):
            try:
                response = self._client.post(
                    f"{self.base_url}/v2/verify/{clean_req}",
                    json={"code": clean_code},
                    auth=(self._api_key, self._api_secret),
                )
                if 200 <= response.status_code < 300:
                    data = response.json() if response.content else {}
                    status = str(data.get("status") or "completed").lower()
                    verified = status in {"completed", "verified", "ok"}
                    if verified:
                        with self._lock:
                            self._live_sessions.discard(clean_req)
                    return {
                        "verified": verified,
                        "mode": "live",
                        "status": "verified" if verified else status,
                    }
                return {"verified": False, "mode": "live", "status": "invalid"}
            except (httpx.HTTPError, ValueError):
                return {"verified": False, "mode": "live", "status": "error"}

        with self._lock:
            session = self._sandbox_sessions.get(clean_req)
            if session is None:
                return {"verified": False, "mode": "sandbox", "status": "not_found"}
            if session.used:
                return {"verified": False, "mode": "sandbox", "status": "already_used"}
            if self._clock() > session.expires_at:
                return {"verified": False, "mode": "sandbox", "status": "expired"}
            if session.attempts >= self.max_attempts:
                return {"verified": False, "mode": "sandbox", "status": "locked"}

            session.attempts += 1
            candidate_hash = hashlib.sha256(session.salt + clean_code.encode("utf-8")).digest()
            if hmac.compare_digest(candidate_hash, session.code_hash):
                session.used = True
                return {"verified": True, "mode": "sandbox", "status": "verified"}
            return {"verified": False, "mode": "sandbox", "status": "invalid"}
