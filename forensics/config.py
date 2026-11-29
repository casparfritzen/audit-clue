"""Centralized configuration for the Audit Clue zero-PBC forensics engine and scale benchmark.

Overview:
    Defines default dataset paths, scale-benchmark generation parameters, performance targets,
    detector thresholds, generous per-detector ceilings, routine-clerk classification rules,
    payroll access-right filters, and typology ranking weights in one centralized module so
    all forensics modules share consistent, auditable settings.

Use Cases:
    - Tuning detector thresholds and ceilings without touching detector logic.
    - Controlling typology ranking order so hard-to-explain anomalies (post-termination pay,
      bank-detail/duplicate-invoice diversions, unlisted payees without PO, inventory and
      capitalization anomalies) rank ahead of noisy self-approval and small-expense patterns.
    - Sharing read-only Practice fallback paths and 1M-row scale targets across scripts.
"""

from __future__ import annotations

import os
from pathlib import Path

# Default data directory inside app/audit-clue/
APP_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RAW_DATA_DIR = APP_ROOT / "raw_data"

# Practice data path; set AUDIT_CLUE_PRACTICE_DIR when running inside a git worktree without raw_data/
_WORKTREE_FALLBACK_ENV = os.environ.get("AUDIT_CLUE_PRACTICE_DIR", "").strip()
WORKTREE_PRACTICE_FALLBACK_DIR = (
    Path(_WORKTREE_FALLBACK_ENV)
    if _WORKTREE_FALLBACK_ENV
    else DEFAULT_RAW_DATA_DIR / "practice"
)

# Synthetic 1M-row scale benchmark defaults
DEFAULT_SCALE_COPIES = 10
DEFAULT_SCALE_SEED = 2026
SCALE_TARGET_SECONDS = 60.0
SCALE_TARGET_MEMORY_GB = 8.0

# DuckDB CSV ingestion settings
DUCKDB_CSV_SAMPLE_SIZE = 20000

# === Reconciler Thresholds & Constants (records reconcilers) ===
# Dollar tolerance for matching scheduled rent, loan, tax, and insurance postings
RECONCILER_SCHEDULE_TOLERANCE = 0.05

# Dollar tolerance for matching opening_items settlements to ledger entries
RECONCILER_OPENING_ITEM_TOLERANCE = 0.05

# Allowed headcount delta before flagging department/total excess at manual snapshot
RECONCILER_HEADCOUNT_EXCESS_TOLERANCE = 0

# Minimum dollar amount to flag an inventory count GAIN (phantom stock credit to INVENTORY ADJ)
RECONCILER_INVENTORY_GAIN_MIN_AMOUNT = 0.01

# Multiplier over site/item typical batch value (Standard cost * Reorder quantity) to flag large adjustments
RECONCILER_ITEM_ADJ_COST_RATIO = 1.35

# Minimum absolute dollar value for a large-adjustment flag (prevents noise on cheap items)
RECONCILER_ITEM_ADJ_MIN_AMOUNT = 5000.0

# Dollar tolerance when comparing entry amount against authority matrix approval limit
RECONCILER_AUTHORITY_LIMIT_TOLERANCE = 0.05

# Dollar tolerance for reconciling LAND / BUILDINGS postings against property title records
RECONCILER_PROPERTY_AMOUNT_TOLERANCE = 1.00

# Maximum diagnostic Entry numbers attached to each reconciler lead
RECONCILER_MAX_DIAGNOSTIC_ENTRIES = 3


# Generous per-detector ceiling so large ledgers (~1M rows, 20+ culprits) never drop leads
MAX_LEADS_PER_DETECTOR = 60
MAX_CLEARED_IN_GRAPH = 25
MAX_CANDIDATE_ACTORS_IN_GRAPH = 20

# Routine clerk title substrings: clerks posting routine ledger lines are context, not primary suspects
ROUTINE_CLERK_TITLE_SUBSTRINGS: tuple[str, ...] = (
    "accounts payable specialist",
    "accounts payable clerk",
    "accounts payable supervisor",
    "accounts receivable specialist",
    "accounts receivable clerk",
    "general ledger accountant",
    "payroll administrator",
)

# High-volume posting thresholds for dynamic routine-clerk detection
ROUTINE_AP_VOLUME_THRESHOLD = 500
ROUTINE_GL_VOLUME_THRESHOLD = 500
ROUTINE_AR_VOLUME_THRESHOLD = 50

# Sensitive ERP rights used for context notes and candidate-actor resolution
SENSITIVE_RIGHTS: frozenset[str] = frozenset(
    {
        "override duplicate check",
        "edit payment bank details",
        "set journal approval outside workflow",
        "release billing hold",
        "register own expense account",
        "maintain supplier master",
        "file supplier bank notice",
        "set leave date",
        "change payroll status",
        "edit payroll bank details",
    }
)

