"""Anti-artifact guardrail test verifying planted entries have no tell-tale generator artifacts.

Overview:
    Trains a trivial classifier (5-fold cross-validated L2-regularized Logistic
    Regression plus a single-feature best-stump check) on obvious synthetic-generator
    artifact features — file ordering / Entry number sequence position, Line ID rank,
    posting date/weekday, memo length, memo word count, document number length, and
    memo token leakage — and FAILS if the classifier can separate planted culprit/
    look-alike entries from routine background entries within the same accounting source.

Use Cases:
    - Guaranteeing the gym never gives the pipeline an unrealistic shortcut via
      appended IDs, distinct timestamps, giveaway memo wording, or file ordering.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import json
import math
import random
from pathlib import Path

import pytest

from forensics.gym.config import ARTIFACT_CLASSIFIER_MAX_AUC
from forensics.gym.generate_case import generate_case

_FORBIDDEN_MEMO_WORDS = ("fraud", "fake", "planted", "culprit", "suspicious", "kickback", "theft", "illegal", "scheme", "lookalike")


def _roc_auc(y_true: list[int], y_score: list[float]) -> float:
    """Exact Mann-Whitney U ROC-AUC in pure Python."""
    paired = sorted(zip(y_score, y_true), key=lambda x: x[0])
    n_pos = sum(y_true)
    n_neg = len(y_true) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    rank_sum = 0.0
    i = 0
    n = len(paired)
    while i < n:
        j = i + 1
        while j < n and paired[j][0] == paired[i][0]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0
        for k in range(i, j):
            if paired[k][1] == 1:
                rank_sum += avg_rank
        i = j
    return (rank_sum - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)


def _fit_predict_logreg_cv(
    features: list[list[float]],
    labels: list[int],
    *,
    folds: int = 5,
    lr: float = 0.15,
    l2: float = 0.05,
    epochs: int = 80,
    seed: int = 42,
) -> float:
    """5-fold stratified CV L2-regularized logistic regression returning out-of-fold ROC-AUC."""
    n = len(labels)
    d = len(features[0])
    rng = random.Random(seed)
    pos_idx = [i for i, y in enumerate(labels) if y == 1]
    neg_idx = [i for i, y in enumerate(labels) if y == 0]
    rng.shuffle(pos_idx)
    rng.shuffle(neg_idx)

    fold_of = [0] * n
    for idx_pos, i in enumerate(pos_idx):
        fold_of[i] = idx_pos % folds
    for idx_neg, i in enumerate(neg_idx):
        fold_of[i] = idx_neg % folds

    oof_scores = [0.0] * n
    for f in range(folds):
        train_idx = [i for i in range(n) if fold_of[i] != f]
        val_idx = [i for i in range(n) if fold_of[i] == f]

        # Standardize features on train split only
        means = [sum(features[i][j] for i in train_idx) / len(train_idx) for j in range(d)]
        stds = [
            math.sqrt(sum((features[i][j] - means[j]) ** 2 for i in train_idx) / len(train_idx)) or 1.0
            for j in range(d)
        ]

        # Class-balanced weights so rare planted entries get full gradient signal
        n_tr_pos = sum(labels[i] for i in train_idx) or 1
        n_tr_neg = (len(train_idx) - n_tr_pos) or 1
        w_pos = len(train_idx) / (2.0 * n_tr_pos)
        w_neg = len(train_idx) / (2.0 * n_tr_neg)

        weights = [0.0] * d
        bias = 0.0
        for _ in range(epochs):
            grad_w = [0.0] * d
            grad_b = 0.0
            for i in train_idx:
                x = [(features[i][j] - means[j]) / stds[j] for j in range(d)]
                z = bias + sum(weights[j] * x[j] for j in range(d))
                z = max(-20.0, min(20.0, z))
                p = 1.0 / (1.0 + math.exp(-z))
                cw = w_pos if labels[i] == 1 else w_neg
                err = (p - labels[i]) * cw
                grad_b += err
                for j in range(d):
                    grad_w[j] += err * x[j]
            inv_n = 1.0 / len(train_idx)
            bias -= lr * grad_b * inv_n
            for j in range(d):
                weights[j] -= lr * (grad_w[j] * inv_n + l2 * weights[j])

        for i in val_idx:
            x = [(features[i][j] - means[j]) / stds[j] for j in range(d)]
            z = bias + sum(weights[j] * x[j] for j in range(d))
            oof_scores[i] = z

    return _roc_auc(labels, oof_scores)


def evaluate_artifact_leakage(case_dir: Path) -> dict[str, float]:
    """Compute artifact-classifier ROC-AUC across ordering, ID, timestamp, and memo features."""
    truth = json.loads((case_dir / "truth.json").read_text(encoding="utf-8"))
    planted_entries: set[str] = set()
    for c in truth["culprits"]:
        planted_entries.update(c["entry_numbers"])
    for la in truth["lookalikes"]:
        planted_entries.update(la["entry_numbers"])

    # Aggregate ledger rows by Entry number in exact file order
    entries: list[dict[str, object]] = []
    cur_entry = None
    cur_rec: dict[str, object] = {}
    with gzip.open(case_dir / "ledger.csv.gz", "rt", encoding="utf-8") as gz:
        for row_idx, row in enumerate(csv.DictReader(gz)):
            memo_low = row["Memo"].lower()
            for bad in _FORBIDDEN_MEMO_WORDS:
                assert bad not in memo_low, f"Giveaway word {bad!r} leaked into ledger memo: {row['Memo']!r}"

            eno = row["Entry number"]
            if eno != cur_entry:
                if cur_rec:
                    entries.append(cur_rec)
                cur_entry = eno
                cur_rec = {
                    "entry_number": eno,
                    "file_pos": row_idx,
                    "line_id_num": int(row["Line ID"].split("-")[-1]),
                    "posting_date": dt.datetime.strptime(row["Posting date"], "%m/%d/%Y").date(),
                    "source": row["Source"],
                    "doc_len": len(row["Document number"]),
                    "memo_len": len(row["Memo"]),
                    "memo_words": len(row["Memo"].split()),
                    "line_count": 1,
                }
            else:
                cur_rec["line_count"] = int(cur_rec["line_count"]) + 1
        if cur_rec:
            entries.append(cur_rec)

    total_entries = len(entries)
    max_file_pos = max(int(e["file_pos"]) for e in entries) or 1
    max_line_id = max(int(e["line_id_num"]) for e in entries) or 1

    # Restrict to the primary AP / Disbursements / Expense / General / Sales sources
    # where both background and planted activity live, testing purely artifact features:
    # (file_pos_ratio, entry_seq_ratio, line_id_ratio, day_of_year, weekday, doc_len, memo_len, memo_words)
    target_sources = {"Accounts Payable", "Cash Disbursements", "Expense Claims", "General", "Sales"}
    # Balance background within the same sources so classifier cannot just predict "Source == Payroll -> 0"
    by_src_feats: dict[str, list[list[float]]] = {}
    by_src_labels: dict[str, list[int]] = {}
    all_feats: list[list[float]] = []
    all_labels: list[int] = []

    for idx, e in enumerate(entries):
        src = str(e["source"])
        if src not in target_sources:
            continue
        pdate: dt.date = e["posting_date"]  # type: ignore[assignment]
        feat = [
            idx / total_entries,
            int(e["file_pos"]) / max_file_pos,
            int(e["line_id_num"]) / max_line_id,
            pdate.timetuple().tm_yday / 366.0,
            pdate.weekday() / 6.0,
            float(e["doc_len"]),
            float(e["memo_len"]),
            float(e["memo_words"]),
        ]
        label = 1 if str(e["entry_number"]) in planted_entries else 0
        by_src_feats.setdefault(src, []).append(feat)
        by_src_labels.setdefault(src, []).append(label)
        all_feats.append(feat)
        all_labels.append(label)

    results: dict[str, float] = {}
    # 1. Global artifact classifier on ordering / ID / date / memo-length features
    results["global_logreg_auc"] = round(_fit_predict_logreg_cv(all_feats, all_labels), 4)

    # 2. Single-feature best-stump check on ID / file ordering / timestamp features
    for feat_idx, feat_name in (
        (0, "entry_seq_order_auc"),
        (1, "file_position_auc"),
        (2, "line_id_range_auc"),
        (4, "weekday_auc"),
        (5, "doc_len_auc"),
        (6, "memo_len_auc"),
    ):
        vals = [f[feat_idx] for f in all_feats]
        raw_auc = _roc_auc(all_labels, vals)
        results[feat_name] = round(max(raw_auc, 1.0 - raw_auc), 4)

    # 3. Within-source ordering/ID check on AP & Cash Disbursements (largest shared pools)
    for src in ("Accounts Payable", "Cash Disbursements"):
        feats_s = by_src_feats.get(src, [])
        labs_s = by_src_labels.get(src, [])
        if sum(labs_s) >= 5:
            results[f"within_{src.lower().replace(' ', '_')}_auc"] = round(
                _fit_predict_logreg_cv(feats_s, labs_s), 4
            )
    return results


def test_no_tell_tale_generator_artifacts(tmp_path: Path) -> None:
    """Fail if a trivial classifier on ID/ordering/timestamp/memo artifacts separates planted vs background."""
    case_dir = tmp_path / "seed_101"
    generate_case(seed=101, out_dir=case_dir, scale=1)
    metrics = evaluate_artifact_leakage(case_dir)

    for name, auc in metrics.items():
        assert auc <= ARTIFACT_CLASSIFIER_MAX_AUC, (
            f"Artifact leakage detected! Classifier {name} achieved ROC-AUC={auc:.4f} "
            f"(max allowed: {ARTIFACT_CLASSIFIER_MAX_AUC:.2f}). Full metrics: {metrics}"
        )
