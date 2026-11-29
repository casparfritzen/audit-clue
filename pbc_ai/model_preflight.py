"""Resolve configured Gemini credentials and verify the primary model before evidence work."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from google.genai import types

from pbc_ai.config import GEMINI_PREFLIGHT_MAX_OUTPUT_TOKENS, GEMINI_THINKING_BUDGET, PROJECT_ROOT


class ModelPreflightError(RuntimeError):
    """The configured primary model could not be used before investigation."""


def configured_gemini_key(*, api_key: str | None = None, load_env: bool = True) -> str:
    """Read an explicit key, a key file, a dotenv file or the process environment."""
    if api_key is not None:
        return api_key.strip()
    if load_env and (key_file := os.environ.get("GEMINI_API_KEY_FILE", "").strip()):
        try:
            key = Path(key_file).expanduser().read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise ModelPreflightError("GEMINI_API_KEY_FILE could not be read.") from None
        if not key:
            raise ModelPreflightError("GEMINI_API_KEY_FILE is empty.")
        return key

    env_path = os.environ.get("AUDIT_CLUE_ENV_PATH", "").strip() if load_env else ""
    environment_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not env_path and environment_key:
        return environment_key
    if load_env and (env_path or (PROJECT_ROOT / ".env").is_file()):
        from dotenv import dotenv_values

        file = Path(env_path).expanduser() if env_path else PROJECT_ROOT / ".env"
        if not file.is_file():
            raise ModelPreflightError("AUDIT_CLUE_ENV_PATH does not point to a readable environment file.")
        try:
            values = dotenv_values(file)
        except (OSError, UnicodeError):
            raise ModelPreflightError("The Gemini environment file could not be read.") from None
        value = (values.get("GEMINI_API_KEY") or values.get("GOOGLE_API_KEY") or "").strip()
        if value:
            return value
        if env_path:
            raise ModelPreflightError("The configured environment file contains no Gemini API key.")

    return environment_key


def preflight_primary_model(client: Any, model: str) -> None:
    """Require one text token from the configured primary model, without a fallback."""
    try:
        response = client.models.generate_content(
            model=model,
            contents="Reply with just the digit 1.",
            config=types.GenerateContentConfig(
                # The event models count internal thinking against this cap.
                max_output_tokens=GEMINI_PREFLIGHT_MAX_OUTPUT_TOKENS,
                thinking_config=types.ThinkingConfig(thinking_budget=GEMINI_THINKING_BUDGET),
            ),
        )
        text = (getattr(response, "text", "") or "").strip()
    except Exception as exc:
        code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        reason = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
        raise ModelPreflightError(f"Primary Gemini model {model} failed its one-token preflight ({reason}).") from None
    if text != "1":
        raise ModelPreflightError(f"Primary Gemini model {model} did not return the requested one-token answer.")
    print(f"[model] Primary Gemini model ready: {model}", file=sys.stderr)
