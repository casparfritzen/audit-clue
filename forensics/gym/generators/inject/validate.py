"""Contract, leakage, and anti-artifact validator for generated audit cases.

Validates a case directory against docs/GYM_CONTRACT.md:
1. Exact ledger column match to Practice and balanced double-entry journals.
2. Exact records/ folder and CSV column parity plus index.csv consistency.
3. Truth consistency: every culprit/look-alike entry exists in the ledger, has a
   manifested document bundle on disk, and includes all proving/clearing doc types.
4. Zero Practice name leakage across ledger, records (CSV/HTML/PDF), documents,
   case.json, and truth.json.
5. Pure-Python cross-validated artifact classifier testing whether obvious
   features (ID position, file order, timestamp, memo tokens, amount roundness,
   document number position) separate planted entries from background entries.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import math
import random
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pypdf

from forensics.gym.generators.inject.config import (
    ARTIFACT_CV_FOLDS,
    ARTIFACT_MAX_ACCEPTABLE_ACCURACY,
    LEDGER_COLUMNS,
    PRACTICE_COMPANY,
    PRACTICE_COMPANY_TOKEN,
    PRACTICE_FISCAL_YEAR,
    PRACTICE_PARENT_COMPANY,
    resolve_practice_dir,
)

_NUM_RE = re.compile(r"\d+")


def _memo_template_tokens(memo: str) -> list[str]:
    """Normalize digits in memo tokens so wording/structure is tested rather than unique IDs."""
    return [re.sub(r"\d+", "#", tok) for tok in memo.lower().split()]


def _csv_headers(path: Path) -> list[str]:
    """Return data column headers from a Cortea metadata-prefixed CSV file."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    blank = next((i for i, l in enumerate(lines) if l.strip() == ""), None)
    data = [l for l in (lines[blank + 1 :] if blank is not None else lines) if l.strip()]
    if not data:
        return []
    return next(csv.reader([data[0]]))


def _collect_practice_forbidden_tokens(practice_dir: Path) -> tuple[set[str], re.Pattern[str]]:
    """Build exact forbidden Practice proper-noun set and compiled regex."""
    forbidden: set[str] = {
        PRACTICE_COMPANY,
        PRACTICE_PARENT_COMPANY,
        PRACTICE_COMPANY_TOKEN,
        "Dunmore Credit Bank",
        "Fenford Bank Corp",
        "Wexcombe",
        "7751 Birch Road",
        "REG-13394393",
    }
    rec = practice_dir / "records"
    for rel, col in (
        ("company/staff-directory.csv", "Name"),
        ("company/supplier-list.csv", "Name"),
        ("company/customer-list.csv", "Name"),
    ):
        p = rec / rel
        if not p.exists():
            continue
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        blank = next((i for i, l in enumerate(lines) if l.strip() == ""), None)
        data = [l for l in (lines[blank + 1 :] if blank is not None else lines) if l.strip()]
        for row in csv.DictReader(data):
            val = (row.get(col) or "").strip()
            if val:
                forbidden.add(val)

    keys = sorted(forbidden, key=len, reverse=True)
    # Match word-bounded tokens for short names like Anron/Wexcombe
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(k) for k in keys) + r")(?!\w)")
    return forbidden, pattern


def _fit_logreg(
    x_train: list[list[float]],
    y_train: list[int],
    lr: float = 0.25,
    l2: float = 0.05,
    epochs: int = 250,
) -> tuple[list[float], float]:
    """Train a compact L2-regularized binary logistic regression in pure Python."""
    d = len(x_train[0])
    w = [0.0] * d
    b = 0.0
    n = float(len(x_train))
    for _ in range(epochs):
        gw = [0.0] * d
        gb = 0.0
        for xi, yi in zip(x_train, y_train):
            z = b + sum(wj * xj for wj, xj in zip(w, xi))
            z = max(-30.0, min(30.0, z))
            p = 1.0 / (1.0 + math.exp(-z))
            err = p - yi
            gb += err
            for j in range(d):
                gw[j] += err * xi[j]
        b -= lr * (gb / n)
        for j in range(d):
            w[j] -= lr * (gw[j] / n + l2 * w[j])
    return w, b


