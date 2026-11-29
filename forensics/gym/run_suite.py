"""Evaluate the fixed Gym suite in isolated processes and emit one JSON scorecard."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from forensics.gym.config import DEFAULT_DOCUMENT_CAP, EXTERNAL_HOLDOUT, JUDGE_POLICY_VERSION, PROJECT_ROOT, SUITE_CACHE
from forensics.gym.suite import case_matrix, case_path, label_key, reserve_holdout

DEFAULT_JOBS = max(1, (os.cpu_count() or 1) - 2)


def git_commit(target: Path) -> str:
    """Resolve the exact measured revision."""
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=target, text=True).strip()


def score_case(task, *, fixture=None, variant_origin=None):
    """Generate an immutable fixture and evaluate it in a fresh interpreter."""
    generator, seed, target, mode, cache, cap = task
    path = fixture or (EXTERNAL_HOLDOUT if generator == "external" else case_path(generator, seed, cache))
    with tempfile.TemporaryDirectory(prefix="gym-result-") as stage:
        result_path = Path(stage) / "result.json"
        private_prefixes = ("CLICKHOUSE_", "CORTEA_", "WARROOM_")
        if mode == "fast":
            private_prefixes += ("GEMINI_API_KEY", "GOOGLE_API_KEY")
        env = {key: value for key, value in os.environ.items() if not key.startswith(private_prefixes)}
        env.update(PYTHONPATH=str(PROJECT_ROOT), OMP_NUM_THREADS="1",
                   OPENBLAS_NUM_THREADS="1", VECLIB_MAXIMUM_THREADS="1")
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("worker.py")),
             str(target), generator, str(path), mode, str(result_path), str(cap),
             *([str(variant_origin)] if variant_origin else [])],
            env=env, cwd=target, capture_output=True, text=True,
        )
        if result.returncode:
            public_detail = (generator, seed) in case_matrix("tuning") or generator == "practice"
            message = f"Gym worker failed for {generator}-{seed}" if public_detail else "Hold-out worker failed."
            if public_detail:
                # Exception class only. Provider payloads may contain credentials or document text.
                error = result.stderr.strip().splitlines()
                exception_type = re.match(r"^([A-Za-z_][A-Za-z_0-9.]+): ", error[-1]) if error else None
                if exception_type:
                    message += f" ({exception_type[1]})"
            raise RuntimeError(message)
        item = json.loads(result_path.read_text())
        item["score"].update(generator=generator, seed=seed)
        return item


def aggregate(scores):
    """Compute weighted exact totals and aggregate rule/family outcomes."""
    fields = ("found_culprits", "planted_culprits", "wrong_accusations", "units_spent",
              "runtime_seconds", "gemini_calls_used", "correct_with_proof", "correct_without_proof",
              "examined", "wrongly_cleared", "never_examined", "unresolved_at_cap", "unresolved", "recovered",
              "decisive_covered", "proof_supported", "proof_claims", "proof_unsupported")
    totals = {field: sum(score.get(field) or 0 for score in scores) for field in fields}
    found, planted, wrong, units = (totals[field] for field in fields[:4])
    families = {}
    gate_counts = {}
    lookalikes: Counter[str] = Counter()
    for score in scores:
        for family, counts in score.get("per_scheme_family", {}).items():
            family_counts = families.setdefault(family, Counter())
            family_counts.update(counts)
        lookalikes.update(item["family"] for item in score.get("fooled_lookalikes", []))
        for block in score.get("gate_blocks", []):
            for rule in block["rules"]:
                gate_counts.setdefault(rule, Counter())[
                    "ungraded" if block["right"] is None else "right" if block["right"] else "wrong"
                ] += 1
    proved = totals["correct_with_proof"]
    detector_names = set().union(*(s.get("detectors", {}).keys() for s in scores))
    silent = sorted(name for name in detector_names
                    if all(not s.get("detectors", {}).get(name, {}).get("leads_produced") for s in scores))
    examined, claims = totals["examined"], totals["proof_claims"]
    submissions = proved + totals["correct_without_proof"] + wrong
    return {
        **totals,
        "runtime_seconds": round(totals["runtime_seconds"], 2),
        "cases": len(scores),
        "precision": proved / submissions if submissions else 0,
        "recall": found / planted if planted else 0,
        "recall_at_cap": found / planted if planted else 0,
        "examined_failures": totals["wrongly_cleared"] + totals["unresolved"],
        "wrongly_cleared_rate": totals["wrongly_cleared"] / examined if examined else None,
        "decisive_entry_coverage": totals["decisive_covered"] / planted if planted else None,
        "proof_quality": totals["proof_supported"] / claims if claims else "no claims",
        "detectors_silent_on_all_cases": silent,
        "units_per_culprit": units / found if found else None,
        "per_scheme_family": families,
        "fooled_lookalike_counts": lookalikes,
        "gate_blocks_by_rule": gate_counts,
    }


def agreement(first, second):
    """Compare scheme and wrong-accusation outcomes for one fixture matrix and commit."""
    a = {(case["generator"], case["seed"]): case for case in first}
    b = {(case["generator"], case["seed"]): case for case in second}
    if a.keys() != b.keys():
        raise ValueError("Agreement requires identical case matrices.")
    scheme_agree = scheme_count = share_found = union_found = 0
    for key in a:
        found_a = {item["scheme_id"] for item in a[key]["found_schemes"]}
        found_b = {item["scheme_id"] for item in b[key]["found_schemes"]}
        count = a[key]["planted_culprits"]
        scheme_count += count
        scheme_agree += count - len(found_a ^ found_b)
        share_found += len(found_a & found_b)
        union_found += len(found_a | found_b)
    return {
        "cases_compared": len(a), "schemes_agreed": scheme_agree, "schemes_total": scheme_count,
        "found_by_both": share_found, "found_by_either": union_found,
        "cases_with_equal_wrong_counts": sum(a[k]["wrong_accusations"] == b[k]["wrong_accusations"] for k in a),
    }


def evaluate(set_name, label, mode, jobs, *, target=PROJECT_ROOT, cache=SUITE_CACHE, cap=DEFAULT_DOCUMENT_CAP):
    """Run each case in a separate process and keep private decisions for recording."""
    started = time.perf_counter()
    specs = case_matrix(set_name)
    external = set_name == "holdout" and all(
        (EXTERNAL_HOLDOUT / name).is_file() for name in ("pbc.py", "grade.py", "dataset/ledger.csv.gz")
    )
    if external:
        specs.append(("external", 0))
    tasks = [(generator, seed, target, mode, cache, cap) for generator, seed in specs]
    with ThreadPoolExecutor(max_workers=min(jobs, len(tasks))) as pool:
        try:
            items = list(pool.map(score_case, tasks))
        except Exception:
            if set_name == "holdout":
                raise RuntimeError("Hold-out run failed; the label was used.") from None
            raise

    scores = [item["score"] for item in items if item["score"]["generator"] != "external"]
    card = {
        "set": set_name, "label": label, "mode": mode, "commit": git_commit(target), "scoring": JUDGE_POLICY_VERSION, "document_cap": cap,
        "jobs": min(jobs, len(tasks)), "wall_seconds": round(time.perf_counter() - started, 2),
        "totals": aggregate(scores),
    }
    if set_name == "holdout":
        if external:
            external_score = dict(items[-1]["score"])
            for key in ("generator", "seed", "missed_typologies", "fp_causes"):
                external_score.pop(key, None)
            card["totals"]["external_bands"] = external_score
        else:
            card["totals"]["external_bands"] = {"status": "external grader unavailable"}
        # Hold-out output contains only top-level totals.
        for field in ("per_scheme_family", "fooled_lookalike_counts", "gate_blocks_by_rule"):
            card["totals"].pop(field)
    else:
        card["cases"] = scores
        card["generators"] = {
            generator: aggregate([score for score in scores if score["generator"] == generator])
            for generator in dict(specs)
        }
    return card, items


def remember_tuning(card, cache=SUITE_CACHE):
    """Compare the opposite mode for the same label and exact commit, then save."""
    from forensics.gym.suite import file_lock

    root = cache / "scorecards" / card["commit"] / label_key(card["label"])
    with file_lock(root / ".lock"):
        alt = root / ("full.json" if card["mode"] == "fast" else "fast.json")
        if alt.is_file():
            other = json.loads(alt.read_text())
            if other.get("scoring") == card.get("scoring") and other.get("document_cap") == card.get("document_cap"):
                card["fast_full_agreement"] = agreement(card["cases"], other["cases"])
        path = root / f"{card['mode']}.json"
        staged = path.with_suffix(".tmp")
        staged.write_text(json.dumps(card, indent=2), encoding="utf-8")
        staged.replace(path)
    return path


def main():
    """Validate arguments, reserve a blind label, and print one report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", required=True, choices=("tuning", "holdout"))
    parser.add_argument("--label", required=True)
    parser.add_argument("--mode", choices=("fast", "full"), default="full")
    parser.add_argument("--cap", type=int, default=DEFAULT_DOCUMENT_CAP)
    parser.add_argument("--jobs", type=int, default=DEFAULT_JOBS)
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument("--ref", help="Evaluate a specific Git revision in a detached worktree")
    args = parser.parse_args()
    if args.jobs < 1 or args.cap < 1 or not args.label.strip():
        parser.error("--jobs and --cap must be positive and --label must be nonempty")
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    if args.set == "holdout":
        try:
            reserve_holdout(args.label)
        except ValueError as exc:
            parser.error(str(exc))
    if args.ref:
        from forensics.gym.git_worktree import checkout, resolve
        with checkout(resolve(args.ref)) as tree:
            card, items = evaluate(
                args.set, args.label.strip(), args.mode, args.jobs, target=tree / "app/audit-clue", cap=args.cap,
            )
        card["branch"] = args.ref
    else:
        card, items = evaluate(args.set, args.label.strip(), args.mode, args.jobs, cap=args.cap)
        card["branch"] = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=PROJECT_ROOT, text=True,
        ).strip()
    if args.set == "tuning":
        remember_tuning(card)
    if not args.no_publish:
        from forensics.gym.publish import publish_run
        card["publication"] = publish_run(card, items, "baseline")
    print(json.dumps(card, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
