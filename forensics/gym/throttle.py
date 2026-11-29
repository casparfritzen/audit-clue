"""Space Gemini requests across all Gym worker processes on this machine."""

from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from forensics.gym.config import SUITE_GEMINI_COOLDOWN_SECONDS, SUITE_GEMINI_RPM


@contextlib.contextmanager
def throttled_gemini():
    """Rate-limit the SDK transport while leaving Practice retry and fallback in control."""
    from google.genai.models import Models

    original = Models.generate_content
    lock_path = Path(tempfile.gettempdir()) / f"audit-clue-gemini-{os.getuid()}.lock"

    def update(timestamp, advance):
        """Atomically reserve a start slot or move the shared cooldown forward."""
        with lock_path.open("a+", encoding="ascii") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.seek(0)
            previous = float(handle.read() or 0)
            now = time.time()
            if advance and previous > now:
                return previous - now
            next_slot = now + 60 / SUITE_GEMINI_RPM if advance else max(previous, timestamp)
            handle.seek(0)
            handle.truncate()
            handle.write(str(next_slot))
            handle.flush()
            return 0

    def generate(model_api, *args, **kwargs):
        """Delay requests globally, then defer retry policy to the caller."""
        while delay := update(0, True):
            time.sleep(delay)
        try:
            return original(model_api, *args, **kwargs)
        except Exception as exc:
            if (getattr(exc, "code", None) or getattr(exc, "status_code", None)) in (429, 503):
                update(time.time() + SUITE_GEMINI_COOLDOWN_SECONDS, False)
            raise

    with patch.object(Models, "generate_content", generate):
        yield
