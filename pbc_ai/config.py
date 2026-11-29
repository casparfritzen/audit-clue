"""Centralized configuration for Audit Clue PBC retrieval, Gemini verification, and Practice scorecard runs.

Overview:
    Consolidates all model names, API endpoints, rate limits, retry/backoff timings,
    hard call/request budgets, safety lock defaults, and filesystem paths in one module
    so `pbc_ai` and `forensics` share a single source of truth.

Use Cases:
    - Enforcing Practice-only budget guardrails (`<= 150` PBC requests, `<= 400` Gemini calls,
      stop accusing at `>= 3` wrong accusations).
    - Routing Gemini calls through a primary model with exponential backoff and `503`
      fallback to alternate supported models.
    - Resolving permanent disk cache and scorecard output paths under `raw_data/`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DATA_DIR = PROJECT_ROOT / "raw_data"
PRACTICE_LEADS_PATH = RAW_DATA_DIR / "practice_leads.json"
PBC_CACHE_ROOT = Path(os.environ.get("AUDIT_CLUE_PBC_CACHE_DIR") or RAW_DATA_DIR / "pbc_cache")
PRACTICE_PBC_CACHE_DIR = PBC_CACHE_ROOT / "practice"
PRACTICE_VERDICTS_CACHE_DIR = PRACTICE_PBC_CACHE_DIR / "verdicts"
PRACTICE_LOOP_STATE_PATH = PRACTICE_PBC_CACHE_DIR / "practice_loop_state.json"
PRACTICE_GEMINI_COUNTER_PATH = PRACTICE_PBC_CACHE_DIR / "gemini_practice_counter.json"
PRACTICE_GENAI_LOG_PATH = PRACTICE_PBC_CACHE_DIR / "genai_audit.jsonl"
REPLAY_EVAL_OUTPUT_PATH = PRACTICE_PBC_CACHE_DIR / "replay_eval_result.json"
SCORECARD_OUTPUT_PATH = RAW_DATA_DIR / "scorecard.json"

CORTEA_BASE_URL = "https://audit-clue.exe.xyz"
CORTEA_MAX_RPM = 60
CORTEA_MAX_CONCURRENT = 4
CORTEA_REQUEST_TIMEOUT_SECONDS = 30.0
CORTEA_MAX_RETRIES = 4

PRACTICE_DATASET = "practice"
PRACTICE_CULPRIT_COUNT = 6
PRACTICE_MAX_PBC_REQUESTS = 150
PRACTICE_MAX_GEMINI_CALLS = 400
PRACTICE_MAX_WRONG_ACCUSATIONS = 3
PRACTICE_MIN_BATCH_SIZE = 1
PRACTICE_MAX_BATCH_SIZE = 3
PRACTICE_MAX_ENTRIES_PER_LEAD = 3

GEMINI_PRIMARY_MODEL = "gemini-4-neon"
GEMINI_FALLBACK_MODEL = "gemini-4-hydrogen"
GEMINI_LAST_FALLBACK_MODEL = "gemini-3.8-flash"
GEMINI_THINKING_BUDGET = 0
GEMINI_PREFLIGHT_MAX_OUTPUT_TOKENS = 96
GEMINI_MAX_RESPONSE_TOKENS = 8192
GEMINI_MAX_RETRIES = 2
GEMINI_HTTP_TIMEOUT_MS = 60_000
GEMINI_BACKOFF_BASE_SECONDS = 1.5
GEMINI_BACKOFF_MAX_SECONDS = 20.0
GEMINI_TEMPERATURE = 0.1

ACCUSE_MIN_PROSECUTOR_CONFIDENCE = 0.78
ACCUSE_MAX_DEFENSE_BENIGN_SCORE = 0.25

PAIR_DIAGNOSTIC_TYPOLOGIES: frozenset[str] = frozenset()

ROUTINE_CLERK_TITLES: tuple[str, ...] = (
    "accounts payable specialist",
    "accounts payable clerk",
    "ap clerk",
    "general ledger accountant",
    "gl accountant",
    "accounts receivable specialist",
    "ar clerk",
    "payroll administrator",
)

# Deterministic accusation gate configuration
GATE_EXPENSE_TYPOLOGIES: frozenset[str] = frozenset(
    {
        "expense_threshold_structuring",
        "expense_structuring",
        "expense_fraud",
        "expense_claim_anomaly",
    }
)
GATE_POLICY_ALLOWANCE_MARKERS: tuple[str, ...] = (
    "daily travel allowance",
    "allowance per travel policy",
    "per travel policy without receipt",
    "no receipt required",
)
GATE_FALSIFIED_RECEIPT_MARKERS: tuple[str, ...] = (
    "forged receipt",
    "altered receipt",
    "fabricated receipt",
    "fake receipt",
    "tampered receipt",
    "duplicate receipt",
    "receipt mismatch",
    "falsified receipt",
)
GATE_RECEIPT_AMOUNT_TOLERANCE: float = 0.05
GATE_ALLOW_CLERK_REASSIGNMENT: bool = False

# Appeal court configuration (Prosecutor clearance review + Defence accusation review)
ENABLE_APPEAL_COURT: bool = False  # off until measured with accept.py (night 29 Nov)
APPEAL_MAX_EXTRA_UNITS_PER_LEAD: int = 1
APPEAL_FREE_TEXT_MAX_CHARS: int = 12_000


def _env_flag(name: str, default: bool) -> bool:
    """Parse a boolean environment override, returning `default` when unset."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


