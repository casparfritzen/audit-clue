"""Centralized configuration for the inject synthetic audit case generator.

Holds all default paths, generator identity, scheme and look-alike catalogs,
fiscal-year choices, Gemini optional wording settings, and validator thresholds
so every module in the inject generator shares one source of truth.
"""

from __future__ import annotations

import os
from pathlib import Path

# Generator metadata (GYM_CONTRACT.md)
GENERATOR_NAME = "inject"
DEFAULT_CULPRIT_COUNT = 8
DEFAULT_LOOKALIKE_COUNT = 9
DEFAULT_SCALE = 1
DEFAULT_ROUTINE_BUNDLES = 300
ROUTINE_RENDERER_ENTRYPOINT = (
    "forensics.gym.generators.inject.routine_renderer:render_routine_bundle"
)

# Source Practice data paths (read-only)
APP_ROOT = Path(__file__).resolve().parents[4]
LOCAL_PRACTICE_DIR = APP_ROOT / "raw_data" / "practice"
# Override with AUDIT_CLUE_PRACTICE_DIR / AUDIT_CLUE_PBC_CACHE_DIR (e.g. from a git worktree without raw_data/).
WORKTREE_PRACTICE_DIR = Path(os.environ.get("AUDIT_CLUE_PRACTICE_DIR", "").strip() or LOCAL_PRACTICE_DIR)
WORKTREE_PBC_CACHE_DIR = Path(
    os.environ.get("AUDIT_CLUE_PBC_CACHE_DIR", "").strip()
    or APP_ROOT / "raw_data" / "pbc_cache" / "practice" / "documents"
)

# Original Practice company constants (must never appear in generated output)
PRACTICE_COMPANY = "Anron Manufacturing, Inc."
PRACTICE_PARENT_COMPANY = "Anron Group Holdings Inc"
PRACTICE_COMPANY_TOKEN = "Anron"
PRACTICE_COMPANY_CODE = "AM10"
PRACTICE_FISCAL_YEAR = 2025
PRACTICE_STREET = "7751 Birch Road"
PRACTICE_CITY = "Wexcombe"
PRACTICE_REG_NO = "REG-13394393"

# Candidate shifted fiscal years (distinct from Practice 2025)
CANDIDATE_FISCAL_YEARS = (2019, 2020, 2021, 2022, 2023, 2024)

# Exact Practice ledger CSV column order (GYM_CONTRACT.md)
LEDGER_COLUMNS = [
    "Entry number",
    "Line",
    "Line ID",
    "Parent line ID",
    "Posting date",
    "Source",
    "Document number",
    "Memo",
    "Account",
    "Debit",
    "Credit",
    "Preparer",
    "Approver",
    "Status",
    "Company",
    "Company code",
    "Preparer ID",
    "Approver ID",
]

# 12 Culprit scheme families (from organizer /docs + PRACTICE_FINDINGS.md)
SCHEME_FAMILIES = (
    "bank_detail_diversion",
    "manager_instructed_duplicate_payment",
    "employee_owned_vendor",
    "inflated_unit_price_kickback",
    "pay_after_termination",
    "falsified_expense_receipts",
    "early_revenue",
    "receivables_lapping",
    "inventory_writeoff_phantom_count",
    "improper_capitalization",
    "wire_outside_delegation",
    "late_disclosed_conflict",
)

# 8 Innocent look-alike families (same ledger signal, cleared by docs or free records)
LOOKALIKE_FAMILIES = (
    "routine_posting_clerk",
    "properly_disclosed_interest",
    "policy_travel_allowance",
    "valid_delegation_window",
    "advance_billing_contract",
    "passive_shareholder",
    "staged_billing",
    "voided_duplicate",
)

# Optional Gemini wording enrichment (cached by SHA-256; off by default for speed/determinism)
GEMINI_PRIMARY_MODEL = "gemini-2.5-flash"
GEMINI_FALLBACK_MODEL = "gemini-2.5-flash"
GEMINI_MAX_RETRIES = 4
GEMINI_BASE_BACKOFF_SECONDS = 1.5
GEMINI_CACHE_DIR = APP_ROOT / "raw_data" / ".inject_gemini_cache"

# Artifact classifier validation thresholds
ARTIFACT_CV_FOLDS = 5
ARTIFACT_BACKGROUND_SAMPLE_RATIO = 1
ARTIFACT_MAX_ACCEPTABLE_ACCURACY = 0.65

# Neutralization thresholds (for cleaning original Practice anomalies before planting)
PRACTICE_KNOWN_CULPRIT_VENDOR = "Vexford Security LLC"
PRACTICE_KNOWN_CULPRIT_PERSON = "Callum E. Northwood"
PRACTICE_KNOWN_DUP_VENDOR = "Paxbridge Legal Services Co"
PRACTICE_EXPENSE_STRUCTURING_MIN = 450.0
PRACTICE_EXPENSE_STRUCTURING_MAX = 499.99
PRACTICE_CAPEX_THRESHOLD = 10000.0
PRACTICE_STOCK_VAR_MAX_CLEAN = 450.0


def resolve_practice_dir(explicit: Path | None = None) -> Path:
    """Resolve the read-only Practice dataset directory across main repo and worktrees."""
    if explicit is not None:
        if not (explicit / "ledger.csv.gz").exists():
            raise FileNotFoundError(f"Practice ledger not found under {explicit}")
        return explicit
    for candidate in (LOCAL_PRACTICE_DIR, WORKTREE_PRACTICE_DIR):
        if (candidate / "ledger.csv.gz").exists():
            return candidate
    raise FileNotFoundError(
        f"Practice dataset not found in {LOCAL_PRACTICE_DIR} or {WORKTREE_PRACTICE_DIR}"
    )