# Rights identifying candidate actors for payroll status/bank-detail anomalies
PAYROLL_CANDIDATE_RIGHTS: tuple[str, ...] = (
    "change payroll status",
    "edit payroll bank details",
    "set leave date",
)

# Rights identifying candidate actors for supplier bank-detail / duplicate-invoice anomalies
AP_BANK_CHANGE_RIGHTS: tuple[str, ...] = (
    "file supplier bank notice",
    "edit payment bank details",
    "override duplicate check",
    "maintain supplier master",
)

# Payroll post-termination & gap detection thresholds
PAYROLL_EXIT_MEMO_KEYWORDS: tuple[str, ...] = (
    "final pay",
    "severance",
    "termination pay",
)
PAYROLL_MIN_GAP_MONTHS = 2  # month_index[i+1] - month_index[i] >= 2 means >= 1 full skipped month

# Duplicate invoice thresholds
DUP_INVOICE_MAX_GAP_DAYS = 45
DUP_INVOICE_MIN_EXPOSURE = 500.0

# Unlisted off-AP wire payee thresholds (no PO / missing from supplier-list.csv)
UNLISTED_WIRE_MIN_COUNT = 3
UNLISTED_WIRE_MIN_TOTAL = 50000.0

# Fast-pay detector score thresholds (replaces hard [:5] cap)
# Screen material manual cash outflows near a period close for round-trip candidates.
ROUND_TRIP_MIN_AMOUNT = 10000.0
ROUND_TRIP_WINDOW_DAYS = 14

FAST_PAY_OVERRIDE_MIN_COUNT = 3
FAST_PAY_OVERRIDE_MIN_AMT = 25000.0
FAST_PAY_CHRONIC_MIN_COUNT = 8
FAST_PAY_CHRONIC_MIN_AMT = 150000.0
FAST_PAY_MIN_BASE_RISK = 62.0
MAX_PAYMENT_TIMING_LEADS = 12

# Split purchase 14-day detector score thresholds (replaces hard [:4] cap)
SPLIT_PURCHASE_MIN_BASE_RISK = 75.0

# Supplier price drift score thresholds (replaces hard [:3] cap)
PRICE_DRIFT_MIN_RATIO = 2.5
PRICE_DRIFT_MIN_PEARSON_R = 0.25
PRICE_DRIFT_MIN_TOTAL = 50000.0
PRICE_DRIFT_MIN_BASE_RISK = 72.0

# Expense claim peer-comparison & second-approval thresholds
EXPENSE_PEER_MIN_GROUP_SIZE = 3
EXPENSE_PEER_RATIO_THRESHOLD = 3.0
EXPENSE_PEER_MIN_EXCESS_AMT = 10000.0
POLICY_ESTIMATE_QUANTILE = 0.90
PAYMENT_SCHEDULE_WEEKDAY_CONCENTRATION = 1.25
PAYMENT_SCHEDULE_MIN_COVERAGE = 0.80

# Typology ranking weights:
# base_risk sets the starting severity score; priority_weight shifts EVOI so hard-to-explain
# anomalies (post-termination pay, bank-detail/duplicate diversions, unlisted payees with no PO,
# inventory shrinkage, improper capitalization) always outrank noisy self-approval and small expenses.
TYPOLOGY_WEIGHTS: dict[str, dict[str, float]] = {
    # Tier 1: Hardest to explain innocently
    "payroll_after_termination": {"base_risk": 94.0, "priority_weight": 12.0},
    "ghost_payroll": {"base_risk": 94.0, "priority_weight": 11.5},
    "payroll_gap_resumed": {"base_risk": 91.0, "priority_weight": 10.5},
    "duplicate_double_paid_invoice": {"base_risk": 89.0, "priority_weight": 10.5},
    "ghost_supplier": {"base_risk": 90.0, "priority_weight": 10.0},
    "unlisted_wire_payee": {"base_risk": 84.0, "priority_weight": 8.0},
    "procurement_bypass": {"base_risk": 83.0, "priority_weight": 7.5},
    "inventory_shrinkage_anomaly": {"base_risk": 88.0, "priority_weight": 9.5},
    "improper_capitalization": {"base_risk": 86.0, "priority_weight": 9.0},
    "covenant_padding_journal": {"base_risk": 85.0, "priority_weight": 8.0},
    "round_tripping": {"base_risk": 84.0, "priority_weight": 7.5},
    "payroll_duplicate": {"base_risk": 84.0, "priority_weight": 7.5},
    "payroll_bypass_offcycle": {"base_risk": 83.0, "priority_weight": 7.0},
    "undisclosed_kinship_risk": {"base_risk": 82.0, "priority_weight": 6.5},
    # Tier 2: Cut-off, threshold splitting, billing drift, off-cycle runs
    "revenue_cutoff_manipulation": {"base_risk": 80.0, "priority_weight": 5.5},
    "revenue_cutoff_reversal": {"base_risk": 80.0, "priority_weight": 5.5},
    "billing_hold_override": {"base_risk": 76.0, "priority_weight": 3.5},
    "split_threshold_14d": {"base_risk": 75.0, "priority_weight": 3.0},
    "supplier_price_drift": {"base_risk": 73.0, "priority_weight": 2.5},
    "off_cycle_payment_run": {"base_risk": 72.0, "priority_weight": 2.0},
    "payroll_spike_anomaly": {"base_risk": 70.0, "priority_weight": 1.0},
    "authority_bypass": {"base_risk": 74.0, "priority_weight": 3.0},
    # Tier 3: Noisier patterns (self-approval, chronic fast-pay, expense anomalies)
    "fast_pay_terms_violation": {"base_risk": 64.0, "priority_weight": 0.5},
    "expense_second_approval_missing": {"base_risk": 66.0, "priority_weight": 1.0},
    "expense_peer_outlier": {"base_risk": 63.0, "priority_weight": 0.0},
    "sod_self_approval": {"base_risk": 60.0, "priority_weight": -1.5},
    "delegation_bypass": {"base_risk": 62.0, "priority_weight": -1.0},
    "authority_limit_breach": {"base_risk": 63.0, "priority_weight": -0.5},
    "expense_approval_bypass": {"base_risk": 58.0, "priority_weight": -2.0},
    "access_rights_sod": {"base_risk": 55.0, "priority_weight": 0.0},
}