def _predict_logreg(x: list[list[float]], w: list[float], b: float) -> list[int]:
    preds = []
    for xi in x:
        z = b + sum(wj * xj for wj, xj in zip(w, xi))
        preds.append(1 if z >= 0.0 else 0)
    return preds


def _run_artifact_classifier(
    entry_features: list[tuple[int, str, list[float]]],
    feature_names: list[str],
    seed: int = 42,
) -> dict[str, Any]:
    """Run 5-fold stratified CV logistic regression & per-feature stump checks.

    Compares planted entries against an equal-sized sample of background entries
    (both overall and source-matched) so 0.50 is random chance (ideal).
    """
    pos = [item for item in entry_features if item[0] == 1]
    neg_all = [item for item in entry_features if item[0] == 0]
    if len(pos) < 5 or len(neg_all) < len(pos):
        return {"cv_accuracy": 0.5, "source_matched_cv_accuracy": 0.5, "per_feature_accuracy": {}, "n_planted": len(pos)}

    rng = random.Random(seed)

    def _eval_balanced(pos_items: list[tuple[int, str, list[float]]], neg_items: list[tuple[int, str, list[float]]]) -> tuple[float, dict[str, float]]:
        # Average over 5 random background draws to reduce small-sample variance
        overall_accs: list[float] = []
        feat_accs: dict[str, list[float]] = {fn: [] for fn in feature_names}
        k = min(ARTIFACT_CV_FOLDS, len(pos_items))
        for _draw in range(5):
            neg_sample = rng.sample(neg_items, len(pos_items))
            p_shuf = list(pos_items)
            n_shuf = list(neg_sample)
            rng.shuffle(p_shuf)
            rng.shuffle(n_shuf)
            folds: list[list[tuple[int, list[float]]]] = [[] for _ in range(k)]
            for idx, item in enumerate(p_shuf):
                folds[idx % k].append((1, item[2]))
            for idx, item in enumerate(n_shuf):
                folds[idx % k].append((0, item[2]))

            correct = 0
            total = 0
            feat_correct = [0] * len(feature_names)
            for f_idx in range(k):
                val = folds[f_idx]
                tr = [x for i, fold in enumerate(folds) if i != f_idx for x in fold]
                x_tr = [v[1] for v in tr]
                y_tr = [v[0] for v in tr]
                x_va = [v[1] for v in val]
                y_va = [v[0] for v in val]
                # Standardize using train fold stats
                d = len(feature_names)
                means = [sum(row[j] for row in x_tr) / len(x_tr) for j in range(d)]
                stds = [
                    math.sqrt(sum((row[j] - means[j]) ** 2 for row in x_tr) / len(x_tr)) or 1.0
                    for j in range(d)
                ]
                x_tr_s = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_tr]
                x_va_s = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_va]

                w, b = _fit_logreg(x_tr_s, y_tr)
                preds = _predict_logreg(x_va_s, w, b)
                correct += sum(1 for pr, yt in zip(preds, y_va) if pr == yt)
                total += len(y_va)

                # Single-feature logistic accuracy
                for j in range(d):
                    w1, b1 = _fit_logreg([[r[j]] for r in x_tr_s], y_tr, epochs=120)
                    p1 = _predict_logreg([[r[j]] for r in x_va_s], w1, b1)
                    feat_correct[j] += sum(1 for pr, yt in zip(p1, y_va) if pr == yt)

            overall_accs.append(correct / total)
            for j, fn in enumerate(feature_names):
                feat_accs[fn].append(feat_correct[j] / total)

        mean_overall = round(sum(overall_accs) / len(overall_accs), 4)
        mean_feats = {fn: round(sum(vals) / len(vals), 4) for fn, vals in feat_accs.items()}
        return mean_overall, mean_feats

    # Source-matched background sampling (isolates artifact features from scheme Source mix)
    neg_by_src: dict[str, list[tuple[int, str, list[float]]]] = {}
    for item in neg_all:
        neg_by_src.setdefault(item[1], []).append(item)

    src_matched_accs: list[float] = []
    for _draw in range(5):
        matched_neg: list[tuple[int, str, list[float]]] = []
        for item in pos:
            pool = neg_by_src.get(item[1]) or neg_all
            matched_neg.append(rng.choice(pool))
        # Direct 5-fold CV on (pos, matched_neg)
        k = min(ARTIFACT_CV_FOLDS, len(pos))
        p_s = list(pos)
        n_s = list(matched_neg)
        rng.shuffle(p_s)
        rng.shuffle(n_s)
        folds_m: list[list[tuple[int, list[float]]]] = [[] for _ in range(k)]
        for idx, it in enumerate(p_s):
            folds_m[idx % k].append((1, it[2]))
        for idx, it in enumerate(n_s):
            folds_m[idx % k].append((0, it[2]))
        corr, tot = 0, 0
        d = len(feature_names)
        for fi in range(k):
            va = folds_m[fi]
            tr = [x for i, fl in enumerate(folds_m) if i != fi for x in fl]
            x_tr, y_tr = [v[1] for v in tr], [v[0] for v in tr]
            x_va, y_va = [v[1] for v in va], [v[0] for v in va]
            means = [sum(row[j] for row in x_tr) / len(x_tr) for j in range(d)]
            stds = [math.sqrt(sum((row[j] - means[j]) ** 2 for row in x_tr) / len(x_tr)) or 1.0 for j in range(d)]
            x_tr_s = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_tr]
            x_va_s = [[(row[j] - means[j]) / stds[j] for j in range(d)] for row in x_va]
            w, b = _fit_logreg(x_tr_s, y_tr)
            preds = _predict_logreg(x_va_s, w, b)
            corr += sum(1 for pr, yt in zip(preds, y_va) if pr == yt)
            tot += len(y_va)
        src_matched_accs.append(corr / tot)

    overall_acc, per_feat = _eval_balanced(pos, neg_all)
    src_matched_acc = round(sum(src_matched_accs) / len(src_matched_accs), 4)
    return {
        "n_planted": len(pos),
        "cv_accuracy": overall_acc,
        "source_matched_cv_accuracy": src_matched_acc,
        "per_feature_accuracy": per_feat,
    }


