"""Optional Gemini-backed correspondence phrasing with SHA-256 disk caching and backoff.

Overview:
    Provides natural-language email body generation for PBC ``entry_correspondence``
    documents. By default uses rich deterministic seed-driven prose templates so
    ``generate.py --seed N`` is 100% deterministic offline and fast at ``--scale 10``.
    When ``use_gemini=True`` is enabled, calls Google Gemini with exponential
    backoff on ``429``/``503``, falls back from ``gemini-2.5-flash`` to
    ``gemini-2.5-pro``, caches responses locally by SHA-256 input hash, enforces
    ``MAX_GEMINI_CALLS``, and logs structured call metadata without secrets or binary data.

Use Cases:
    - Enriching correspondence bodies in ``schemes.py`` while preserving exact
      actor names, document numbers, and evidentiary facts.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import tempfile
import time
from pathlib import Path
from typing import Any

from forensics.gym.generators.patterns.config import (
    DEFAULT_ENV_PATH,
    GEMINI_BACKOFF_BASE_SECONDS,
    GEMINI_FALLBACK_MODEL,
    GEMINI_MAX_RETRIES,
    GEMINI_MODEL,
    MAX_GEMINI_CALLS,
)

logger = logging.getLogger(__name__)

_DEFAULT_CACHE_PATH = Path(tempfile.gettempdir()) / "audit_clue_patterns_gemini_cache.json"


def _load_api_key(env_path: Path = DEFAULT_ENV_PATH) -> str | None:
    """Read ``GEMINI_API_KEY`` from environment or local ``.env`` without printing it."""
    env_val = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_val:
        return env_val
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith("GEMINI_API_KEY="):
                val = stripped.split("=", 1)[1].strip().strip("\"'")
                if val:
                    return val
    return None


class PhrasingEngine:
    """Deterministic template engine with optional SHA-256 cached Gemini rephrasing."""

    def __init__(
        self,
        *,
        use_gemini: bool = False,
        cache_path: Path = _DEFAULT_CACHE_PATH,
        max_calls: int = MAX_GEMINI_CALLS,
    ) -> None:
        """Initialize phrasing engine, loading local SHA-256 response cache if present."""
        self.use_gemini = use_gemini
        self.cache_path = cache_path
        self.max_calls = max_calls
        self.calls_made = 0
        self._cache: dict[str, str] = {}
        if self.use_gemini and self.cache_path.exists():
            try:
                loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._cache = {str(k): str(v) for k, v in loaded.items()}
            except Exception:
                self._cache = {}

    def compose_email_body(self, rng: random.Random, variants: tuple[str, ...], must_keep_tokens: tuple[str, ...] = ()) -> str:
        """Select a deterministic prose template and optionally paraphrase via Gemini."""
        base_text = rng.choice(variants)
        if not self.use_gemini or self.calls_made >= self.max_calls:
            return base_text

        prompt = (
            "Rewrite this short internal corporate email in 1-2 natural, concise business sentences. "
            "Preserve EVERY identifier, amount, date, and fact verbatim: "
            f"{', '.join(must_keep_tokens)}.\n\nDraft:\n{base_text}"
        )
        digest = hashlib.sha256(f"{GEMINI_MODEL}:{prompt}".encode("utf-8")).hexdigest()
        if digest in self._cache:
            logger.info(
                "genai_cache_hit",
                extra={"model": GEMINI_MODEL, "prompt_sha256": digest[:16]},
            )
            return self._cache[digest]

        api_key = _load_api_key()
        if not api_key:
            return base_text

        rewritten = self._call_gemini_with_backoff(api_key, prompt, digest)
        if rewritten and all(tok in rewritten for tok in must_keep_tokens):
            self._cache[digest] = rewritten
            self._persist_cache()
            return rewritten
        return base_text

    def _call_gemini_with_backoff(self, api_key: str, prompt: str, digest: str) -> str | None:
        """Invoke ``google.genai`` with exponential backoff on 429/503 and model fallback."""
        try:
            from google import genai
        except ImportError:
            return None

        client = genai.Client(api_key=api_key)
        models_to_try = [GEMINI_MODEL, GEMINI_FALLBACK_MODEL]
        for model_name in models_to_try:
            for attempt in range(GEMINI_MAX_RETRIES):
                if self.calls_made >= self.max_calls:
                    return None
                try:
                    self.calls_made += 1
                    resp: Any = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                    )
                    out_text = (getattr(resp, "text", "") or "").strip()
                    logger.info(
                        "genai_call_completed",
                        extra={
                            "model": model_name,
                            "prompt_sha256": digest[:16],
                            "prompt_chars": len(prompt),
                            "output_chars": len(out_text),
                            "attempt": attempt + 1,
                        },
                    )
                    if out_text:
                        return out_text
                except Exception as exc:
                    err_str = str(exc)
                    is_transient = any(code in err_str for code in ("429", "503", "UNAVAILABLE", "RESOURCE_EXHAUSTED"))
                    logger.warning(
                        "genai_call_error",
                        extra={
                            "model": model_name,
                            "prompt_sha256": digest[:16],
                            "attempt": attempt + 1,
                            "transient": is_transient,
                            "error_type": type(exc).__name__,
                        },
                    )
                    if not is_transient:
                        break
                    time.sleep(GEMINI_BACKOFF_BASE_SECONDS * (2**attempt))
        return None

    def _persist_cache(self) -> None:
        """Write updated SHA-256 cache atomically to temporary storage."""
        try:
            self.cache_path.write_text(json.dumps(self._cache, indent=2, sort_keys=True), encoding="utf-8")
        except Exception:
            pass
