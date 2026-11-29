"""Centralized configuration constants for the Audit Clue synthetic evaluation gym.

Overview:
    Consolidates all tuning/hold-out seed splits, scheme family definitions, innocent
    look-alike taxonomies, scale presets, chart-of-accounts templates, OpenAPI metering
    limits, Gemini text-variation settings, and gitignored output paths in one module.

Use Cases:
    - Keeping `generate_case`, `local_api`, `doc_renderer`, `adapter`, and `run_eval`
      aligned on identical constants without scattering magic numbers.
    - Enforcing tuning (101-105) versus hold-out (901-905) evaluation discipline.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
RAW_DATA_DIR = PROJECT_ROOT / "raw_data"
DEFAULT_GYM_ROOT = RAW_DATA_DIR / "gym"
DEFAULT_TEXT_CACHE_DIR = DEFAULT_GYM_ROOT / "_text_cache"
DEFAULT_EVAL_RUNS_DIR = DEFAULT_GYM_ROOT / "_eval_runs"
# Override with AUDIT_CLUE_PRACTICE_DIR / AUDIT_CLUE_ENV_PATH (e.g. from a git worktree without raw_data/).
REAL_PRACTICE_FALLBACK_DIR = Path(os.environ.get("AUDIT_CLUE_PRACTICE_DIR", "").strip() or RAW_DATA_DIR / "practice")
REAL_ENV_FALLBACK_PATH = Path(os.environ.get("AUDIT_CLUE_ENV_PATH", "").strip() or PROJECT_ROOT / ".env")

# Fixed train/tuning vs blind hold-out seed splits
TUNING_SEEDS: tuple[int, ...] = (101, 102, 103, 104, 105)
HOLDOUT_SEEDS: tuple[int, ...] = (901, 902, 903, 904, 905)
DEFAULT_EVAL_SEEDS: tuple[int, ...] = (101, 102, 103)

# Default number of planted culprit schemes and minimum look-alikes per generated case
DEFAULT_CULPRIT_COUNT = 8
DEFAULT_LOOKALIKE_COUNT = 9

# Scale presets controlling background volume (scale=1 ~40k lines, scale=10 ~400k lines)
SCALE_PRESETS: dict[int, dict[str, int]] = {
    1: {
        "staff_count": 220,
        "supplier_count": 140,
        "customer_count": 220,
        "item_count": 140,
        "ap_invoices": 2400,
        "sales_invoices": 2400,
        "expense_claims": 750,
        "manual_wires": 180,
        "bank_fees": 220,
        "payroll_months": 12,
    },
    10: {
        "staff_count": 480,
        "supplier_count": 320,
        "customer_count": 500,
        "item_count": 260,
        "ap_invoices": 24000,
        "sales_invoices": 24000,
        "expense_claims": 7500,
        "manual_wires": 1800,
        "bank_fees": 2200,
        "payroll_months": 12,
    },
}

# Exact 18 ledger columns matching Cortea Practice & Final format
LEDGER_COLUMNS: tuple[str, ...] = (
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
)

# Compatible Chart of Accounts (Code, Name) matching Practice suffixes
CHART_OF_ACCOUNTS: tuple[tuple[str, str], ...] = (
    ("CASH 001", "Cash"),
    ("CASH 002", "Payroll bank account"),
    ("AR 001", "Accounts receivable"),
    ("INVENTORY 001", "Inventory"),
    ("FIXED ASSET 001", "Property and equipment"),
    ("LAND 001", "Land"),
    ("BUILDINGS 001", "Buildings"),
    ("ACCUM DEPR 001", "Accumulated depreciation"),
    ("AP 001", "Accounts payable"),
    ("ACCRUED 001", "Accrued expenses"),
    ("ACCRUED INTEREST 001", "Accrued interest payable"),
    ("WH PAYABLE 001", "Payroll withholdings payable"),
    ("SALES TAX 001", "Sales tax payable"),
    ("DIVIDENDS PAYABLE 001", "Dividends payable"),
    ("LOAN 001", "Term loan payable"),
    ("LOAN 002", "Revolving credit facility"),
    ("SHARE CAPITAL 001", "Share capital"),
    ("SHARE PREMIUM 001", "Additional paid-in capital"),
    ("CAPITAL 001", "Retained earnings"),
    ("SERVICE REVENUE 001", "Product sales"),
    ("SERVICE REVENUE 002", "Installation and service revenue"),
    ("INTEREST 001", "Interest income"),
    ("COGS 001", "Cost of goods sold"),
    ("INVENTORY ADJ 001", "Stock count variance"),
    ("WAGES 001", "Wages and salaries"),
    ("PAYROLL TAX 001", "Employer payroll taxes"),
    ("TRAVEL 001", "Travel"),
    ("MEALS 001", "Meals and entertainment"),
    ("OFFICE 001", "Office and supplies"),
    ("PROF FEES 001", "Professional fees"),
    ("RENT 001", "Rent and occupancy"),
    ("REPAIRS 001", "Repairs and maintenance"),
    ("FREIGHT 001", "Freight and logistics"),
    ("BANK FEES 001", "Bank charges"),
    ("UTILITIES 001", "Utilities"),
    ("INSURANCE 001", "Insurance"),
    ("MARKETING 001", "Marketing"),
    ("DEPR EXPENSE 001", "Depreciation expense"),
    ("INTEREST EXPENSE 001", "Interest expense"),
    ("PROPERTY TAX 001", "Property tax"),
)

# 12 wrongdoing scheme families aligned with organizer /docs and prompt spec
SCHEME_FAMILIES: tuple[str, ...] = (
    "supplier_bank_diversion",
    "manager_duplicate_payment",
    "employee_owned_vendor",
    "kickback_price_drift",
    "ghost_or_terminated_payroll",
    "falsified_expense_claims",
    "premature_revenue_cutoff",
    "receivables_lapping",
    "inventory_writeoff_theft",
    "improper_capitalization",
    "unauthorized_manual_wire",
    "late_disclosed_conflict",
)

# 9 innocent look-alike families mirroring organizer /docs and Practice traps
LOOKALIKE_FAMILIES: tuple[str, ...] = (
    "routine_clerk_posting",
    "properly_disclosed_interest",
    "policy_travel_allowance",
    "valid_delegation_window",
    "advance_billing_contract",
    "passive_shareholder",
    "staged_billing_milestone",
    "voided_duplicate_error",
    "contractual_fast_pay",
)

# OpenAPI v0.1.0 limits & metering behavior
LOCAL_API_BASE_URL = "http://gym.audit-clue.local"
LOCAL_API_MAX_TX_IDS_PER_REQUEST = 100
LOCAL_API_MAX_DOCS_PER_RESPONSE = 50
LOCAL_API_MAX_ACCUSATION_TX_IDS = 100
LOCAL_API_MAX_ACCUSATION_DOC_IDS = 20
LOCAL_API_MIN_REASONING_CHARS = 50
LOCAL_API_MAX_REASONING_CHARS = 4000
LOCAL_API_FINAL_ACCUSATION_LIMIT = 200

# Optional Gemini text-variation settings (for generating varied correspondence prose)
GEMINI_TEXT_PRIMARY_MODEL = "gemini-2.5-flash"
GEMINI_TEXT_FALLBACK_MODEL = "gemini-2.5-flash"
GEMINI_TEXT_MAX_RETRIES = 2
GEMINI_TEXT_BACKOFF_BASE_SECONDS = 1.0
GEMINI_TEXT_MAX_CALLS_PER_CASE = 20

# Artifact classifier guardrail threshold (test fails if AUC exceeds this)
ARTIFACT_CLASSIFIER_MAX_AUC = 0.65

# Fixed judge matrix and operational limits.
SUITE_SEEDS = (101, 102, 103)
SUITE_GENERATORS = {
    "tuning": {"core": SUITE_SEEDS, "inject": SUITE_SEEDS, "patterns": SUITE_SEEDS},
    "holdout": {"adversary": SUITE_SEEDS, "core": (901, 902, 903)},
}
SUITE_CACHE = DEFAULT_GYM_ROOT / "judge-v1"
EXTERNAL_HOLDOUT = Path.home() / "_mycode/hackathon_covert_eval"
SUITE_MAX_GEMINI_CALLS_PER_CASE = 250
SUITE_GEMINI_RPM = 90
SUITE_GEMINI_COOLDOWN_SECONDS = 5
JUDGE_POLL_SECONDS = 120
JUDGE_POLICY_VERSION = "budget-metrics-v1"

# Promotion metrics are deliberately non-regression gates.
DEFAULT_DOCUMENT_CAP = 45
DECISIVE_PLAN_ENTRIES = 20
MAX_METRIC_REGRESSION = 0
BLIND_INVESTIGATION_LEADS = 55
BLIND_SERVER_PORT = 8741
BLIND_SERVER_START_SECONDS = 90
BLIND_STAGE_TIMEOUT_SECONDS = 3600

PRACTICE_PORTABILITY_FIXTURE = SUITE_CACHE / "practice-portability"