@dataclass(frozen=True)
class PracticeLoopConfig:
    """Immutable configuration snapshot for a Practice investigation & scorecard run."""

    dataset: str = PRACTICE_DATASET
    base_url: str = CORTEA_BASE_URL
    culprit_count: int = PRACTICE_CULPRIT_COUNT
    max_pbc_requests: int = PRACTICE_MAX_PBC_REQUESTS
    max_gemini_calls: int = PRACTICE_MAX_GEMINI_CALLS
    max_wrong_accusations: int = PRACTICE_MAX_WRONG_ACCUSATIONS
    min_batch_size: int = PRACTICE_MIN_BATCH_SIZE
    max_batch_size: int = PRACTICE_MAX_BATCH_SIZE
    max_entries_per_lead: int = PRACTICE_MAX_ENTRIES_PER_LEAD
    cortea_max_rpm: int = CORTEA_MAX_RPM
    cortea_max_concurrent: int = CORTEA_MAX_CONCURRENT
    cortea_timeout_seconds: float = CORTEA_REQUEST_TIMEOUT_SECONDS
    gemini_primary_model: str = GEMINI_PRIMARY_MODEL
    gemini_fallback_model: str = GEMINI_FALLBACK_MODEL
    gemini_max_retries: int = GEMINI_MAX_RETRIES
    gemini_http_timeout_ms: int = GEMINI_HTTP_TIMEOUT_MS
    gemini_backoff_base_seconds: float = GEMINI_BACKOFF_BASE_SECONDS
    gemini_backoff_max_seconds: float = GEMINI_BACKOFF_MAX_SECONDS
    gemini_temperature: float = GEMINI_TEMPERATURE
    accuse_min_confidence: float = ACCUSE_MIN_PROSECUTOR_CONFIDENCE
    accuse_max_benign_score: float = ACCUSE_MAX_DEFENSE_BENIGN_SCORE
    enable_appeal_court: bool = ENABLE_APPEAL_COURT
    leads_path: Path = PRACTICE_LEADS_PATH
    pbc_cache_dir: Path = PRACTICE_PBC_CACHE_DIR
    verdicts_cache_dir: Path = PRACTICE_VERDICTS_CACHE_DIR
    loop_state_path: Path = PRACTICE_LOOP_STATE_PATH
    gemini_counter_path: Path = PRACTICE_GEMINI_COUNTER_PATH
    genai_log_path: Path = PRACTICE_GENAI_LOG_PATH
    scorecard_path: Path = SCORECARD_OUTPUT_PATH


