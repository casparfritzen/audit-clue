"""Compare candidate and baseline on the fixed tuning suite and issue a merge verdict."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

from forensics.gym.config import (
    DEFAULT_DOCUMENT_CAP, MAX_METRIC_REGRESSION, PRACTICE_PORTABILITY_FIXTURE, PROJECT_ROOT,
)
from forensics.gym.git_worktree import checkout, resolve
from forensics.gym.run_suite import DEFAULT_JOBS, evaluate

EXIT_CODES = {"ACCEPT": 0, "REJECT": 1, "NEUTRAL": 2}
TESTS = ("forensics", "pbc_ai/tests", "backend/test_api.py", "pbc_ai/docparse/tests")


def silent_regressions(candidate_cases, baseline_cases):
    """Identify baseline-producing detectors that stopped producing on the same case."""
    by_case = {(row["generator"], row["seed"]): row.get("detectors", {}) for row in candidate_cases}
    return [
        {"generator": row["generator"], "seed": row["seed"], "detector": name}
        for row in baseline_cases
        for name, counts in row.get("detectors", {}).items()
        if counts["leads_produced"] and not by_case.get((row["generator"], row["seed"]), {}).get(name, {}).get("leads_produced")
    ]


def ratio(card, numerator, denominator):
    """Compare exact ratios without rounding; a zero denominator contributes zero."""
    return Fraction(card.get(numerator, 0), card.get(denominator, 0) or 1)


def examined_failure_rate(card):
    """Share of examined culprits not proven: cleared and unresolved both count, so relabelling cannot help."""
    failures = card.get("wrongly_cleared", 0) + card.get("unresolved", 0)
    return Fraction(failures, card.get("examined", 0) or 1)


def verdict(candidate, baseline, *, tests_pass, detector_losses=(), portability_pass=True):
    """Apply the jury's ordered non-regression gates."""
    if not tests_pass:
        return "REJECT", "Tests failed."
    for field, reason in (
        ("wrong_accusations", "Wrong accusations increased."),
        ("proof_unsupported", "Unsupported accusations increased."),
    ):
        if candidate[field] - baseline[field] > MAX_METRIC_REGRESSION:
            return "REJECT", reason

    if examined_failure_rate(candidate) > examined_failure_rate(baseline):
        return "REJECT", "Wrongly cleared rate increased (examined culprits left unproven, whatever the pipeline labelled them)."
    if detector_losses:
        return "REJECT", "A baseline-producing detector went silent."
    if not portability_pass:
        return "REJECT", "Practice portability check failed."
    if ratio(candidate, "decisive_covered", "planted_culprits") < ratio(baseline, "decisive_covered", "planted_culprits"):
        return "REJECT", "Decisive-entry coverage fell."
    recall = ratio(candidate, "found_culprits", "planted_culprits")
    prior_recall = ratio(baseline, "found_culprits", "planted_culprits")
    if recall > prior_recall:
        return "ACCEPT", "Evidence-backed recall at the cap rose."
    if recall == prior_recall and candidate["units_spent"] < baseline["units_spent"]:
        return "ACCEPT", "Equal evidence-backed recall at the cap with fewer units."
    return "NEUTRAL", "No qualifying improvement."


def run_tests(app):
    """Run the required project tests from the actual candidate tree."""
    env = {key: value for key, value in os.environ.items() if not key.startswith((
        "CLICKHOUSE_", "GEMINI_", "GOOGLE_API_KEY", "CORTEA_", "WARROOM_",
    ))}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *TESTS, "-q"], cwd=app, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    # Only report the overall return code. Test logs can contain production data.
    return result.returncode == 0