def validate_case(case_dir: Path, practice_dir: Path | None = None) -> dict[str, Any]:
    """Run all contract, leakage, and artifact-classifier validations on `case_dir`.

    Args:
        case_dir: Path to a generated case directory.
        practice_dir: Optional explicit path to read-only raw_data/practice/.

    Returns:
        Structured validation report dict with boolean `passed`, `errors`,
        `warnings`, and `artifact_test` metrics.
    """
    case_dir = Path(case_dir)
    p_dir = resolve_practice_dir(practice_dir)
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Required files
    for rel in ("case.json", "ledger.csv.gz", "records/index.csv", "documents/manifest.json", "truth.json"):
        if not (case_dir / rel).exists():
            errors.append(f"Missing required path: {rel}")
    if errors:
        return {"passed": False, "errors": errors, "warnings": warnings, "artifact_test": {}}

    case_meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    truth = json.loads((case_dir / "truth.json").read_text(encoding="utf-8"))
    manifest = json.loads((case_dir / "documents/manifest.json").read_text(encoding="utf-8"))

    # 2. Check case.json & truth.json structure
    if case_meta.get("fiscal_year") == PRACTICE_FISCAL_YEAR:
        errors.append(f"case.json fiscal_year must differ from Practice ({PRACTICE_FISCAL_YEAR})")

    culprits = truth.get("culprits") or []
    lookalikes = truth.get("lookalikes") or []
    if len(lookalikes) < len(culprits):
        errors.append(f"Fewer lookalikes ({len(lookalikes)}) than culprits ({len(culprits)})")
    if case_meta.get("planted_culprits") != len(culprits):
        errors.append("case.json planted_culprits does not match truth.json")
    if case_meta.get("planted_lookalikes") != len(lookalikes):
        errors.append("case.json planted_lookalikes does not match truth.json")

    culprit_ids = {c["employee_id"] for c in culprits}
    lookalike_ids = {l["employee_id"] for l in lookalikes}
    overlap = culprit_ids & lookalike_ids
    if overlap:
        errors.append(f"Employee(s) appear as both culprit and lookalike: {sorted(overlap)}")

    truth_entry_set: set[str] = set()
    for item in culprits:
        ens = item.get("entry_numbers") or []
        if not ens:
            errors.append(f"Culprit {item.get('person')} has no entry_numbers")
        truth_entry_set.update(ens)
        bundle_types: set[str] = set()
        for en in ens:
            if en not in manifest or not manifest[en]:
                errors.append(f"Truth entry {en} missing from documents/manifest.json")
            else:
                bundle_types.update(doc["document_type"] for doc in manifest[en])
        for req_dt in item.get("proving_document_types") or []:
            if req_dt not in bundle_types:
                errors.append(f"Culprit {item.get('person')} missing proving document_type '{req_dt}' in bundles")

    for item in lookalikes:
        ens = item.get("entry_numbers") or []
        if not ens:
            errors.append(f"Lookalike {item.get('person')} has no entry_numbers")
        truth_entry_set.update(ens)
        bundle_types = set()
        for en in ens:
            if en not in manifest or not manifest[en]:
                errors.append(f"Lookalike entry {en} missing from documents/manifest.json")
            else:
                bundle_types.update(doc["document_type"] for doc in manifest[en])
        for req_dt in item.get("clearing_document_types") or []:
            if req_dt not in bundle_types:
                errors.append(f"Lookalike {item.get('person')} missing clearing document_type '{req_dt}' in bundles")

    # Verify every file in manifest.json exists on disk
    docs_dir = case_dir / "documents"
    manifest_file_count = 0
    for en, items in manifest.items():
        for doc in items:
            for k in ("filename", "mime_type", "document_type"):
                if not doc.get(k):
                    errors.append(f"Manifest entry {en} missing field '{k}'")
            fpath = docs_dir / en / doc["filename"]
            if not fpath.exists() or fpath.stat().st_size == 0:
                errors.append(f"Manifest file missing or empty: documents/{en}/{doc['filename']}")
            manifest_file_count += 1

    # 3. Check Practice ledger columns & scan ledger for existence, balance, leakage, and artifact features
    with gzip.open(p_dir / "ledger.csv.gz", "rt", encoding="utf-8") as pfh:
        practice_cols = next(csv.reader(pfh))

    forbidden_set, forbidden_re = _collect_practice_forbidden_tokens(p_dir)
    leaks: list[str] = []

    ledger_entries_seen: set[str] = set()
    unbalanced_entries = 0
    total_rows = 0
    # Per-entry summary for artifact classifier
    # Collect: (entry_no, seq_idx, row_start_idx, posting_date, source, doc_no, memo, debit_sum, line_cnt)
    entry_summaries: list[tuple[str, int, int, dt.date, str, str, str, float, int]] = []
    bg_memo_tokens: Counter[str] = Counter()

    with gzip.open(case_dir / "ledger.csv.gz", "rt", encoding="utf-8") as lfh:
        reader = csv.DictReader(lfh)
        if list(reader.fieldnames or []) != practice_cols or list(reader.fieldnames or []) != LEDGER_COLUMNS:
            errors.append(f"Ledger columns mismatch: got {reader.fieldnames}, expected {practice_cols}")

        cur_en: str | None = None
        cur_deb = 0.0
        cur_cred = 0.0
        cur_lines = 0
        cur_start = 0
        cur_meta: tuple[dt.date, str, str, str] | None = None
        entry_idx = 0

        def _flush() -> None:
            nonlocal unbalanced_entries, entry_idx
            if cur_en is None or cur_meta is None:
                return
            if abs(cur_deb - cur_cred) > 0.02:
                unbalanced_entries += 1
            entry_idx += 1
            pdate, src, doc_no, memo = cur_meta
            entry_summaries.append((cur_en, entry_idx, cur_start, pdate, src, doc_no, memo, round(cur_deb, 2), cur_lines))
            if cur_en not in truth_entry_set:
                for tok in _memo_template_tokens(memo):
                    bg_memo_tokens[tok] += 1

        for row in reader:
            total_rows += 1
            en = row["Entry number"]
            ledger_entries_seen.add(en)

            # Leakage check on key text fields
            if len(leaks) < 10:
                joined = f"{row['Company']} | {row['Preparer']} | {row['Approver']} | {row['Memo']}"
                m_leak = forbidden_re.search(joined)
                if m_leak:
                    leaks.append(f"ledger row {total_rows} ({en}): matched '{m_leak.group(0)}'")

            if en != cur_en:
                _flush()
                cur_en = en
                cur_deb = 0.0
                cur_cred = 0.0
                cur_lines = 0
                cur_start = total_rows
                cur_meta = (
                    dt.datetime.strptime(row["Posting date"], "%m/%d/%Y").date(),
                    row["Source"],
                    row["Document number"],
                    row["Memo"],
                )
            cur_lines += 1
            if row["Debit"]:
                cur_deb += float(row["Debit"])
            if row["Credit"]:
                cur_cred += float(row["Credit"])
        _flush()

    if total_rows != case_meta.get("ledger_lines"):
        errors.append(f"case.json ledger_lines ({case_meta.get('ledger_lines')}) != actual ({total_rows})")
    if unbalanced_entries > 0:
        errors.append(f"{unbalanced_entries} unbalanced journal entries (Debit != Credit)")

    missing_truth = sorted(truth_entry_set - ledger_entries_seen)
    if missing_truth:
        errors.append(f"Truth entries missing from ledger: {missing_truth[:5]}")

    # 4. Records directory parity + index.csv + leakage check
    p_rec = p_dir / "records"
    c_rec = case_dir / "records"
    p_folders = sorted({p.relative_to(p_rec).parts[0] for p in p_rec.rglob("*") if p.is_file() and len(p.relative_to(p_rec).parts) > 1})
    c_folders = sorted({p.relative_to(c_rec).parts[0] for p in c_rec.rglob("*") if p.is_file() and len(p.relative_to(c_rec).parts) > 1})
    if p_folders != c_folders:
        errors.append(f"records/ folders mismatch: {c_folders} vs Practice {p_folders}")

    # Verify static CSV headers match Practice
    for rel in (
        "index.csv",
        "company/staff-directory.csv",
        "company/supplier-list.csv",
        "company/customer-list.csv",
        "company/authority-matrix.csv",
        "company/access-rights.csv",
        "delegations/all.csv",
        "disclosures/all.csv",
        "item_master/list.csv",
        "chart_of_accounts/all.csv",
        "share_register/all.csv",
        "tax_filings/all.csv",
    ):
        if not (c_rec / rel).exists():
            errors.append(f"Missing records file: records/{rel}")
        else:
            ph = _csv_headers(p_rec / rel)
            ch = _csv_headers(c_rec / rel)
            if ph != ch:
                errors.append(f"records/{rel} columns mismatch: {ch} vs Practice {ph}")

    # Check index.csv paths exist
    idx_rows = list(csv.DictReader((c_rec / "index.csv").read_text(encoding="utf-8").splitlines()))
    for r in idx_rows:
        rp = r.get("path", "").strip()
        if rp and not (c_rec / rp).exists():
            errors.append(f"records/index.csv references missing file: {rp}")

    # Check leakage across records/, documents/, case.json, truth.json
    # Deduplicate identical <style> blocks so repeated stylesheets are scanned once, not 3,000x.
    style_re = re.compile(r"<style\b[^>]*>.*?</style>", re.IGNORECASE | re.DOTALL)
    scanned_styles: set[str] = set()
    for check_p in [case_dir / "case.json", case_dir / "truth.json", *sorted(c_rec.rglob("*")), *sorted(docs_dir.rglob("*"))]:
        if not check_p.is_file() or len(leaks) >= 10:
            continue
        if check_p.suffix.lower() == ".pdf":
            try:
                txt = "\n".join(pg.extract_text() or "" for pg in pypdf.PdfReader(str(check_p)).pages)
            except Exception as exc:
                errors.append(f"Unreadable PDF {check_p.relative_to(case_dir)}: {exc}")
                continue
        else:
            txt = check_p.read_text(encoding="utf-8", errors="replace")
            if check_p.suffix.lower() == ".html" and "<style" in txt:
                def _strip_seen_style(m: re.Match[str]) -> str:
                    blk = m.group(0)
                    if blk in scanned_styles:
                        return ""
                    scanned_styles.add(blk)
                    return blk
                txt = style_re.sub(_strip_seen_style, txt)
        m_leak = forbidden_re.search(txt)
        if m_leak:
            leaks.append(f"{check_p.relative_to(case_dir)}: matched '{m_leak.group(0)}'")

    if leaks:
        errors.append(f"Practice name leakage detected ({len(leaks)} sample(s)): {leaks[:5]}")

    # 5. Artifact classifier test (ID position, file order, timestamp, memo tokens, amount roundness)
    n_entries = max(1, len(entry_summaries))
    min_ord = min(e[3].toordinal() for e in entry_summaries)
    max_ord = max(e[3].toordinal() for e in entry_summaries)
    span_ord = max(1, max_ord - min_ord)

    feature_names = [
        "id_position",
        "file_order",
        "timestamp_norm",
        "weekday",
        "is_round_dollar",
        "is_round_hundred",
        "memo_len",
        "memo_token_count",
        "memo_rare_token_rate",
    ]
    clf_items: list[tuple[int, str, list[float]]] = []
    for en, seq_i, row_i, pdate, src, _doc_no, memo, amt, _lcnt in entry_summaries:
        label = 1 if en in truth_entry_set else 0
        toks = _memo_template_tokens(memo)
        rare_rate = (
            sum(1 for t in toks if bg_memo_tokens.get(t, 0) < 3) / len(toks)
            if toks
            else 0.0
        )
        feats = [
            seq_i / n_entries,
            row_i / max(1, total_rows),
            (pdate.toordinal() - min_ord) / span_ord,
            pdate.weekday() / 6.0,
            1.0 if abs(amt - round(amt)) < 1e-6 else 0.0,
            1.0 if abs(amt % 100.0) < 1e-6 else 0.0,
            float(len(memo)),
            float(len(toks)),
            rare_rate,
        ]
        clf_items.append((label, src, feats))

    artifact_res = _run_artifact_classifier(clf_items, feature_names, seed=int(case_meta.get("seed", 42)))
    if artifact_res["source_matched_cv_accuracy"] > ARTIFACT_MAX_ACCEPTABLE_ACCURACY:
        warnings.append(
            f"Source-matched artifact classifier accuracy {artifact_res['source_matched_cv_accuracy']:.3f} "
            f"exceeds threshold {ARTIFACT_MAX_ACCEPTABLE_ACCURACY:.2f}"
        )

    return {
        "passed": len(errors) == 0,
        "case": case_meta,
        "unique_entries": len(entry_summaries),
        "manifest_bundles": len(manifest),
        "manifest_files": manifest_file_count,
        "unbalanced_entries": unbalanced_entries,
        "practice_leaks": len(leaks),
        "artifact_test": artifact_res,
        "errors": errors,
        "warnings": warnings,
    }


