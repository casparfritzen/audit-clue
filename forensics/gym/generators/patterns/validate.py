"""Contract validator, records consistency checker, and anti-artifact classifier for gym cases.

Overview:
    Validates a generated case directory against ``docs/GYM_CONTRACT.md``:
    1. Public ``case.json`` and ground-truth ``truth.json`` schema & zero Practice name overlap.
    2. Exact 18-column Practice ledger header, row count, and per-entry debit == credit balance.
    3. Every truth entry exists in the ledger, has a PBC bundle in ``documents/manifest.json``,
       matches files on disk 1-to-1, and contains all declared ``proving_document_types`` or
       ``clearing_document_types``.
    4. Corporate ``records/`` index, folders, and CSV headers match Practice, and internal
       governance rules hold: every paid employee is in ``staff-directory.csv`` unless part of a
       planted ghost-payroll scheme, and every approver is within ``authority-matrix.csv`` (or
       an active ``delegations/all.csv`` entry) unless part of a planted override scheme.
    5. Artifact separability test: 5-fold cross-validated L2 logistic regression classifier on
       obvious surface features (ID position, timestamp, memo tokens, amount roundness, file
       order) must NOT separate planted from background entries (~50% accuracy ideal).

Use Cases:
    - CLI: ``python -m forensics.gym.generators.patterns.validate --case /tmp/case_101``
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import hashlib
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from forensics.case_ids import split_person_reference
from forensics.case_schema import LEDGER_FIELDS, resolve_headers
from forensics.gym.generators.patterns.chart_conventions import (
    PRACTICE_ACCOUNT_CODES,
    PRACTICE_ACCOUNT_NAMES,
    PRACTICE_JOURNAL_NAMES,
    PRACTICE_POLICY_CODES,
)
from forensics.gym.generators.patterns.config import (
    ARTIFACT_ACCURACY_MAX,
    ARTIFACT_CV_FOLDS,
    DEFAULT_PRACTICE_DIR,
    LEDGER_COLUMNS,
)
from forensics.records_parser import parse_metadata_csv

_EMP_MEMO_RE = re.compile(r"\bemployee\s+([A-Za-z0-9_-]+)\b", re.IGNORECASE)
_PRACTICE_PID_RE = re.compile(r"^p-\d+$")
_WORD_RE = re.compile(r"[a-zA-Z]{3,}")

REQUIRED_RECORDS_DIRS: tuple[str, ...] = (
    "access_rights",
    "authority_matrix",
    "board_resolution",
    "capital_event",
    "chart_of_accounts",
    "company",
    "covenant_certificate",
    "delegations",
    "disclosures",
    "insurance_policy",
    "item_master",
    "lease_agreement",
    "loan_agreement",
    "loan_statement",
    "meeting_minutes",
    "opening_items",
    "policy",
    "property_purchase_file",
    "property_title",
    "rent_schedule",
    "share_register",
    "tax_filings",
    "trial_balance",
)


def _parse_ledger_date(s: str, date_fmt: str = "%m/%d/%Y") -> dt.date:
    return dt.datetime.strptime(s.strip(), date_fmt).date()


def _parse_iso_date(s: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(s.strip()[:10])
    except ValueError:
        return None


def _entry_features(
    entry_idx: int,
    total_entries: int,
    first_row_idx: int,
    total_rows: int,
    entry_no: str,
    post_date: dt.date,
    min_ord: int,
    span_ord: int,
    memo: str,
    total_debit: float,
    line_count: int,
    include_memo: bool = True,
) -> list[float]:
    """Extract surface/artifact features (id position, timestamp, memo tokens, amount roundness, file order)."""
    tail = re.split(r"[-_./]", entry_no)[-1]
    digits = re.sub(r"\D+", "", tail)
    num_suffix = int(digits) if digits else entry_idx + 1
    id_pos = num_suffix / max(1, total_entries)
    file_pos = first_row_idx / max(1, total_rows)
    ts_norm = (post_date.toordinal() - min_ord) / max(1, span_ord)
    dow_norm = post_date.weekday() / 6.0
    dom_norm = post_date.day / 31.0

    amt = round(total_debit, 2)
    cents = round((amt - math.floor(amt)) * 100)
    is_whole_dollar = 1.0 if cents == 0 else 0.0
    is_half_dollar = 1.0 if cents in (0, 50) else 0.0
    is_mult_100 = 1.0 if (cents == 0 and int(round(amt)) % 100 == 0 and amt > 0) else 0.0
    is_mult_1000 = 1.0 if (cents == 0 and int(round(amt)) % 1000 == 0 and amt > 0) else 0.0
    amt_digits = str(int(amt)) if amt >= 1.0 else "1"
    benford_lead = int(amt_digits[0]) / 9.0

    base = [
        id_pos,
        file_pos,
        ts_norm,
        dow_norm,
        dom_norm,
        is_whole_dollar,
        is_half_dollar,
        is_mult_100,
        is_mult_1000,
        benford_lead,
        min(1.0, line_count / 6.0),
    ]
    if not include_memo:
        return base

    m_len = len(memo)
    words = _WORD_RE.findall(memo.lower())
    n_words = len(words)
    digit_ratio = sum(1 for ch in memo if ch.isdigit()) / max(1, m_len)
    upper_ratio = sum(1 for ch in memo if ch.isupper()) / max(1, m_len)

    buckets = [0.0] * 12
    for w in words:
        h = int.from_bytes(hashlib.md5(w.encode("utf-8"), usedforsecurity=False).digest()[:2], "big") % 12
        buckets[h] = 1.0

    return [
        *base,
        min(1.0, m_len / 100.0),
        min(1.0, n_words / 15.0),
        digit_ratio,
        upper_ratio,
        *buckets,
    ]


def _sigmoid(z: float) -> float:
    if z >= 0:
        ez = math.exp(-min(z, 40.0))
        return 1.0 / (1.0 + ez)
    ez = math.exp(max(z, -40.0))
    return ez / (1.0 + ez)


def _train_predict_logreg(
    x_train: list[list[float]],
    y_train: list[int],
    x_test: list[list[float]],
    l2: float = 1.0,
    epochs: int = 180,
    lr: float = 0.25,
) -> list[float]:
    """Train class-weighted L2 logistic regression in pure Python and return test probabilities."""
    if not x_train or not x_test:
        return [0.5] * len(x_test)
    d = len(x_train[0])
    means = [0.0] * d
    stds = [1.0] * d
    n = len(x_train)
    for j in range(d):
        m = sum(row[j] for row in x_train) / n
        means[j] = m
        var = sum((row[j] - m) ** 2 for row in x_train) / max(1, n)
        stds[j] = math.sqrt(var) if var > 1e-9 else 1.0

    xt = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_train]
    xe = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_test]

    n_pos = max(1, sum(y_train))
    n_neg = max(1, n - n_pos)
    w_pos = n / (2.0 * n_pos)
    w_neg = n / (2.0 * n_neg)

    weights = [0.0] * d
    bias = 0.0

    for ep in range(epochs):
        step = lr / (1.0 + 0.015 * ep)
        grad_w = [0.0] * d
        grad_b = 0.0
        for row, y in zip(xt, y_train):
            z = bias + sum(weights[j] * row[j] for j in range(d))
            p = _sigmoid(z)
            sample_w = w_pos if y == 1 else w_neg
            err = (p - y) * sample_w
            grad_b += err
            for j in range(d):
                grad_w[j] += err * row[j]
        bias -= step * (grad_b / n)
        for j in range(d):
            weights[j] -= step * ((grad_w[j] / n) + (l2 / n) * weights[j])

    return [_sigmoid(bias + sum(weights[j] * row[j] for j in range(d))) for row in xe]


def _roc_auc(y_true: list[int], scores: list[float]) -> float:
    """Compute exact Mann-Whitney ROC-AUC in pure Python."""
    pairs = sorted(zip(scores, y_true), key=lambda x: x[0])
    n_pos = sum(y_true)
    n_neg = len(y_true) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    rank_sum_pos = 0.0
    i = 0
    n = len(pairs)
    while i < n:
        j = i
        while j + 1 < n and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        avg_rank = 0.5 * (i + 1 + j + 1)
        for k in range(i, j + 1):
            if pairs[k][1] == 1:
                rank_sum_pos += avg_rank
        i = j + 1
    return (rank_sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


def run_artifact_classifier(
    entry_records: list[dict[str, Any]],
    planted_entry_nos: set[str],
    planted_group_by_entry: dict[str, int] | None = None,
    seed: int = 0,
) -> dict[str, Any]:
    """Run group-aware k-fold CV artifact test separating planted vs background entries."""
    pos_items: list[tuple[int, list[float]]] = []
    pos_sources: Counter[str] = Counter()
    neg_by_source: dict[str, list[list[float]]] = defaultdict(list)
    pos_unstrat: list[tuple[int, list[float]]] = []
    neg_unstrat_all: list[list[float]] = []

    total_entries = len(entry_records)
    if total_entries == 0 or not planted_entry_nos:
        return {"balanced_accuracy": 0.5, "roc_auc": 0.5, "positives": 0, "negatives_sampled": 0}

    total_rows = entry_records[-1]["first_row"] + entry_records[-1]["line_count"]
    min_ord = min(r["post_date"].toordinal() for r in entry_records)
    max_ord = max(r["post_date"].toordinal() for r in entry_records)
    span_ord = max(1, max_ord - min_ord)
    gmap = planted_group_by_entry or {}

    for idx, rec in enumerate(entry_records):
        feats_full = _entry_features(
            entry_idx=idx,
            total_entries=total_entries,
            first_row_idx=rec["first_row"],
            total_rows=total_rows,
            entry_no=rec["entry_no"],
            post_date=rec["post_date"],
            min_ord=min_ord,
            span_ord=span_ord,
            memo=rec["memo"],
            total_debit=rec["debit"],
            line_count=rec["line_count"],
            include_memo=True,
        )
        feats_nomemo = _entry_features(
            entry_idx=idx,
            total_entries=total_entries,
            first_row_idx=rec["first_row"],
            total_rows=total_rows,
            entry_no=rec["entry_no"],
            post_date=rec["post_date"],
            min_ord=min_ord,
            span_ord=span_ord,
            memo=rec["memo"],
            total_debit=rec["debit"],
            line_count=rec["line_count"],
            include_memo=False,
        )
        if rec["entry_no"] in planted_entry_nos:
            gid = gmap.get(rec["entry_no"], idx)
            pos_items.append((gid, feats_full))
            pos_sources[rec["source"]] += 1
            pos_unstrat.append((gid, feats_nomemo))
        else:
            neg_by_source[rec["source"]].append(feats_full)
            neg_unstrat_all.append(feats_nomemo)

    rng = random.Random(seed + 777)
    neg_rows: list[list[float]] = []
    for src, p_cnt in sorted(pos_sources.items()):
        pool = neg_by_source.get(src, [])
        take = min(len(pool), p_cnt * 4)
        if take > 0:
            neg_rows.extend(rng.sample(pool, k=take))

    rng.shuffle(neg_rows)

    distinct_gids = sorted({g for g, _ in pos_items})
    rng.shuffle(distinct_gids)
    k_folds = min(ARTIFACT_CV_FOLDS, len(distinct_gids))
    if k_folds < 2 or not neg_rows:
        return {"balanced_accuracy": 0.5, "roc_auc": 0.5, "positives": len(pos_items), "negatives_sampled": len(neg_rows)}

    fold_by_gid = {gid: i % k_folds for i, gid in enumerate(distinct_gids)}

    def eval_cv(p_grouped: list[tuple[int, list[float]]], n_list: list[list[float]]) -> tuple[float, float, float, float]:
        all_y: list[int] = []
        all_scores: list[float] = []
        for f_idx in range(k_folds):
            p_te = [r for g, r in p_grouped if fold_by_gid[g] == f_idx]
            p_tr = [r for g, r in p_grouped if fold_by_gid[g] != f_idx]
            n_te = [r for i, r in enumerate(n_list) if i % k_folds == f_idx]
            n_tr = [r for i, r in enumerate(n_list) if i % k_folds != f_idx]
            if not p_te or not n_te:
                continue
            probs = _train_predict_logreg(p_tr + n_tr, [1] * len(p_tr) + [0] * len(n_tr), p_te + n_te)
            all_y.extend([1] * len(p_te) + [0] * len(n_te))
            all_scores.extend(probs)
        tp = sum(1 for y, s in zip(all_y, all_scores) if y == 1 and s >= 0.5)
        fn = sum(1 for y, s in zip(all_y, all_scores) if y == 1 and s < 0.5)
        tn = sum(1 for y, s in zip(all_y, all_scores) if y == 0 and s < 0.5)
        fp = sum(1 for y, s in zip(all_y, all_scores) if y == 0 and s >= 0.5)
        tpr_v = tp / max(1, tp + fn)
        tnr_v = tn / max(1, tn + fp)
        return round(0.5 * (tpr_v + tnr_v), 4), round(_roc_auc(all_y, all_scores), 4), round(tpr_v, 4), round(tnr_v, 4)

    bal_acc, auc, tpr, tnr = eval_cv(pos_items, neg_rows)
    neg_unstrat_sample = rng.sample(neg_unstrat_all, k=min(len(neg_unstrat_all), len(pos_unstrat) * 4))
    unstrat_acc, unstrat_auc, _, _ = eval_cv(pos_unstrat, neg_unstrat_sample)

    return {
        "balanced_accuracy": bal_acc,
        "roc_auc": auc,
        "global_position_roundness_accuracy": unstrat_acc,
        "global_position_roundness_auc": unstrat_auc,
        "tpr": tpr,
        "tnr": tnr,
        "positives": len(pos_items),
        "negatives_sampled": len(neg_rows),
        "threshold_max": ARTIFACT_ACCURACY_MAX,
    }


def validate_case(case_dir: str | Path, practice_dir: Path = DEFAULT_PRACTICE_DIR) -> dict[str, Any]:
    """Run all GYM_CONTRACT.md, governance consistency, and artifact checks on ``case_dir``."""
    cdir = Path(case_dir).resolve()
    errors: list[str] = []
    warnings: list[str] = []

    case_json_path = cdir / "case.json"
    truth_json_path = cdir / "truth.json"
    ledger_path = cdir / "ledger.csv.gz"
    records_dir = cdir / "records"
    docs_dir = cdir / "documents"
    manifest_path = docs_dir / "manifest.json"

    for req_p in (case_json_path, truth_json_path, ledger_path, records_dir, docs_dir, manifest_path):
        if not req_p.exists():
            errors.append(f"Missing required path: {req_p.name}")
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings}

    case_meta = json.loads(case_json_path.read_text(encoding="utf-8"))
    truth = json.loads(truth_json_path.read_text(encoding="utf-8"))
    manifest: dict[str, list[dict[str, str]]] = json.loads(manifest_path.read_text(encoding="utf-8"))

    for k in ("generator", "seed", "company", "fiscal_year", "ledger_lines", "planted_culprits", "planted_lookalikes"):
        if k not in case_meta:
            errors.append(f"case.json missing key: {k}")

    culprits = truth.get("culprits", [])
    lookalikes = truth.get("lookalikes", [])
    if case_meta.get("planted_culprits") != len(culprits):
        errors.append(f"planted_culprits mismatch: case.json={case_meta.get('planted_culprits')} vs truth={len(culprits)}")
    if case_meta.get("planted_lookalikes") != len(lookalikes):
        errors.append(f"planted_lookalikes mismatch: case.json={case_meta.get('planted_lookalikes')} vs truth={len(lookalikes)}")
    if len(lookalikes) < len(culprits):
        errors.append(f"Contract requires lookalikes >= culprits ({len(lookalikes)} < {len(culprits)})")

    idx_path = records_dir / "index.csv"
    if not idx_path.exists():
        errors.append("Missing records/index.csv")
    else:
        with idx_path.open("r", encoding="utf-8") as fh:
            idx_rows = list(csv.DictReader(fh))
            fh.seek(0)
            raw_hdr = next(csv.reader(fh))
            if raw_hdr != ["path", "kind", "subject ids", "title"]:
                errors.append(f"records/index.csv header mismatch: {raw_hdr}")
        indexed_paths = {r["path"] for r in idx_rows}
        for r_rel in indexed_paths:
            if not (records_dir / r_rel).exists():
                errors.append(f"Indexed record missing on disk: {r_rel}")
        actual_rec_files = {
            p.relative_to(records_dir).as_posix()
            for p in records_dir.rglob("*")
            if p.is_file() and p.name != "index.csv"
        }
        unindexed = actual_rec_files - indexed_paths
        if unindexed:
            errors.append(f"Unindexed files in records/: {sorted(unindexed)[:5]}")

    for r_folder in REQUIRED_RECORDS_DIRS:
        if not (records_dir / r_folder).is_dir():
            errors.append(f"Missing required records subfolder: {r_folder}")

    _, staff_rows = parse_metadata_csv(records_dir / "company/staff-directory.csv")
    _, sup_rows = parse_metadata_csv(records_dir / "company/supplier-list.csv")
    _, cust_rows = parse_metadata_csv(records_dir / "company/customer-list.csv")
    _, auth_rows = parse_metadata_csv(records_dir / "company/authority-matrix.csv")
    _, del_rows = parse_metadata_csv(records_dir / "delegations/all.csv")
    _, coa_rows = parse_metadata_csv(records_dir / "chart_of_accounts/all.csv")

    is_foreign_chart = case_meta.get("chart_mode", "practice") != "practice"
    columns_mode = case_meta.get("columns_mode", "contract")
    date_fmt = str(case_meta.get("ledger_date_format") or "%m/%d/%Y")

    coa_by_code = {r["Account"].strip(): r["Name"].strip() for r in coa_rows if r.get("Account")}
    sorted_coa_codes = sorted(coa_by_code, key=len, reverse=True)

    def resolve_coa_code(acct_text: str) -> str | None:
        raw = acct_text.strip()
        if raw.startswith("Source account "):
            raw = raw[len("Source account ") :]
        if raw in coa_by_code:
            return raw
        for code in sorted_coa_codes:
            if raw == code or raw.startswith(code + " ") or raw.startswith(code + ":") or raw.startswith(code + " -"):
                return code
        return None

    if practice_dir.exists():
        with gzip.open(practice_dir / "ledger.csv.gz", "rt", encoding="utf-8") as p_fh:
            prac_ledger_hdr = next(csv.reader(p_fh))
        if list(LEDGER_COLUMNS) != prac_ledger_hdr:
            errors.append("LEDGER_COLUMNS differs from Practice ledger.csv.gz")

        for csv_rel in (
            "company/staff-directory.csv",
            "company/supplier-list.csv",
            "company/customer-list.csv",
            "company/authority-matrix.csv",
            "company/access-rights.csv",
            "delegations/all.csv",
            "disclosures/all.csv",
            "item_master/list.csv",
            "opening_items/all.csv",
            "share_register/all.csv",
            "tax_filings/all.csv",
            "chart_of_accounts/all.csv",
        ):
            _, p_rows = parse_metadata_csv(practice_dir / "records" / csv_rel)
            _, c_rows = parse_metadata_csv(records_dir / csv_rel)
            if p_rows and c_rows and list(p_rows[0].keys()) != list(c_rows[0].keys()):
                errors.append(f"CSV columns mismatch vs Practice in {csv_rel}: {list(c_rows[0].keys())} != {list(p_rows[0].keys())}")

        _, p_staff = parse_metadata_csv(practice_dir / "records/company/staff-directory.csv")
        _, p_sups = parse_metadata_csv(practice_dir / "records/company/supplier-list.csv")
        p_names = {r["Name"].lower() for r in p_staff} | {r["Name"].lower() for r in p_sups} | {"anron manufacturing, inc."}
        gen_names = {r["Name"].lower() for r in staff_rows} | {r["Name"].lower() for r in sup_rows} | {case_meta["company"].lower()}
        overlap = p_names & gen_names
        if overlap:
            errors.append(f"Forbidden Practice name overlap: {sorted(overlap)[:5]}")

    if is_foreign_chart:
        # 1. Chart of accounts must contain zero Practice codes or names
        leaked_coa_codes = [c for c in coa_by_code if c in PRACTICE_ACCOUNT_CODES]
        leaked_coa_names = [n for n in coa_by_code.values() if n.casefold() in PRACTICE_ACCOUNT_NAMES]
        if leaked_coa_codes:
            errors.append(f"Foreign chart leaked Practice account codes: {leaked_coa_codes[:5]}")
        if leaked_coa_names:
            errors.append(f"Foreign chart leaked Practice account names: {leaked_coa_names[:5]}")

        # 2. Policies must contain zero Practice policy codes
        pol_dir = records_dir / "policy"
        if pol_dir.is_dir():
            for pf in sorted(pol_dir.iterdir()):
                if pf.stem in PRACTICE_POLICY_CODES:
                    errors.append(f"Foreign case leaked Practice policy file: {pf.name}")
                txt = pf.read_text(encoding="utf-8", errors="replace")
                for pcode in PRACTICE_POLICY_CODES:
                    if pcode in txt:
                        errors.append(f"Foreign case leaked Practice policy code {pcode} in {pf.name}")

        # 3. Staff, supplier, customer IDs must not use Practice prefixes
        if any(_PRACTICE_PID_RE.match(r["Person ID"]) for r in staff_rows):
            errors.append("Foreign case leaked Practice Person ID prefix 'p-' in staff-directory.csv")
        if any(r["Supplier ID"].startswith("supplier-") for r in sup_rows):
            errors.append("Foreign case leaked Practice Supplier ID prefix 'supplier-' in supplier-list.csv")
        if any(r["Customer ID"].startswith("customer-") for r in cust_rows):
            errors.append("Foreign case leaked Practice Customer ID prefix 'customer-' in customer-list.csv")

        # 4. Loan statements must reference case chart accounts, not Practice codes/names
        ls_dir = records_dir / "loan_statement"
        if ls_dir.is_dir():
            for lsf in sorted(ls_dir.glob("*.csv")):
                meta, _ = parse_metadata_csv(lsf)
                la = meta.get("Ledger account", "")
                if any(pc in la for pc in PRACTICE_ACCOUNT_CODES):
                    errors.append(f"Foreign case leaked Practice account code in {lsf.name}: {la}")
                if resolve_coa_code(la) is None:
                    errors.append(f"Loan statement {lsf.name} references unknown chart account: {la}")

    staff_by_pid = {r["Person ID"]: r for r in staff_rows}
    staff_emp_nos = {r["Employee no"] for r in staff_rows}
    title_limit: dict[str, float | None] = {}
    for r in auth_rows:
        lim_s = r["Approval limit"].strip()
        title_limit[r["Title"].strip().lower()] = None if lim_s.lower() == "unlimited" else float(lim_s)

    delegations_by_to: dict[str, list[tuple[dt.date, dt.date, float | None]]] = defaultdict(list)
    for d in del_rows:
        _, from_pid = split_person_reference(d["From"])
        _, to_pid = split_person_reference(d["To"])
        vf = _parse_iso_date(d["Valid from"])
        vt = _parse_iso_date(d["Valid to"])
        if from_pid and to_pid and vf and vt:
            from_row = staff_by_pid.get(from_pid)
            eff_lim = title_limit.get(from_row["Title"].lower(), 0.0) if from_row else 0.0
            delegations_by_to[to_pid].append((vf, vt, eff_lim))

    ghost_payroll_entries: set[str] = set()
    authority_override_entries: set[str] = set()
    all_planted_entries: set[str] = set()
    planted_group_by_entry: dict[str, int] = {}
    grp_seq = 0

    for c in culprits:
        grp_seq += 1
        enos = set(c.get("entry_numbers", []))
        all_planted_entries.update(enos)
        for eno in enos:
            planted_group_by_entry[eno] = grp_seq
        if c.get("scheme_family") == "ghost_payroll_kept_leaver":
            ghost_payroll_entries.update(enos)
        if c.get("scheme_family") == "unauthorized_authority_override":
            authority_override_entries.update(enos)
    for la in lookalikes:
        grp_seq += 1
        la_enos = la.get("entry_numbers", [])
        all_planted_entries.update(la_enos)
        for eno in la_enos:
            planted_group_by_entry.setdefault(eno, grp_seq)

    entry_records: list[dict[str, Any]] = []
    entry_map: dict[str, dict[str, Any]] = {}
    row_count = 0
    unbalanced_count = 0
    unlisted_paid_emp_violations: list[str] = []
    planted_ghost_payroll_hits = 0
    authority_violations: list[str] = []
    planted_authority_hits = 0

    fy = int(case_meta["fiscal_year"])
    ledger_open_by_code: dict[str, float] = defaultdict(float)
    ledger_fy_dr_by_code: dict[str, float] = defaultdict(float)
    ledger_fy_cr_by_code: dict[str, float] = defaultdict(float)
    unknown_ledger_accts: set[str] = set()
    leaked_ledger_issues: set[str] = set()

    with gzip.open(ledger_path, "rt", encoding="utf-8") as gz_fh:
        reader = csv.reader(gz_fh)
        hdr = next(reader)
        if columns_mode == "foreign":
            resolved_hdr = resolve_headers(hdr, LEDGER_FIELDS)
            missing_cols = set(LEDGER_COLUMNS) - set(resolved_hdr.keys())
            if missing_cols:
                errors.append(f"Foreign ledger header could not resolve columns: {sorted(missing_cols)}")
            if tuple(hdr) == LEDGER_COLUMNS:
                errors.append("Foreign columns mode unexpectedly emitted unchanged Practice ledger headers")
            col_idx = {canon: hdr.index(resolved_hdr[canon]) for canon in LEDGER_COLUMNS if canon in resolved_hdr}
        else:
            if tuple(hdr) != LEDGER_COLUMNS:
                errors.append(f"Ledger header mismatch: {hdr}")
            col_idx = {canon: i for i, canon in enumerate(LEDGER_COLUMNS)}

        if len(col_idx) == len(LEDGER_COLUMNS):
            i_eno = col_idx["Entry number"]
            i_lid = col_idx["Line ID"]
            i_pdt = col_idx["Posting date"]
            i_src = col_idx["Source"]
            i_doc = col_idx["Document number"]
            i_memo = col_idx["Memo"]
            i_acct = col_idx["Account"]
            i_dr = col_idx["Debit"]
            i_cr = col_idx["Credit"]
            i_prep = col_idx["Preparer"]
            i_app = col_idx["Approver"]
            i_stat = col_idx["Status"]
            i_pid = col_idx["Preparer ID"]
            i_aid = col_idx["Approver ID"]

            for row in reader:
                row_count += 1
                eno = row[i_eno]
                lid = row[i_lid]
                pdate_s = row[i_pdt]
                src = row[i_src]
                doc_no = row[i_doc]
                memo = row[i_memo]
                acct = row[i_acct]
                dr_s = row[i_dr]
                cr_s = row[i_cr]
                prep = row[i_prep]
                app = row[i_app]
                status = row[i_stat]
                prep_id = row[i_pid]
                app_id = row[i_aid]

                dr = float(dr_s) if dr_s else 0.0
                cr = float(cr_s) if cr_s else 0.0
                rec = entry_map.get(eno)
                if rec is None:
                    pdt = _parse_ledger_date(pdate_s, date_fmt)
                    rec = {
                        "entry_no": eno,
                        "first_row": row_count - 1,
                        "post_date": pdt,
                        "source": src,
                        "memo": memo,
                        "debit": 0.0,
                        "credit": 0.0,
                        "line_count": 0,
                        "preparer": prep,
                        "preparer_id": prep_id,
                        "approver": app,
                        "approver_id": app_id,
                    }
                    entry_map[eno] = rec
                    entry_records.append(rec)
                rec["debit"] = round(rec["debit"] + dr, 2)
                rec["credit"] = round(rec["credit"] + cr, 2)
                rec["line_count"] += 1
                if status != "posted":
                    errors.append(f"Unexpected status {status} on {eno}")

                ccode = resolve_coa_code(acct)
                if ccode is None:
                    if len(unknown_ledger_accts) < 5:
                        unknown_ledger_accts.add(acct)
                else:
                    if rec["first_row"] == 0 and "opening balances" in memo.lower():
                        ledger_open_by_code[ccode] = round(ledger_open_by_code[ccode] + dr - cr, 2)
                    elif rec["post_date"].year == fy:
                        if dr:
                            ledger_fy_dr_by_code[ccode] = round(ledger_fy_dr_by_code[ccode] + dr, 2)
                        if cr:
                            ledger_fy_cr_by_code[ccode] = round(ledger_fy_cr_by_code[ccode] + cr, 2)

                if is_foreign_chart and len(leaked_ledger_issues) < 10:
                    if src in PRACTICE_JOURNAL_NAMES:
                        leaked_ledger_issues.add(f"Practice journal name in Source: {src!r}")
                    if acct.startswith("Source account "):
                        leaked_ledger_issues.add(f"Practice 'Source account ' prefix in Account: {acct!r}")
                    if eno.startswith("GJ-"):
                        leaked_ledger_issues.add(f"Practice Entry number prefix 'GJ-': {eno}")
                    if lid.startswith("JEL-"):
                        leaked_ledger_issues.add(f"Practice Line ID prefix 'JEL-': {lid}")
                    if (prep_id and _PRACTICE_PID_RE.match(prep_id)) or (app_id and _PRACTICE_PID_RE.match(app_id)):
                        leaked_ledger_issues.add(f"Practice Person ID prefix 'p-': {prep_id or app_id}")
                    if doc_no.startswith(("PAYSLIP-", "PAYREF-")):
                        leaked_ledger_issues.add(f"Practice document prefix in Document number: {doc_no}")

    if unknown_ledger_accts:
        errors.append(f"Ledger accounts not found in chart_of_accounts/all.csv: {sorted(unknown_ledger_accts)}")
    if leaked_ledger_issues:
        errors.extend(sorted(leaked_ledger_issues))

    # Reconcile annual and monthly trial balances against ledger totals
    tb_dir = records_dir / "trial_balance"
    if tb_dir.is_dir():
        for tb_file in sorted(tb_dir.glob("*.csv")):
            _, tb_rows = parse_metadata_csv(tb_file)
            sum_op = round(sum(float(r["Opening balance"]) for r in tb_rows), 2)
            sum_dr = round(sum(float(r["Debits"]) for r in tb_rows), 2)
            sum_cr = round(sum(float(r["Credits"]) for r in tb_rows), 2)
            sum_cl = round(sum(float(r["Closing balance"]) for r in tb_rows), 2)
            if abs(sum_op) >= 0.05 or abs(sum_dr - sum_cr) >= 0.05 or abs(sum_cl) >= 0.05:
                errors.append(
                    f"Trial balance {tb_file.name} out of balance: op={sum_op:.2f} dr={sum_dr:.2f} cr={sum_cr:.2f} cl={sum_cl:.2f}"
                )
            for r in tb_rows:
                if resolve_coa_code(r["Account"]) is None:
                    errors.append(f"Trial balance {tb_file.name} references unknown account: {r['Account']}")
                    break
        fy_tb_path = tb_dir / f"{fy}.csv"
        if fy_tb_path.is_file():
            _, fy_tb_rows = parse_metadata_csv(fy_tb_path)
            tb_by_code = {resolve_coa_code(r["Account"]): r for r in fy_tb_rows}
            for code in coa_by_code:
                exp_op = round(ledger_open_by_code.get(code, 0.0), 2)
                exp_dr = round(ledger_fy_dr_by_code.get(code, 0.0), 2)
                exp_cr = round(ledger_fy_cr_by_code.get(code, 0.0), 2)
                exp_cl = round(exp_op + exp_dr - exp_cr, 2)
                if exp_op == 0.0 and exp_dr == 0.0 and exp_cr == 0.0 and exp_cl == 0.0:
                    continue
                tb_r = tb_by_code.get(code)
                if tb_r is None:
                    errors.append(f"Annual trial balance missing active ledger account {code}")
                    continue
                if (
                    abs(float(tb_r["Opening balance"]) - exp_op) >= 0.05
                    or abs(float(tb_r["Debits"]) - exp_dr) >= 0.05
                    or abs(float(tb_r["Credits"]) - exp_cr) >= 0.05
                    or abs(float(tb_r["Closing balance"]) - exp_cl) >= 0.05
                ):
                    errors.append(
                        f"Annual trial balance mismatch for {code}: "
                        f"tb=({tb_r['Opening balance']},{tb_r['Debits']},{tb_r['Credits']},{tb_r['Closing balance']}) "
                        f"vs ledger=({exp_op:.2f},{exp_dr:.2f},{exp_cr:.2f},{exp_cl:.2f})"
                    )

    if row_count != case_meta.get("ledger_lines"):
        errors.append(f"Ledger line count {row_count} != case.json {case_meta.get('ledger_lines')}")

    for rec in entry_records:
        eno = rec["entry_no"]
        if abs(rec["debit"] - rec["credit"]) >= 0.005 or rec["debit"] <= 0:
            unbalanced_count += 1
            if unbalanced_count <= 5:
                errors.append(f"Unbalanced entry {eno}: debit={rec['debit']:.2f} credit={rec['credit']:.2f}")

        if rec["memo"].startswith(("Payroll ", "Expense claim ")):
            m_emp = _EMP_MEMO_RE.search(rec["memo"])
            if m_emp:
                emp_no = m_emp.group(1)
                if emp_no not in staff_emp_nos:
                    if eno in ghost_payroll_entries:
                        planted_ghost_payroll_hits += 1
                    else:
                        unlisted_paid_emp_violations.append(f"{eno} (emp {emp_no})")

        aid = rec["approver_id"]
        if aid:
            s_row = staff_by_pid.get(aid)
            if s_row is None:
                authority_violations.append(f"{eno}: unknown approver {aid}")
            else:
                lim = title_limit.get(s_row["Title"].lower(), 0.0)
                covered = lim is None or lim >= rec["debit"] - 0.01
                if not covered:
                    pdt = rec["post_date"]
                    for vf, vt, d_lim in delegations_by_to.get(aid, ()):
                        if vf <= pdt <= vt and (d_lim is None or d_lim >= rec["debit"] - 0.01):
                            covered = True
                            break
                if not covered:
                    if eno in authority_override_entries:
                        planted_authority_hits += 1
                    else:
                        authority_violations.append(
                            f"{eno}: {s_row['Name']} ({s_row['Title']}, limit={lim}) approved {rec['debit']:.2f}"
                        )

    if unlisted_paid_emp_violations:
        errors.append(f"Unplanted paid employees missing from staff-directory: {unlisted_paid_emp_violations[:5]}")
    if authority_violations:
        errors.append(f"Unplanted authority matrix breaches: {authority_violations[:5]}")

    doc_chart_errors: list[str] = []
    for eno_key, doc_items in manifest.items():
        if eno_key not in entry_map:
            errors.append(f"Manifest entry {eno_key} does not exist in ledger")
        edir = docs_dir / eno_key
        manifest_fns = set()
        for ditem in doc_items:
            fn = ditem.get("filename", "")
            manifest_fns.add(fn)
            fp = edir / fn
            if not fp.is_file() or fp.stat().st_size == 0:
                errors.append(f"Missing or empty document file: {eno_key}/{fn}")
                continue
            if is_foreign_chart and len(doc_chart_errors) < 8:
                if fn.startswith(("payee_setup-ACCT-", "account_holder-ACCT-")):
                    doc_chart_errors.append(f"Foreign case leaked Practice bank prefix 'ACCT-' in {eno_key}/{fn}")
                if fn.startswith("journal_voucher-") and fn.endswith(".csv"):
                    _, jv_rows = parse_metadata_csv(fp)
                    for jvr in jv_rows:
                        acct_v = (jvr.get("Account") or "").strip()
                        if not acct_v or acct_v == "Total":
                            continue
                        if resolve_coa_code(acct_v) is None:
                            doc_chart_errors.append(f"Journal voucher {eno_key}/{fn} uses non-chart account: {acct_v}")
                            break
        if edir.is_dir():
            disk_fns = {p.name for p in edir.iterdir() if p.is_file()}
            if disk_fns != manifest_fns:
                errors.append(f"Manifest/disk mismatch in {eno_key}: extra={disk_fns - manifest_fns}")
    if doc_chart_errors:
        errors.extend(doc_chart_errors)

    for c in culprits:
        if c["employee_id"] not in staff_emp_nos:
            errors.append(f"Culprit {c['person']} ({c['employee_id']}) missing from staff-directory")
        doc_types_found: set[str] = set()
        for eno in c["entry_numbers"]:
            if eno not in entry_map:
                errors.append(f"Culprit {c['person']} entry {eno} missing from ledger")
            if eno not in manifest or not manifest[eno]:
                errors.append(f"Culprit {c['person']} entry {eno} has no document bundle in manifest")
            else:
                doc_types_found.update(d["document_type"] for d in manifest[eno])
        missing_pt = set(c["proving_document_types"]) - doc_types_found
        if missing_pt:
            errors.append(f"Culprit {c['person']} missing proving_document_types: {sorted(missing_pt)}")

    for la in lookalikes:
        if la["employee_id"] not in staff_emp_nos:
            errors.append(f"Lookalike {la['person']} ({la['employee_id']}) missing from staff-directory")
        doc_types_found = set()
        for eno in la["entry_numbers"]:
            if eno not in entry_map:
                errors.append(f"Lookalike {la['person']} entry {eno} missing from ledger")
            if eno not in manifest or not manifest[eno]:
                errors.append(f"Lookalike {la['person']} entry {eno} has no document bundle in manifest")
            else:
                doc_types_found.update(d["document_type"] for d in manifest[eno])
        missing_ct = set(la["clearing_document_types"]) - doc_types_found
        if missing_ct:
            errors.append(f"Lookalike {la['person']} missing clearing_document_types: {sorted(missing_ct)}")

    artifact_res = run_artifact_classifier(
        entry_records,
        all_planted_entries,
        planted_group_by_entry=planted_group_by_entry,
        seed=int(case_meta["seed"]),
    )
    if artifact_res["balanced_accuracy"] > ARTIFACT_ACCURACY_MAX:
        errors.append(
            f"Artifact classifier separated planted entries: balanced_accuracy={artifact_res['balanced_accuracy']:.4f} > {ARTIFACT_ACCURACY_MAX}"
        )

    return {
        "ok": len(errors) == 0,
        "case_dir": str(cdir),
        "company": case_meta["company"],
        "fiscal_year": case_meta["fiscal_year"],
        "ledger_lines": row_count,
        "unique_entries": len(entry_records),
        "manifest_bundles": len(manifest),
        "planted_culprits": len(culprits),
        "planted_lookalikes": len(lookalikes),
        "planted_ghost_payroll_entries": planted_ghost_payroll_hits,
        "planted_authority_override_entries": planted_authority_hits,
        "artifact_classifier": artifact_res,
        "errors": errors,
        "warnings": warnings,
    }


def main() -> None:
    """CLI entrypoint for ``python -m forensics.gym.generators.patterns.validate``."""
    parser = argparse.ArgumentParser(description="Validate a generated Audit Clue case against GYM_CONTRACT.md.")
    parser.add_argument("--case", required=True, help="Path to generated case directory")
    parser.add_argument("--practice", default=str(DEFAULT_PRACTICE_DIR), help="Path to Practice dataset for column/name checks")
    args = parser.parse_args()

    res = validate_case(args.case, Path(args.practice))
    print(json.dumps(res, indent=2))
    if not res["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