def compare(candidate_ref, baseline_ref, mode, jobs, *, label=None, publish=True, recheck=False,
            cap=DEFAULT_DOCUMENT_CAP, practice_fixture=PRACTICE_PORTABILITY_FIXTURE):
    """Evaluate detached baseline and candidate trees with the trusted judge harness."""
    baseline = resolve(baseline_ref)
    candidate = resolve(candidate_ref)
    label = label or f"{candidate_ref} vs {baseline_ref}"
    baseline_card = None
    detector_losses = []
    portability = {"passed": False, "reason": "Tests failed before portability."}
    with checkout(baseline) as baseline_tree, checkout(candidate) as candidate_tree:
        baseline_app = baseline_tree / "app/audit-clue"
        candidate_app = candidate_tree / "app/audit-clue"
        baseline_ok = run_tests(baseline_app)
        candidate_ok = baseline_ok if candidate == baseline else run_tests(candidate_app)
        tests_ok = baseline_ok and candidate_ok
        if tests_ok:
            baseline_card, baseline_items = evaluate("tuning", label, mode, jobs, target=baseline_app, cap=cap)
            candidate_card, candidate_items = evaluate("tuning", label, mode, jobs, target=candidate_app, cap=cap)
            from forensics.gym.portability import check_portability
            detector_losses = silent_regressions(candidate_card["cases"], baseline_card["cases"])
            preliminary, reason = verdict(candidate_card["totals"], baseline_card["totals"],
                                          tests_pass=True, detector_losses=detector_losses, portability_pass=False)
            if reason == "Practice portability check failed.":
                portability = check_portability(practice_fixture.resolve(), baseline_app, candidate_app, mode, cap)
                outcome, reason = verdict(candidate_card["totals"], baseline_card["totals"], tests_pass=True,
                                          detector_losses=detector_losses, portability_pass=portability["passed"])
                if outcome == "REJECT" and reason == "Practice portability check failed.":
                    reason = f"{reason[:-1]}: {portability['reason']}"
            else:
                outcome = preliminary
                portability["reason"] = "An earlier acceptance gate rejected the candidate."
            if outcome == "ACCEPT" and recheck and not run_tests(candidate_app):
                tests_ok = False
                outcome, reason = "REJECT", "Final tests failed on the proposed main revision."
        else:
            candidate_card = {"label": label, "mode": mode, "set": "tuning", "commit": candidate, "document_cap": cap}
            candidate_items = []
            outcome, reason = verdict(None, None, tests_pass=False)
            failed = "baseline and candidate" if not baseline_ok and not candidate_ok else (
                "baseline" if not baseline_ok else "candidate"
            )
            reason = f"Tests failed on {failed}."
    candidate_card["branch"] = candidate_ref
    output = {
        "verdict": outcome, "reason": reason, "tests_passed": tests_ok,
        "baseline_commit": baseline, "candidate_commit": candidate, "document_cap": cap,
        "detector_regressions": detector_losses, "portability": portability,
        "baseline": baseline_card["totals"] if baseline_card else None,
        "candidate": candidate_card.get("totals"),
    }
    if publish:
        from forensics.gym.publish import publish_run
        if baseline_card:
            baseline_card["branch"] = baseline_ref
            output["baseline_publication"] = publish_run(baseline_card, baseline_items, "baseline")
        output["candidate_publication"] = publish_run(
            candidate_card, candidate_items, "kept" if outcome == "ACCEPT" else "reverted",
            reason=f"{outcome}: {reason}",
        )
    return output


def main():
    """Parse comparison arguments, emit the verdict JSON, and return its exit code."""
    from dotenv import load_dotenv

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--candidate", required=True)
    cli.add_argument("--baseline", default="main")
    cli.add_argument("--mode", choices=("fast", "full"), default="fast")
    cli.add_argument("--cap", type=int, default=DEFAULT_DOCUMENT_CAP)
    cli.add_argument("--practice-fixture", type=Path, default=PRACTICE_PORTABILITY_FIXTURE)
    cli.add_argument("--jobs", type=int, default=DEFAULT_JOBS)
    cli.add_argument("--label")
    cli.add_argument("--no-publish", action="store_true")
    args = cli.parse_args()
    if args.jobs < 1 or args.cap < 1:
        cli.error("--jobs and --cap must be positive")
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    result = compare(
        args.candidate, args.baseline, args.mode, args.jobs, label=args.label,
        publish=not args.no_publish, cap=args.cap, practice_fixture=args.practice_fixture,
    )
    print(json.dumps(result, indent=2))
    return EXIT_CODES[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
