"""Send Gym results to the team hub and record case-level metrics in ClickHouse."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from forensics.gym.config import DEFAULT_DOCUMENT_CAP, PROJECT_ROOT

HOMEBASE = PROJECT_ROOT.parents[1]


def record_cases(card, items, outcome):
    """Map exact case counts to the ClickHouse store schema, when configured."""
    if not (
        (os.getenv("CLICKHOUSE_HOST") or os.getenv("CLICKHOUSE_URL"))
        and os.getenv("CLICKHOUSE_PASSWORD")
    ):
        return "credentials_missing"
    try:
        from forensics.store.record_run import record_run
    except ImportError:
        print("ClickHouse recording pending: store module unavailable.", file=sys.stderr)
        return "store_unavailable"

    failed = False
    run_token = uuid4().hex[:12]
    for item in items:
        score = item["score"]
        generator, seed = score["generator"], score["seed"]
        if generator == "external":
            continue  # The quantized grader provides no exact counts for this schema.
        dataset_id = f"gym-{generator}-{seed}"
        payload = {
            **score, "culprits_found": score["found_culprits"], "planted": score["planted_culprits"],
            "document_units": score["units_spent"],
        }
        try:
            record_run(
                payload, item["decisions"] if card["set"] == "tuning" else [],
                label=card["label"], dataset_id=dataset_id, kept=outcome,
                generator=generator, seed=seed, git_commit=card["commit"], branch=card.get("branch", ""),
                run_id=item.get("run_id") or f"{dataset_id}-{card['mode']}-{run_token}",
            )
        except Exception as exc:
            failed = True
            print(f"ClickHouse case recording failed ({type(exc).__name__}).", file=sys.stderr)
    return "failed" if failed else "recorded" if items else "no_cases"


def publish_hub(card, outcome, *, reason=None):
    """Publish generator and hillclimb totals through the project's result CLI."""
    script = HOMEBASE / "scripts/warroom-result.sh"
    if not script.is_file():
        print("War-Room publishing pending: result script unavailable.", file=sys.stderr)
        return False
    groups = {f"gym-score-{generator}": scores for generator, scores in card.get("generators", {}).items()}
    groups["gym-hillclimb"] = card.get("totals")
    success = True
    with tempfile.TemporaryDirectory(prefix="gym-publish-") as directory:
        for key, scores in groups.items():
            findings = []
            if reason:
                findings.append(reason)
            if scores:
                findings.extend(
                    f"family: {family} | found {counts['found']} | missed {counts['missed']}"
                    for family, counts in sorted(scores.get("per_scheme_family", {}).items())
                )
            def percent(metric):
                """Convert a measured ratio into the hub's percentage scale."""
                return round(100 * scores[metric], 2) if scores and scores.get(metric) is not None else "n/a"

            payload = {
                "key": key, "title": f"Gym {card['mode']} {key.removeprefix('gym-')}",
                "kind": "score", "status": "done" if scores else "failed",
                "headline": [
                    {"label": "Precision", "value": percent("precision"), "unit": "%"},
                    {"label": "Recall", "value": percent("recall"), "unit": "%"},
                    {"label": "Outcome", "value": outcome},
                    {"label": f"Recall at {card.get('document_cap', DEFAULT_DOCUMENT_CAP)} units", "value": percent("recall_at_cap"), "unit": "%"},
                    {"label": "Wrongly cleared rate", "value": percent("wrongly_cleared_rate"), "unit": "%"},
                ],
                "summary": card["label"], "findings": findings,
                "author": "Caspar / Gym judge", "branch": card.get("branch") or "main",
                "commit": card.get("commit", ""),
            }
            path = Path(directory) / f"{key}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            result = subprocess.run([str(script), str(path)], cwd=HOMEBASE, capture_output=True)
            if result.returncode:
                success = False
                print(f"War-Room result {key} failed (exit {result.returncode}).", file=sys.stderr)
    return success


def publish_run(card, items, outcome, *, reason=None, hub=True, store=True):
    """Record cases and publish hub headline independently."""
    return {
        "clickhouse": record_cases(card, items, outcome) if store else "disabled",
        "warroom": ("published" if publish_hub(card, outcome, reason=reason) else "failed") if hub else "disabled",
    }
