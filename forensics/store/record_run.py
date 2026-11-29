"""Pipeline run and per-lead decision recorder for ClickHouse (`pipeline_runs` & `lead_decisions`).

Overview:
    Maps Audit Clue scorecards (`forensics/scorecard.py` output) and per-lead decisions
    (from `practice_loop_state.json`, `per_lead_outcomes`, or `replay_eval.py`) into typed
    ClickHouse rows in `audit_clue.pipeline_runs` and `audit_clue.lead_decisions`.
    Partitioned by `run_id` so re-recording a run replaces it idempotently.

Use Cases:
    - Recording every hill-climb pipeline run against tuning/real cases for comparison.
    - Backfilling the real Practice baseline ("baseline round one": 1/6 found, 3 wrong, 22 units).
    - Persisting gate block rules/reasons and accused person outcomes for failure analysis.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forensics.store.config import (
    ALLOWED_KEPT_STATES,
    ALLOWED_OUTCOMES,
    ALLOWED_VERDICTS,
    DEFAULT_DATABASE,
    validate_database_name,
    validate_partition_key,
)
from forensics.store.schema import (
    STORE_TABLE_COLUMNS,
    drop_partition,
    ensure_store_schema,
    get_store_client,
)


def _slugify(text: str, max_len: int = 40) -> str:
    """Turn a free-form label into a safe partition-key slug."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return (slug[:max_len].strip("-") or "run")


def _detect_git_info() -> tuple[str, str]:
    """Return `(short_sha, branch_name)` for the current git checkout, or `('', '')`."""
    commit = ""
    branch = ""
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        commit = ""
    try:
        branch = subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        branch = ""
    return commit, branch


def _parse_timestamp(raw: Any) -> datetime:
    """Parse an ISO-8601 string or datetime into a timezone-aware UTC datetime."""
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _normalize_verdict_and_outcome(item: dict[str, Any]) -> tuple[str, str, str, str]:
    """Normalize raw lead verdict, accusation outcome, gate rule, and gate reason.

    Returns:
        `(verdict, outcome, gate_rule, gate_reason)` where `verdict` is in
        `{'accuse', 'clear', 'blocked'}` and `outcome` is in `{'correct', 'wrong', 'unknown'}`.
    """
    raw_verdict = str(
        item.get("verdict")
        or item.get("new_decision")
        or item.get("decision")
        or "clear"
    ).strip().lower()

    blocked_rules = item.get("blocked_rules")
    if isinstance(blocked_rules, list) and blocked_rules:
        gate_rule = ",".join(str(r).strip() for r in blocked_rules if str(r).strip())
    else:
        gate_rule = str(item.get("gate_rule") or "").strip()

    reasons = item.get("reasons")
    if isinstance(reasons, list) and reasons:
        gate_reason = "; ".join(str(r).strip() for r in reasons if str(r).strip())
    else:
        gate_reason = str(item.get("gate_reason") or "").strip()

    # Check if cleared by legacy guard note in document_evidence_summary when no explicit gate_rule
    summary_text = str(item.get("document_evidence_summary") or "").strip()

    if raw_verdict in {"blocked", "gate_blocked"} or (gate_rule and raw_verdict not in {"accuse", "accused_correct", "accused_wrong"}):
        verdict = "blocked"
    elif raw_verdict in {"accuse", "accused", "accused_correct", "accused_wrong"}:
        verdict = "accuse"
    else:
        verdict = "clear"

    # Outcome normalization
    explicit_outcome = str(item.get("outcome") or "").strip().lower()
    acc_correct = item.get("accusation_correct")
    matches_truth = str(item.get("matches_truth") or "").strip().lower()

    if explicit_outcome in ALLOWED_OUTCOMES:
        outcome = explicit_outcome
    elif raw_verdict == "accused_correct" or acc_correct is True or matches_truth in {"match_correct", "blocked_wrong"}:
        outcome = "correct"
    elif raw_verdict == "accused_wrong" or acc_correct is False or matches_truth in {"still_wrong", "missed_correct"}:
        outcome = "wrong"
    else:
        outcome = "unknown"

    if verdict == "blocked" and not gate_reason and summary_text:
        gate_reason = summary_text[:500]

    if verdict not in ALLOWED_VERDICTS or outcome not in ALLOWED_OUTCOMES:
        raise ValueError("Cannot record a decision with an unsupported verdict or outcome.")
    return verdict, outcome, gate_rule, gate_reason