def load_practice_config(
    *,
    max_pbc_requests: int | None = None,
    max_gemini_calls: int | None = None,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    enable_appeal_court: bool | None = None,
) -> PracticeLoopConfig:
    """Build a PracticeLoopConfig clamped to Practice-only safety and budget bounds."""
    env_pbc_cap = int(os.environ.get("PRACTICE_MAX_PBC_REQUESTS", str(PRACTICE_MAX_PBC_REQUESTS)))
    env_gemini_cap = int(os.environ.get("PRACTICE_MAX_GEMINI_CALLS", str(PRACTICE_MAX_GEMINI_CALLS)))
    eff_pbc_cap = min(PRACTICE_MAX_PBC_REQUESTS, max(1, max_pbc_requests or env_pbc_cap))
    eff_gemini_cap = min(PRACTICE_MAX_GEMINI_CALLS, max(1, max_gemini_calls or env_gemini_cap))
    eff_primary = (primary_model or os.environ.get("PRACTICE_GEMINI_MODEL") or GEMINI_PRIMARY_MODEL).strip()
    eff_fallback = (fallback_model or os.environ.get("GEMINI_FALLBACK_MODEL") or GEMINI_FALLBACK_MODEL).strip()
    eff_appeal = (
        enable_appeal_court
        if enable_appeal_court is not None
        else _env_flag("AUDIT_CLUE_ENABLE_APPEAL_COURT", ENABLE_APPEAL_COURT)
    )
    return PracticeLoopConfig(
        max_pbc_requests=eff_pbc_cap,
        max_gemini_calls=eff_gemini_cap,
        gemini_primary_model=eff_primary,
        gemini_fallback_model=eff_fallback,
        enable_appeal_court=eff_appeal,
    )


# ==============================================================================
# Final-Day Runbook & Rehearsal Driver Configuration (`pbc_ai/final_run.py`)
# ==============================================================================

FINAL_DATASET = "final"
FINAL_CULPRIT_COUNT = 20
FINAL_MAX_STANDING_ACCUSATIONS = 200
FINAL_DEFAULT_UNIT_CEILING = 60
FINAL_DELEGATIONS_PER_ENTRY_PERSON = 20
FINAL_DEFAULT_LEAD_UNIT_BUDGET = 1
FINAL_MAX_ENTRIES_PER_LEAD = 2
FINAL_MAX_GEMINI_CALLS = 300
FINAL_GEMINI_HTTP_TIMEOUT_MS = 35_000
FINAL_GEMINI_THINKING_BUDGET = GEMINI_THINKING_BUDGET
FINAL_GEMINI_FALLBACK_CHAIN: tuple[str, ...] = (GEMINI_LAST_FALLBACK_MODEL,)
FINAL_ACCUSE_MIN_CONFIDENCE = 0.80
FINAL_ACCUSE_MAX_BENIGN_SCORE = 0.25
# Bystander pattern for `shortlist`: a candidate whose every lead typology is an approval/authority-limit
# check and whose only documented roles are routine approval-chain roles gets a visible warning and is
# ranked below candidates with documented diversion, falsification or undisclosed ownership.
FINAL_APPROVAL_ONLY_TYPOLOGIES: frozenset[str] = frozenset(
    {
        "authority_limit_breach",
        "authority_limit_no_delegation",
        "authority_scope_breach",
        "authority_bypass",
        "delegation_bypass",
        "delegation_covered_approval",
        "sod_self_approval",
    }
)
FINAL_APPROVAL_ONLY_ROLES: frozenset[str] = frozenset({"approver", "requester", "receiver", "supplier_onboarder"})
FINAL_KILL_SWITCH_FILENAME = "KILL_SWITCH"
FINAL_RUNS_DIR = RAW_DATA_DIR / "final_runs"


