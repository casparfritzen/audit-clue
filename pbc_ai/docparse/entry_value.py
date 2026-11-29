"""Entry-value model predicting which single ledger entry yields the most decisive PBC bundle.

Overview:
    Learns empirical document-type presence rates by `(Source journal,
    account_family)` from cached Cortea PBC bundles and exposes
    `rank_entries(candidate_entries)` to pick the single highest-value entry to
    request ("one request, one conviction"). Explicitly reports bucket sample
    sizes and small-sample caveats so callers never mistake small-N heuristics
    for certainty.

Use Cases:
    - Ordering candidate ledger entries for a lead inside `practice_loop.py`
      before spending a metered PBC unit.
    - Re-fitting empirical bundle statistics from any cached dataset or gym
      case directory via `learn_entry_value_model()`.
"""

from __future__ import annotations

import csv
import gzip
import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .registry import infer_doc_type

# Core decisive document types weighted highest for identifying who acted and where funds went.
DECISIVE_DOC_WEIGHTS: dict[str, float] = {
    "entry_change_history": 3.0,
    "entry_correspondence": 3.0,
    "account_holder": 2.5,
    "registry_extract": 2.5,
    "vendor_change_history": 1.5,
    "vendor_master": 1.0,
    "personnel_file": 1.5,
    "claim_form": 1.0,
    "expense_receipt": 1.2,
    "approval_record": 1.0,
    "payment_instruction": 1.0,
    "purchase_order": 0.8,
    "goods_receipt": 0.8,
    "ap_voucher": 0.8,
    "contract_file": 0.8,
    "supplier_contract_file": 0.6,
    "dispatch_record": 0.6,
    "stock_count_sheet": 0.8,
}

CORE_FOUR_DECISIVE: tuple[str, ...] = (
    "entry_change_history",
    "entry_correspondence",
    "account_holder",
    "registry_extract",
)

# Neutral balance-sheet offset families skipped when determining an entry's primary account family.
_OFFSET_ACCOUNT_FAMILIES: frozenset[str] = frozenset({"CASH", "AP", "AR", "SALES TAX"})


@dataclass(frozen=True)
class BucketStats:
    """Empirical document-type counts observed for one `(source_journal, account_family)` bucket."""

    source_journal: str
    account_family: str | None
    sample_size: int
    doc_type_counts: dict[str, int]

    def probability(self, doc_type: str) -> float:
        """Return raw empirical frequency of `doc_type` in this bucket."""
        if self.sample_size <= 0:
            return 0.0
        return self.doc_type_counts.get(doc_type, 0) / self.sample_size


@dataclass(frozen=True)
class EntryValueModel:
    """Learned document-type expectation model across Source journals and account families."""

    total_entries: int
    by_source: dict[str, BucketStats]
    by_source_and_family: dict[tuple[str, str], BucketStats]
    sample_caveat: str

    def predict_doc_probabilities(
        self,
        source_journal: str,
        account_family: str | None = None,
        *,
        prior_strength: float = 2.0,
    ) -> tuple[dict[str, float], int, int]:
        """Predict per-doc-type probabilities using hierarchical smoothing.

        Blends the specific `(source_journal, account_family)` cell with the
        broader `source_journal` bucket so `n=1` cells do not overfit.

        Returns:
            `(doc_probs, cell_sample_size, source_sample_size)`.
        """
        src_key = normalize_source_journal(source_journal)
        fam_key = normalize_account_family(account_family) if account_family else None

        src_bucket = self.by_source.get(src_key)
        cell_bucket = self.by_source_and_family.get((src_key, fam_key)) if fam_key else None

        src_n = src_bucket.sample_size if src_bucket else 0
        cell_n = cell_bucket.sample_size if cell_bucket else 0

        all_dtypes: set[str] = set()
        if src_bucket:
            all_dtypes.update(src_bucket.doc_type_counts)
        if cell_bucket:
            all_dtypes.update(cell_bucket.doc_type_counts)

        probs: dict[str, float] = {}
        for dt in sorted(all_dtypes):
            p_src = src_bucket.probability(dt) if src_bucket else 0.0
            if cell_bucket and cell_n > 0:
                p_cell = cell_bucket.probability(dt)
                w_cell = cell_n / (cell_n + prior_strength)
                probs[dt] = round(w_cell * p_cell + (1.0 - w_cell) * p_src, 4)
            else:
                probs[dt] = round(p_src, 4)

        return probs, cell_n, src_n