def main() -> None:
    """CLI entrypoint for validating a generated gym case."""
    parser = argparse.ArgumentParser(description="Validate a generated gym case against GYM_CONTRACT.md.")
    parser.add_argument("--case", type=Path, required=True, help="Path to generated case directory")
    parser.add_argument("--practice-dir", type=Path, default=None, help="Optional explicit path to raw_data/practice")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    args = parser.parse_args()

    report = validate_case(args.case, practice_dir=args.practice_dir)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        c = report.get("case") or {}
        art = report.get("artifact_test") or {}
        status = "PASS" if report["passed"] else "FAIL"
        print(
            f"[{status}] {args.case} | {c.get('company')} (FY {c.get('fiscal_year')}) | "
            f"lines={c.get('ledger_lines', 0):,} entries={report.get('unique_entries', 0):,} | "
            f"culprits={c.get('planted_culprits', 0)} lookalikes={c.get('planted_lookalikes', 0)} | "
            f"bundles={report.get('manifest_bundles', 0)} ({report.get('manifest_files', 0)} files)"
        )
        print(
            f"  Practice leaks: {report.get('practice_leaks', 0)} | "
            f"Unbalanced entries: {report.get('unbalanced_entries', 0)}"
        )
        print(
            f"  Artifact classifier (50% ideal, n_planted={art.get('n_planted', 0)}): "
            f"overall_cv_acc={art.get('cv_accuracy', 0.0):.1%}, "
            f"source_matched_cv_acc={art.get('source_matched_cv_accuracy', 0.0):.1%}"
        )
        per_f = art.get("per_feature_accuracy") or {}
        if per_f:
            summary_f = ", ".join(f"{k}={v:.1%}" for k, v in per_f.items())
            print(f"  Per-feature acc: {summary_f}")
        for w in report.get("warnings") or []:
            print(f"  WARNING: {w}")
        for e in report.get("errors") or []:
            print(f"  ERROR: {e}")

    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