@dataclass(frozen=True)
class FinalRunConfig:
    """Immutable configuration snapshot for the Final-day staged driver and rehearsal runs."""

    dataset: str = PRACTICE_DATASET
    local_case_dir: Path | None = None
    base_url: str = CORTEA_BASE_URL
    culprit_count: int = FINAL_CULPRIT_COUNT
    max_standing_accusations: int = FINAL_MAX_STANDING_ACCUSATIONS
    unit_ceiling: int = FINAL_DEFAULT_UNIT_CEILING
    default_lead_unit_budget: int = FINAL_DEFAULT_LEAD_UNIT_BUDGET
    max_entries_per_lead: int = FINAL_MAX_ENTRIES_PER_LEAD
    max_gemini_calls: int = FINAL_MAX_GEMINI_CALLS
    cortea_max_rpm: int = CORTEA_MAX_RPM
    cortea_max_concurrent: int = CORTEA_MAX_CONCURRENT
    cortea_timeout_seconds: float = CORTEA_REQUEST_TIMEOUT_SECONDS
    gemini_primary_model: str = GEMINI_PRIMARY_MODEL
    gemini_fallback_model: str = GEMINI_FALLBACK_MODEL
    gemini_fallback_chain: tuple[str, ...] = FINAL_GEMINI_FALLBACK_CHAIN
    gemini_max_retries: int = 1
    gemini_http_timeout_ms: int = FINAL_GEMINI_HTTP_TIMEOUT_MS
    gemini_thinking_budget: int = FINAL_GEMINI_THINKING_BUDGET
    gemini_backoff_base_seconds: float = GEMINI_BACKOFF_BASE_SECONDS
    gemini_backoff_max_seconds: float = GEMINI_BACKOFF_MAX_SECONDS
    gemini_temperature: float = GEMINI_TEMPERATURE
    accuse_min_confidence: float = FINAL_ACCUSE_MIN_CONFIDENCE
    accuse_max_benign_score: float = FINAL_ACCUSE_MAX_BENIGN_SCORE
    enable_appeal_court: bool = ENABLE_APPEAL_COURT
    raw_data_dir: Path = RAW_DATA_DIR
    state_dir: Path = FINAL_RUNS_DIR / PRACTICE_DATASET
    kill_switch_path: Path = FINAL_RUNS_DIR / PRACTICE_DATASET / FINAL_KILL_SWITCH_FILENAME


def load_final_config(
    *,
    dataset: str = PRACTICE_DATASET,
    local_case_dir: Path | None = None,
    raw_data_dir: Path | None = None,
    state_dir: Path | None = None,
    unit_ceiling: int | None = None,
    kill_switch_path: Path | None = None,
    max_gemini_calls: int | None = None,
    primary_model: str | None = None,
    fallback_model: str | None = None,
    enable_appeal_court: bool | None = None,
) -> FinalRunConfig:
    """Construct a FinalRunConfig resolving dataset, local-case, cache, and kill-switch paths."""
    eff_raw = (raw_data_dir or RAW_DATA_DIR).resolve()
    norm_ds = dataset.strip().lower() if dataset else PRACTICE_DATASET
    eff_local = local_case_dir.resolve() if local_case_dir is not None else None

    if state_dir is not None:
        eff_state = state_dir.resolve()
    elif eff_local is not None:
        eff_state = eff_raw / "final_runs" / f"local_{eff_local.name}"
    else:
        eff_state = eff_raw / "final_runs" / norm_ds

    env_ceiling = int(os.environ.get("FINAL_UNIT_CEILING", str(FINAL_DEFAULT_UNIT_CEILING)))
    eff_ceiling = max(1, unit_ceiling if unit_ceiling is not None else env_ceiling)
    eff_kill = (kill_switch_path.resolve() if kill_switch_path is not None else (eff_state / FINAL_KILL_SWITCH_FILENAME))
    eff_gemini_cap = max(
        0,
        max_gemini_calls
        if max_gemini_calls is not None
        else int(os.environ.get("FINAL_MAX_GEMINI_CALLS", str(FINAL_MAX_GEMINI_CALLS))),
    )
    eff_primary = (primary_model or os.environ.get("FINAL_GEMINI_MODEL") or GEMINI_PRIMARY_MODEL).strip()
    eff_fallback = (fallback_model or os.environ.get("GEMINI_FALLBACK_MODEL") or GEMINI_FALLBACK_MODEL).strip()
    culprit_target = PRACTICE_CULPRIT_COUNT if (norm_ds == PRACTICE_DATASET and eff_local is None) else FINAL_CULPRIT_COUNT
    eff_appeal = (
        enable_appeal_court
        if enable_appeal_court is not None
        else _env_flag("AUDIT_CLUE_ENABLE_APPEAL_COURT", ENABLE_APPEAL_COURT)
    )

    return FinalRunConfig(
        dataset=norm_ds,
        local_case_dir=eff_local,
        culprit_count=culprit_target,
        unit_ceiling=eff_ceiling,
        max_gemini_calls=eff_gemini_cap,
        gemini_primary_model=eff_primary,
        gemini_fallback_model=eff_fallback,
        enable_appeal_court=eff_appeal,
        raw_data_dir=eff_raw,
        state_dir=eff_state,
        kill_switch_path=eff_kill,
    )