@dataclass(frozen=True)
class RankedEntry:
    """Single candidate entry scored and explained by `rank_entries()`."""

    entry_number: str
    score: float
    source_journal: str
    account_family: str | None
    expected_decisive_docs: dict[str, float]
    core_four_expected: float
    cell_sample_size: int
    source_sample_size: int
    total_model_entries: int
    evidence: str
    candidate: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize RankedEntry to JSON-friendly primitives."""
        d = asdict(self)
        return d


def normalize_source_journal(raw: Any) -> str:
    """Normalize a ledger Source journal label (e.g. 'Accounts Payable', 'General')."""
    txt = str(raw or "").strip()
    if not txt:
        return "Unknown"
    low = txt.lower()
    mapping = {
        "accounts payable": "Accounts Payable",
        "ap": "Accounts Payable",
        "expense claims": "Expense Claims",
        "expenses": "Expense Claims",
        "general": "General",
        "gl": "General",
        "manual journal": "General",
        "sales": "Sales",
        "ar": "Sales",
        "accounts receivable": "Sales",
        "inventory": "Inventory",
    }
    return mapping.get(low, txt)


def normalize_account_family(raw: Any) -> str | None:
    """Extract canonical account family from a ledger Account column value.

    Example: `'Source account REPAIRS 001 Repairs and maintenance'` -> `'REPAIRS'`.
    """
    txt = str(raw or "").strip()
    if not txt:
        return None
    if txt.lower().startswith("source account "):
        txt = txt[len("source account ") :].strip()
    if " 001" in txt:
        txt = txt.split(" 001", 1)[0].strip()
    return txt.upper() or None


def primary_account_family(accounts: Sequence[str]) -> str | None:
    """Pick the non-offset primary account family (ignoring CASH/AP/AR/SALES TAX when another exists)."""
    fams = [f for f in (normalize_account_family(a) for a in accounts) if f]
    if not fams:
        return None
    non_offset = [f for f in fams if f not in _OFFSET_ACCOUNT_FAMILIES]
    return sorted(set(non_offset))[0] if non_offset else sorted(set(fams))[0]


def learn_entry_value_model(
    entries_dir: Path | str,
    ledger_path: Path | str,
) -> EntryValueModel:
    """Learn empirical document-type frequencies from cached entry JSONs and a ledger CSV/CSV.GZ.

    Args:
        entries_dir: Directory containing `<entry_number>.json` cached Cortea bundles.
        ledger_path: Path to `ledger.csv` or `ledger.csv.gz` containing `Entry number`,
            `Source`, and `Account` columns.
    """
    edir = Path(entries_dir)
    lpath = Path(ledger_path)

    entry_docs: dict[str, set[str]] = {}
    for ef in sorted(edir.glob("*.json")):
        payload = json.loads(ef.read_text(encoding="utf-8"))
        tid = str(payload.get("transaction_id") or ef.stem)
        dtypes = {
            infer_doc_type(str(d.get("filename") or ""))
            for d in (payload.get("documents") or [])
            if d.get("filename")
        }
        entry_docs[tid] = dtypes

    entry_sources: dict[str, str] = {}
    entry_accounts: dict[str, list[str]] = defaultdict(list)

    opener = gzip.open if lpath.suffix == ".gz" else open
    with opener(lpath, "rt", encoding="utf-8") as fh:  # type: ignore[call-overload]
        for row in csv.DictReader(fh):
            en = row.get("Entry number") or row.get("entry_number") or ""
            if en not in entry_docs:
                continue
            src = normalize_source_journal(row.get("Source") or row.get("source"))
            if en not in entry_sources and src != "Unknown":
                entry_sources[en] = src
            acct = row.get("Account") or row.get("account") or ""
            if acct:
                entry_accounts[en].append(acct)

    src_n: Counter[str] = Counter()
    src_doc_counts: dict[str, Counter[str]] = defaultdict(Counter)
    cell_n: Counter[tuple[str, str]] = Counter()
    cell_doc_counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)

    for tid, dtypes in entry_docs.items():
        src = entry_sources.get(tid, "Unknown")
        fam = primary_account_family(entry_accounts.get(tid, [])) or "UNKNOWN"
        src_n[src] += 1
        cell_n[(src, fam)] += 1
        for dt in dtypes:
            src_doc_counts[src][dt] += 1
            cell_doc_counts[(src, fam)][dt] += 1

    by_source = {
        src: BucketStats(
            source_journal=src,
            account_family=None,
            sample_size=n,
            doc_type_counts=dict(src_doc_counts[src]),
        )
        for src, n in sorted(src_n.items())
    }
    by_src_fam = {
        (src, fam): BucketStats(
            source_journal=src,
            account_family=fam,
            sample_size=n,
            doc_type_counts=dict(cell_doc_counts[(src, fam)]),
        )
        for (src, fam), n in sorted(cell_n.items())
    }
    total = len(entry_docs)
    caveat = (
        f"Small-sample empirical model trained on only {total} cached ledger entries "
        f"({', '.join(f'{k}: n={v.sample_size}' for k, v in by_source.items())}). "
        "Several (Source, account_family) buckets have n=1 or n=2, so probabilities are "
        "smoothed toward the parent Source journal and should be treated as directional priors, not guarantees."
    )
    return EntryValueModel(
        total_entries=total,
        by_source=by_source,
        by_source_and_family=by_src_fam,
        sample_caveat=caveat,
    )


def default_practice_entry_value_model() -> EntryValueModel:
    """Return the empirical prior learned from the 33 cached Practice bundles (zero case-specific names/IDs)."""
    by_source: dict[str, BucketStats] = {
        "Accounts Payable": BucketStats(
            source_journal="Accounts Payable",
            account_family=None,
            sample_size=11,
            doc_type_counts={
                "account_holder": 11,
                "ap_voucher": 11,
                "approval_record": 3,
                "asset_record": 1,
                "bank_statement": 11,
                "entry_change_history": 11,
                "entry_correspondence": 11,
                "goods_receipt": 11,
                "payee_setup": 11,
                "payment_confirmation": 11,
                "payment_instruction": 11,
                "purchase_order": 11,
                "registry_extract": 11,
                "supplier_contract_file": 11,
                "supplier_invoice": 11,
                "vendor_change_history": 11,
                "vendor_master": 11,
            },
        ),
        "Expense Claims": BucketStats(
            source_journal="Expense Claims",
            account_family=None,
            sample_size=6,
            doc_type_counts={
                "account_holder": 6,
                "bank_statement": 6,
                "claim_form": 6,
                "entry_change_history": 6,
                "entry_correspondence": 6,
                "expense_claims_list": 6,
                "expense_receipt": 1,
                "payee_setup": 6,
                "personnel_file": 6,
            },
        ),
        "General": BucketStats(
            source_journal="General",
            account_family=None,
            sample_size=12,
            doc_type_counts={
                "account_holder": 3,
                "approval_record": 3,
                "bank_statement": 12,
                "entry_change_history": 12,
                "entry_correspondence": 12,
                "journal_voucher": 12,
                "payee_setup": 12,
                "registry_extract": 9,
                "wire_instruction": 12,
            },
        ),
        "Inventory": BucketStats(
            source_journal="Inventory",
            account_family=None,
            sample_size=1,
            doc_type_counts={
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "journal_voucher": 1,
                "stock_count_sheet": 1,
                "stock_movements": 1,
            },
        ),
        "Sales": BucketStats(
            source_journal="Sales",
            account_family=None,
            sample_size=3,
            doc_type_counts={
                "bonus_plan_statement": 3,
                "contract_file": 3,
                "credit_note": 1,
                "customer_invoice": 2,
                "customer_master": 3,
                "dispatch_record": 2,
                "entry_change_history": 3,
                "entry_correspondence": 3,
                "incentive_statement": 3,
                "registry_extract": 3,
                "sales_order": 2,
            },
        ),
    }

    ap_base = {
        "account_holder": 1,
        "ap_voucher": 1,
        "bank_statement": 1,
        "entry_change_history": 1,
        "entry_correspondence": 1,
        "goods_receipt": 1,
        "payee_setup": 1,
        "payment_confirmation": 1,
        "payment_instruction": 1,
        "purchase_order": 1,
        "registry_extract": 1,
        "supplier_contract_file": 1,
        "supplier_invoice": 1,
        "vendor_change_history": 1,
        "vendor_master": 1,
    }

    def _scale(d: dict[str, int], n: int, extra: dict[str, int] | None = None) -> dict[str, int]:
        out = {k: v * n for k, v in d.items()}
        if extra:
            out.update(extra)
        return out

    by_src_fam: dict[tuple[str, str], BucketStats] = {
        ("Accounts Payable", "FIXED ASSET"): BucketStats("Accounts Payable", "FIXED ASSET", 1, _scale(ap_base, 1, {"asset_record": 1})),
        ("Accounts Payable", "INSURANCE"): BucketStats("Accounts Payable", "INSURANCE", 1, _scale(ap_base, 1)),
        ("Accounts Payable", "INVENTORY"): BucketStats("Accounts Payable", "INVENTORY", 4, _scale(ap_base, 4, {"approval_record": 1})),
        ("Accounts Payable", "PROF FEES"): BucketStats("Accounts Payable", "PROF FEES", 2, _scale(ap_base, 2, {"approval_record": 1})),
        ("Accounts Payable", "RENT"): BucketStats("Accounts Payable", "RENT", 1, _scale(ap_base, 1)),
        ("Accounts Payable", "REPAIRS"): BucketStats("Accounts Payable", "REPAIRS", 2, _scale(ap_base, 2, {"approval_record": 1})),
        ("Expense Claims", "OFFICE"): BucketStats(
            "Expense Claims",
            "OFFICE",
            1,
            {
                "account_holder": 1,
                "bank_statement": 1,
                "claim_form": 1,
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "expense_claims_list": 1,
                "expense_receipt": 1,
                "payee_setup": 1,
                "personnel_file": 1,
            },
        ),
        ("Expense Claims", "TRAVEL"): BucketStats(
            "Expense Claims",
            "TRAVEL",
            5,
            {
                "account_holder": 5,
                "bank_statement": 5,
                "claim_form": 5,
                "entry_change_history": 5,
                "entry_correspondence": 5,
                "expense_claims_list": 5,
                "payee_setup": 5,
                "personnel_file": 5,
            },
        ),
        ("General", "WAGES"): BucketStats(
            "General",
            "WAGES",
            1,
            {
                "account_holder": 1,
                "approval_record": 1,
                "bank_statement": 1,
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "journal_voucher": 1,
                "payee_setup": 1,
                "wire_instruction": 1,
            },
        ),
        ("General", "PROF FEES"): BucketStats(
            "General",
            "PROF FEES",
            2,
            {
                "account_holder": 1,
                "approval_record": 1,
                "bank_statement": 2,
                "entry_change_history": 2,
                "entry_correspondence": 2,
                "journal_voucher": 2,
                "payee_setup": 2,
                "registry_extract": 1,
                "wire_instruction": 2,
            },
        ),
        ("General", "RENT"): BucketStats(
            "General",
            "RENT",
            2,
            {
                "account_holder": 1,
                "bank_statement": 2,
                "entry_change_history": 2,
                "entry_correspondence": 2,
                "journal_voucher": 2,
                "payee_setup": 2,
                "registry_extract": 1,
                "wire_instruction": 2,
            },
        ),
        ("General", "MARKETING"): BucketStats(
            "General",
            "MARKETING",
            3,
            {
                "bank_statement": 3,
                "entry_change_history": 3,
                "entry_correspondence": 3,
                "journal_voucher": 3,
                "payee_setup": 3,
                "registry_extract": 3,
                "wire_instruction": 3,
            },
        ),
        ("General", "REPAIRS"): BucketStats(
            "General",
            "REPAIRS",
            2,
            {
                "bank_statement": 2,
                "entry_change_history": 2,
                "entry_correspondence": 2,
                "journal_voucher": 2,
                "payee_setup": 2,
                "registry_extract": 2,
                "wire_instruction": 2,
            },
        ),
        ("General", "FREIGHT"): BucketStats(
            "General",
            "FREIGHT",
            1,
            {
                "approval_record": 1,
                "bank_statement": 1,
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "journal_voucher": 1,
                "payee_setup": 1,
                "registry_extract": 1,
                "wire_instruction": 1,
            },
        ),
        ("General", "OFFICE"): BucketStats(
            "General",
            "OFFICE",
            1,
            {
                "bank_statement": 1,
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "journal_voucher": 1,
                "payee_setup": 1,
                "registry_extract": 1,
                "wire_instruction": 1,
            },
        ),
        ("Sales", "SERVICE REVENUE"): BucketStats(
            "Sales",
            "SERVICE REVENUE",
            2,
            {
                "bonus_plan_statement": 2,
                "contract_file": 2,
                "customer_invoice": 2,
                "customer_master": 2,
                "dispatch_record": 2,
                "entry_change_history": 2,
                "entry_correspondence": 2,
                "incentive_statement": 2,
                "registry_extract": 2,
                "sales_order": 2,
            },
        ),
        ("Sales", "COGS"): BucketStats(
            "Sales",
            "COGS",
            1,
            {
                "bonus_plan_statement": 1,
                "contract_file": 1,
                "credit_note": 1,
                "customer_master": 1,
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "incentive_statement": 1,
                "registry_extract": 1,
            },
        ),
        ("Inventory", "INVENTORY"): BucketStats(
            "Inventory",
            "INVENTORY",
            1,
            {
                "entry_change_history": 1,
                "entry_correspondence": 1,
                "journal_voucher": 1,
                "stock_count_sheet": 1,
                "stock_movements": 1,
            },
        ),
    }
    caveat = (
        "Small-sample empirical prior learned from 33 cached Practice bundles "
        "(Accounts Payable n=11, General n=12, Expense Claims n=6, Sales n=3, Inventory n=1). "
        "Several (Source, account_family) cells have n=1..2; probabilities are smoothed toward "
        "the Source journal and should be treated as directional guidance."
    )
    return EntryValueModel(
        total_entries=33,
        by_source=by_source,
        by_source_and_family=by_src_fam,
        sample_caveat=caveat,
    )


def _extract_candidate_fields(entry: Mapping[str, Any]) -> tuple[str, str, str | None, float]:
    """Normalize a candidate entry dict into `(entry_number, source_journal, account_family, amount)`."""
    entry_no = str(
        entry.get("entry_number")
        or entry.get("Entry number")
        or entry.get("transaction_id")
        or entry.get("id")
        or ""
    ).strip()
    source = normalize_source_journal(entry.get("source") or entry.get("Source") or entry.get("source_journal"))
    raw_accounts = entry.get("accounts") or entry.get("Accounts")
    if isinstance(raw_accounts, (list, tuple)):
        fam = primary_account_family([str(a) for a in raw_accounts])
    else:
        fam = normalize_account_family(entry.get("account_family") or entry.get("Account") or entry.get("account"))

    amt = 0.0
    for key in ("amount", "exposure_amount", "Debit", "Credit", "debit", "credit"):
        val = entry.get(key)
        if val is not None and str(val).strip():
            try:
                amt = max(amt, abs(float(str(val).replace(",", "").strip())))
            except ValueError:
                pass
    return entry_no, source, fam, amt


def rank_entries(
    candidate_entries: Sequence[Mapping[str, Any]],
    *,
    model: EntryValueModel | None = None,
) -> list[RankedEntry]:
    """Rank candidate ledger entries by expected decisive PBC document coverage.

    Each candidate dict should supply `entry_number` (or `Entry number` /
    `transaction_id`), `source` (or `Source`), and optionally `account_family`
    / `Account` / `accounts` and `amount`.

    Returns an ordered list of `RankedEntry` objects from highest expected
    forensic value to lowest, with explicit evidence and bucket sample sizes.
    """
    active_model = model or default_practice_entry_value_model()
    ranked: list[tuple[tuple[float, float, float, str], RankedEntry]] = []

    for entry in candidate_entries:
        entry_no, source, fam, amt = _extract_candidate_fields(entry)
        probs, cell_n, src_n = active_model.predict_doc_probabilities(source, fam)

        score = 0.0
        decisive_probs: dict[str, float] = {}
        for dt, weight in DECISIVE_DOC_WEIGHTS.items():
            p = probs.get(dt, 0.0)
            if p > 0.0:
                score += weight * p
                decisive_probs[dt] = p

        core_four_expected = round(sum(probs.get(dt, 0.0) for dt in CORE_FOUR_DECISIVE), 3)
        score = round(score, 4)

        core_summary = ", ".join(
            f"{dt}={int(round(probs.get(dt, 0.0) * 100))}%"
            for dt in CORE_FOUR_DECISIVE
            if probs.get(dt, 0.0) > 0
        )
        if src_n == 0:
            evidence = (
                f"Unseen Source journal '{source}' in {active_model.total_entries}-entry training sample "
                "(n=0); cannot predict decisive document types."
            )
        else:
            evidence = (
                f"Source='{source}' (n={src_n}/{active_model.total_entries})"
                + (f", account_family='{fam}' (cell n={cell_n})" if fam else "")
                + f": expected core-4 decisive docs={core_four_expected:.2f}/4 "
                f"({core_summary or 'none'}), total weighted score={score:.2f}. "
                f"Sample caveat: trained on {active_model.total_entries} cached entries."
            )

        re_obj = RankedEntry(
            entry_number=entry_no,
            score=score,
            source_journal=source,
            account_family=fam,
            expected_decisive_docs=decisive_probs,
            core_four_expected=core_four_expected,
            cell_sample_size=cell_n,
            source_sample_size=src_n,
            total_model_entries=active_model.total_entries,
            evidence=evidence,
            candidate=dict(entry),
        )
        # Tie-break by core_four_expected, then higher monetary exposure, then entry_number
        sort_key = (score, core_four_expected, amt, entry_no)
        ranked.append((sort_key, re_obj))

    ranked.sort(key=lambda pair: (-pair[0][0], -pair[0][1], -pair[0][2], pair[0][3]))
    return [item for _, item in ranked]
