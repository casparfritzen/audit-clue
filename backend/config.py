"""Central configuration for the Audit Clue FastAPI backend (CONTRACT.md section 4).

Overview:
    One module holds every backend path, limit, model name and env-driven flag, so the route
    and helper modules carry no magic numbers. Model names and the PBC cache root come from
    `pbc_ai/config.py` (the project-wide source); this module only adds backend-only values.

Use cases:
    - Routes read `allow_main_case_pbc()` / `allow_submit_accusation()` at request time, so an
      operator flips the Final locks with an env change and a restart, never from the browser.
    - Tests monkeypatch `RAW_DATA_DIR`, `PBC_CACHE_ROOT` or the flag readers to isolate state.
"""

from __future__ import annotations

import os
from pathlib import Path

from pbc_ai.config import GEMINI_PRIMARY_MODEL
from pbc_ai.config import PBC_CACHE_ROOT as _PBC_CACHE_ROOT

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DATA_DIR = PROJECT_ROOT / "raw_data"
PBC_CACHE_ROOT = Path(_PBC_CACHE_ROOT)
ENV_PATH = Path(os.environ.get("AUDIT_CLUE_ENV_PATH") or PROJECT_ROOT / ".env")

ALLOWED_DATASETS: tuple[str, ...] = ("practice", "final")
LEDGER_FILENAMES: tuple[str, ...] = ("ledger.csv.gz", "ledger.csv")

# Uploaded cases (backend/cases.py): an auditor's ledger and records, scanned like a dataset.
# A case is stored under RAW_DATA_DIR/<case id>/ and is served by the read-only dataset routes.
CASE_ID_PATTERN = r"case-[0-9a-f]{16}"
CASE_UPLOAD_MAX_FILE_BYTES = 64 * 1024 * 1024
CASE_UPLOAD_MAX_TOTAL_BYTES = 256 * 1024 * 1024
CASE_UPLOAD_MAX_FILES = 200
CASE_RECORD_EXTENSIONS: tuple[str, ...] = (".csv", ".html", ".htm", ".pdf", ".txt", ".eml", ".png", ".jpg", ".jpeg")

# HTTP hardening
MAX_REQUEST_BODY_BYTES = 1_048_576  # 1 MiB cap for JSON API payloads
CORS_ALLOWED_ORIGINS: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
ERROR_MESSAGE_MAX_CHARS = 240

# Cortea read cache (usage + standing claims); keeps GET /leads and /overview off the rate limit.
CORTEA_READ_TTL_SECONDS = 10.0

# Allow a cold ClickHouse connection to come up before falling back to the case database.
CLICKHOUSE_CONNECT_TIMEOUT_S = 15
CLICKHOUSE_QUERY_TIMEOUT_S = 10

# Safe document views (section 4.7)
DOC_TABLE_MAX_ROWS = 500
DOC_TEXT_MAX_BLOCKS = 2_000
PDF_MAX_PAGES = 20
PDF_RENDER_SCALE = 1.6
READINGS_SUBDIR = "readings"
RENDERED_SUBDIR = "rendered"

# Reading (section 4.8)
READING_MODEL = GEMINI_PRIMARY_MODEL

# Accusation sign-off (section 4.9)
MAX_DRAFTS_PER_BATCH = 10
TWO_FA_TTL_SECONDS = 300

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _env_flag(name: str, default: bool = False) -> bool:
    """Read a boolean env flag; unset means `default`."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


def load_env_file() -> None:
    """Load the project `.env` once without overriding variables already set in the process."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    if ENV_PATH.is_file():
        load_dotenv(ENV_PATH, override=False)


def allow_main_case_pbc() -> bool:
    """`ALLOW_MAIN_CASE_PBC` (default false): unlocks live metered Final PBC pulls."""
    return _env_flag("ALLOW_MAIN_CASE_PBC", False)


def allow_submit_accusation() -> bool:
    """`ALLOW_SUBMIT_ACCUSATION` (default false): unlocks Final accusation submission."""
    return _env_flag("ALLOW_SUBMIT_ACCUSATION", False)


def api_docs_enabled() -> bool:
    """`AUDIT_CLUE_ENABLE_API_DOCS` (default false): exposes /api/docs and /api/openapi.json."""
    return _env_flag("AUDIT_CLUE_ENABLE_API_DOCS", False)


def cortea_token_configured() -> bool:
    """True when a Cortea bearer token is present. The value itself is never read out."""
    return bool(os.environ.get("CORTEA_API_TOKEN", "").strip())


def reading_live_enabled() -> bool:
    """Allow live evidence reads only with explicit repo Vertex configuration."""
    from evals.repo_vertex import repo_vertex_configured

    return repo_vertex_configured() and _env_flag("READING_LIVE_GEMINI", True)


def operator_passphrase() -> str:
    """Factor 1 passphrase (`OPERATOR_PASSPHRASE`). Empty means sign-off is refused."""
    return os.environ.get("OPERATOR_PASSPHRASE", "")