def extract_decisions_from_sources(
    scorecard: dict[str, Any],
    decisions: list[dict[str, Any]] | dict[str, Any] | None = None,
    *,
    include_not_run: bool = False,
) -> list[dict[str, Any]]:
    """Extract normalized list of per-lead decision dicts from explicit decisions or scorecard."""
    raw_items: list[dict[str, Any]] = []
    if decisions is not None:
        if isinstance(decisions, dict):
            if "outcomes_by_lead" in decisions and isinstance(decisions["outcomes_by_lead"], dict):
                raw_items = [
                    {"lead_id": lid, **val} if isinstance(val, dict) else {"lead_id": lid}
                    for lid, val in decisions["outcomes_by_lead"].items()
                ]
            elif "leads" in decisions and isinstance(decisions["leads"], list):
                raw_items = [dict(x) for x in decisions["leads"] if isinstance(x, dict)]
            elif "per_lead_outcomes" in decisions and isinstance(decisions["per_lead_outcomes"], list):
                raw_items = [dict(x) for x in decisions["per_lead_outcomes"] if isinstance(x, dict)]
            else:
                raw_items = [
                    {"lead_id": lid, **val}
                    for lid, val in decisions.items()
                    if isinstance(val, dict)
                ]
        else:
            raw_items = [dict(x) for x in decisions if isinstance(x, dict)]
    else:
        if isinstance(scorecard.get("per_lead_outcomes"), list):
            raw_items = [dict(x) for x in scorecard["per_lead_outcomes"] if isinstance(x, dict)]
        elif isinstance(scorecard.get("leads"), list):
            raw_items = [dict(x) for x in scorecard["leads"] if isinstance(x, dict)]

    filtered: list[dict[str, Any]] = []
    for item in raw_items:
        raw_v = str(item.get("verdict") or item.get("new_decision") or item.get("decision") or "").strip().lower()
        if raw_v == "not_run" and not include_not_run:
            continue
        filtered.append(item)

    filtered.sort(key=lambda x: (int(x.get("rank") or 0), str(x.get("lead_id") or "")))
    return filtered