DEFAULT_TYPOLOGY_WEIGHT: dict[str, float] = {"base_risk": 65.0, "priority_weight": 0.0}


def get_typology_weight(typology: str) -> dict[str, float]:
    """Return configured (base_risk, priority_weight) for a forensic typology code."""
    return TYPOLOGY_WEIGHTS.get(typology, DEFAULT_TYPOLOGY_WEIGHT)


# === Person Authority Screen Weights & Thresholds (forensics/person_screen.py) ===
# Transparent "opportunity * uncovered action" scoring constants. Zero learned weights,
# zero model calls, and zero company- or person-specific names.
PERSON_SCREEN_MAX_ENTRIES_PER_MEASURE: int = 25
PERSON_SCREEN_DEFAULT_TOP_LEADS: int = 20
PERSON_SCREEN_FLAG_THRESHOLD: float = 5.0

# Opportunity multiplier bounds and additive component caps (starts at 1.0, capped at 2.5)
PERSON_SCREEN_OPPORTUNITY_BASE: float = 1.0
PERSON_SCREEN_OPPORTUNITY_MAX: float = 2.5
PERSON_SCREEN_OPPORTUNITY_WEIGHTS: dict[str, float] = {
    "sensitive_right_per_item": 0.15,
    "sensitive_right_cap": 0.50,
    "approval_authority_finite": 0.15,
    "approval_authority_unlimited": 0.25,
    "active_delegation_held": 0.15,
    "multi_source_posting": 0.20,
    "high_volume_posting": 0.15,
    "disclosed_or_share_link": 0.25,
}

# Uncovered action base weights per sub-measure (combined with count log scaling + amount boost)
PERSON_SCREEN_MEASURE_WEIGHTS: dict[str, float] = {
    "self_approval_outside_date": 20.0,
    "self_approval_outside_scope": 15.0,
    "above_limit_no_delegation": 12.0,
    "above_limit_overlap_bonus": 2.5,
    "out_of_scope_approval": 10.0,
    "out_of_scope_overlap_bonus": 2.0,
    "access_rights_mismatch": 11.0,
    "payee_matches_person": 16.0,
    "related_party_active_role": 18.0,
    "late_conflict_disclosure": 11.0,
    "share_register_staff_match": 10.0,
    "payroll_after_exit": 20.0,
    "payroll_gap_resumed": 12.0,
    "counterparty_concentration": 5.5,
}

# Diminishing-returns count & exposure scaling for uncovered actions
PERSON_SCREEN_COUNT_LOG_SCALE: float = 0.45
PERSON_SCREEN_AMOUNT_LOG_WEIGHT: float = 1.15
PERSON_SCREEN_AMOUNT_LOG_CAP: float = 8.0

# Counterparty concentration peer-comparison thresholds
PERSON_SCREEN_CONCENTRATION_MIN_ENTRIES: int = 4
PERSON_SCREEN_CONCENTRATION_MIN_PEERS: int = 2
PERSON_SCREEN_CONCENTRATION_MIN_SHARE: float = 0.75
PERSON_SCREEN_CONCENTRATION_MIN_RATIO: float = 1.75
PERSON_SCREEN_CONCENTRATION_MIN_AMOUNT: float = 2000.0
PERSON_SCREEN_CONCENTRATION_MAX_PAYEES: int = 10

# Minimum dataset median monthly payslips per employee before checking monthly payroll gaps
PERSON_SCREEN_PAYROLL_MIN_MEDIAN_MONTHS: int = 4
# === End Person Authority Screen Weights & Thresholds ===