def build_pipeline_run_row(
    scorecard: dict[str, Any],
    *,
    label: str,
    dataset_id: str,
    kept: str,
    run_id: str | None = None,
    generator: str = "",
    seed: int = 0,
    git_commit: str | None = None,
    branch: str | None = None,
    started_at: datetime | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """Map a scorecard dict and metadata into a typed `pipeline_runs` insert row and summary dict."""
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    if kept not in ALLOWED_KEPT_STATES:
        raise ValueError(f"Invalid kept state {kept!r}; expected one of {sorted(ALLOWED_KEPT_STATES)}")
    clean_label = str(label or "").strip()
    if not clean_label:
        raise ValueError("label must be a non-empty string.")

    ts = _parse_timestamp(started_at or scorecard.get("started_at") or scorecard.get("generated_at"))
    resolved_run_id = (
        validate_partition_key(run_id, field_name="run_id")
        if run_id
        else validate_partition_key(
            f"{ds}-{_slugify(clean_label)}-{ts.strftime('%Y%m%dT%H%M%SZ')}",
            field_name="run_id",
        )
    )

    if git_commit is None or branch is None:
        auto_commit, auto_branch = _detect_git_info()
        resolved_commit = auto_commit if git_commit is None else str(git_commit).strip()
        resolved_branch = auto_branch if branch is None else str(branch).strip()
    else:
        resolved_commit = str(git_commit).strip()
        resolved_branch = str(branch).strip()

    culprits_found = int(scorecard.get("culprits_found") or 0)
    planted = int(scorecard.get("planted") if scorecard.get("planted") is not None else (scorecard.get("culprits_total") or 0))
    wrong_accusations = int(scorecard.get("wrong_accusations") or 0)
    document_units = int(
        scorecard.get("document_units")
        if scorecard.get("document_units") is not None
        else (scorecard.get("metered_pbc_units") or 0)
    )
    runtime_seconds = float(scorecard.get("runtime_seconds") or 0.0)

    proof_count = scorecard.get("correct_with_proof")
    proved = culprits_found if proof_count is None else int(proof_count)
    unproven = int(scorecard.get("correct_without_proof") or 0)
    total_acc = proved + unproven + wrong_accusations
    precision = round(proved / total_acc, 4) if total_acc > 0 else 0.0
    recall = round(culprits_found / planted, 4) if planted > 0 else 0.0
    if scorecard.get("units_per_culprit") is not None:
        units_per_culprit: float | None = float(scorecard["units_per_culprit"])
    elif scorecard.get("units_per_correct_culprit") is not None:
        units_per_culprit = float(scorecard["units_per_correct_culprit"])
    elif culprits_found > 0:
        units_per_culprit = round(document_units / culprits_found, 4)
    else:
        units_per_culprit = None

    row = [
        resolved_run_id,
        ts,
        resolved_commit,
        resolved_branch,
        clean_label,
        ds,
        str(generator or scorecard.get("generator") or ""),
        int(seed if seed is not None else (scorecard.get("seed") or 0)),
        culprits_found,
        planted,
        wrong_accusations,
        document_units,
        precision,
        recall,
        units_per_culprit,
        runtime_seconds,
        kept,
    ]
    summary = dict(zip(STORE_TABLE_COLUMNS["pipeline_runs"], row))
    summary["started_at"] = ts.isoformat()
    return row, summary


def build_lead_decision_rows(
    decisions: list[dict[str, Any]],
    *,
    run_id: str,
    dataset_id: str,
) -> list[list[Any]]:
    """Map normalized per-lead decision dicts into typed `lead_decisions` insert rows."""
    rid = validate_partition_key(run_id, field_name="run_id")
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    rows: list[list[Any]] = []

    for idx, item in enumerate(decisions, start=1):
        verdict, outcome, gate_rule, gate_reason = _normalize_verdict_and_outcome(item)
        entries_raw = item.get("entries_requested")
        if entries_raw is None:
            entries_raw = item.get("entries_pulled") or []
        entries = [str(e).strip() for e in entries_raw if str(e).strip()]

        scheme_type = str(
            item.get("scheme_type")
            or item.get("typology")
            or ((item.get("typologies") or [""])[0] if isinstance(item.get("typologies"), list) else "")
            or "unknown"
        ).strip()
        entity = str(
            item.get("entity")
            or item.get("entity_name")
            or item.get("primary_person")
            or ""
        ).strip()
        accused_person = str(
            item.get("accused_person")
            or item.get("would_accuse")
            or ""
        ).strip()
        accused_emp_id = str(
            item.get("accused_employee_id")
            or item.get("would_accuse_employee_id")
            or ""
        ).strip()

        conf_raw = item.get("confidence")
        if conf_raw is None:
            conf_raw = item.get("model_confidence")
        confidence = float(conf_raw) if conf_raw is not None else None

        rows.append(
            [
                rid,
                ds,
                str(item.get("lead_id") or f"lead-{idx:03d}").strip(),
                scheme_type,
                entity,
                int(item.get("rank") or idx),
                entries,
                int(item.get("units_spent") or 0),
                verdict,
                gate_rule,
                gate_reason,
                accused_person,
                accused_emp_id,
                outcome,
                confidence,
            ]
        )
    return rows


def _lookup_case_gen_seed(client: Any, db: str, dataset_id: str) -> tuple[str, int]:
    """Fetch `(generator, seed)` for `dataset_id` from `{db}.cases` if registered."""
    try:
        row = client.query(
            f"SELECT generator, seed FROM {db}.cases WHERE dataset_id = {{ds:String}} ORDER BY created_at DESC LIMIT 1",
            parameters={"ds": dataset_id},
        ).first_row
        if row:
            return str(row[0] or ""), int(row[1] or 0)
    except Exception:
        pass
    return "", 0


def record_run(
    scorecard: dict[str, Any],
    decisions: list[dict[str, Any]] | dict[str, Any] | None = None,
    *,
    label: str,
    dataset_id: str,
    kept: str = "baseline",
    run_id: str | None = None,
    generator: str | None = None,
    seed: int | None = None,
    git_commit: str | None = None,
    branch: str | None = None,
    started_at: datetime | None = None,
    client: Any | None = None,
    database: str = DEFAULT_DATABASE,
) -> dict[str, Any]:
    """Record one pipeline run and its lead decisions idempotently into ClickHouse."""
    db = validate_database_name(database)
    ds = validate_partition_key(dataset_id, field_name="dataset_id")
    ch = client or get_store_client()
    ensure_store_schema(ch, db, include_ingest_tables=False)

    if generator is None or seed is None:
        case_gen, case_seed = _lookup_case_gen_seed(ch, db, ds)
        resolved_gen = case_gen if generator is None else generator
        resolved_seed = case_seed if seed is None else seed
    else:
        resolved_gen = generator
        resolved_seed = seed

    run_row, run_summary = build_pipeline_run_row(
        scorecard,
        label=label,
        dataset_id=ds,
        kept=kept,
        run_id=run_id,
        generator=resolved_gen,
        seed=resolved_seed,
        git_commit=git_commit,
        branch=branch,
        started_at=started_at,
    )
    resolved_run_id = str(run_summary["run_id"])

    decision_items = extract_decisions_from_sources(scorecard, decisions)
    decision_rows = build_lead_decision_rows(
        decision_items,
        run_id=resolved_run_id,
        dataset_id=ds,
    )

    drop_partition(ch, db, "pipeline_runs", resolved_run_id)
    ch.insert(f"{db}.pipeline_runs", [run_row], column_names=list(STORE_TABLE_COLUMNS["pipeline_runs"]))

    drop_partition(ch, db, "lead_decisions", resolved_run_id)
    if decision_rows:
        ch.insert(
            f"{db}.lead_decisions",
            decision_rows,
            column_names=list(STORE_TABLE_COLUMNS["lead_decisions"]),
        )

    return {
        "run": run_summary,
        "lead_decisions_inserted": len(decision_rows),
    }


def main() -> int:
    """CLI entrypoint for recording a scorecard + optional decisions JSON into ClickHouse."""
    parser = argparse.ArgumentParser(description="Record a pipeline run and lead decisions in ClickHouse.")
    parser.add_argument("--scorecard", type=Path, required=True, help="Path to scorecard JSON file.")
    parser.add_argument(
        "--decisions",
        type=Path,
        default=None,
        help="Optional path to separate decisions / practice_loop_state JSON file.",
    )
    parser.add_argument("--label", required=True, help="Short label describing the change under test.")
    parser.add_argument("--dataset-id", required=True, help="Dataset identifier (e.g. practice, gym-inject-101).")
    parser.add_argument(
        "--kept",
        choices=sorted(ALLOWED_KEPT_STATES),
        default="baseline",
        help="Run outcome disposition: baseline, kept, or reverted.",
    )
    parser.add_argument("--run-id", default=None, help="Optional explicit run_id for idempotent overwrite.")
    parser.add_argument("--generator", default=None, help="Optional generator override.")
    parser.add_argument("--seed", type=int, default=None, help="Optional seed override.")
    parser.add_argument("--database", default=DEFAULT_DATABASE, help="ClickHouse database name.")
    args = parser.parse_args()

    scorecard = json.loads(args.scorecard.read_text(encoding="utf-8"))
    decisions_payload = json.loads(args.decisions.read_text(encoding="utf-8")) if args.decisions else None

    res = record_run(
        scorecard,
        decisions_payload,
        label=args.label,
        dataset_id=args.dataset_id,
        kept=args.kept,
        run_id=args.run_id,
        generator=args.generator,
        seed=args.seed,
        database=args.database,
    )
    run = res["run"]
    print(
        f"[RECORD RUN] run_id={run['run_id']} dataset={run['dataset_id']} label={run['label']!r} "
        f"found={run['culprits_found']}/{run['planted']} wrong={run['wrong_accusations']} "
        f"units={run['document_units']} precision={run['precision']:.4f} recall={run['recall']:.4f} "
        f"lead_decisions={res['lead_decisions_inserted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
