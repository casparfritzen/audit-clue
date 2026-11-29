"""Repeatable Practice scorecard generator and CLI reporter (`raw_data/scorecard.json`).

Overview:
    Produces the team's measured Practice scorecard from persisted Practice loop runs and
    live Cortea Practice usage/standing accusations (or triggers a fresh Practice loop run
    when requested). Writes a structured `raw_data/scorecard.json` artifact and prints a
    concise human-readable summary and per-lead outcome table.

Use Cases:
    - Running a single repeatable command (`python -m forensics.scorecard`) to measure
      Practice culprits found out of 6, wrong accusations, metered PBC units, units per
      correct culprit, runtime, and per-lead evidence verdicts.
    - Recomputing `raw_data/scorecard.json` from cached state with `--from-cache` at zero
      PBC/Gemini cost after inspecting or auditing results.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pbc_ai.config import (
    PRACTICE_CULPRIT_COUNT,
    PRACTICE_DATASET,
    PracticeLoopConfig,
    load_practice_config,
)
from pbc_ai.cortea_client import CorteaClient, _maybe_load_dotenv
from pbc_ai.practice_loop import run_practice_loop


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON to disk to avoid partial scorecard files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _fetch_live_practice_telemetry(cfg: PracticeLoopConfig) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Query free GET /api/practice/usage and GET /api/practice/accuse telemetry."""
    _maybe_load_dotenv()
    with CorteaClient(
        dataset=PRACTICE_DATASET,
        base_url=cfg.base_url,
        cache_root=cfg.pbc_cache_dir.parent,
        demo_mode=False,
        allow_main_case_pbc=False,
    ) as client:
        return client.get_usage(), client.list_accusations()


def build_scorecard(
    *,
    config: PracticeLoopConfig | None = None,
    run_loop: bool = False,
    max_leads: int | None = None,
    dry_run: bool = False,
    offline_only: bool = False,
) -> dict[str, Any]:
    """Compute and write `raw_data/scorecard.json`, optionally running the Practice loop first.

    Args:
        config: Optional `PracticeLoopConfig`.
        run_loop: If True, execute `run_practice_loop` before generating the scorecard.
        max_leads: Optional max leads cap when `run_loop=True`.
        dry_run: If True and `run_loop=True`, evaluate leads without submitting accusations.
        offline_only: If True, do not call GET /usage or GET /accuse; rely purely on cached state.

    Returns:
        The complete scorecard dictionary written to `raw_data/scorecard.json`.
    """
    cfg = config or load_practice_config()
    t0 = time.perf_counter()

    if run_loop or not cfg.loop_state_path.is_file():
        state = run_practice_loop(
            config=cfg,
            max_leads=max_leads,
            dry_run=dry_run,
            verbose=True,
        )
    else:
        state = json.loads(cfg.loop_state_path.read_text(encoding="utf-8"))

    usage = dict(state.get("cortea_usage") or {})
    standing = list(state.get("standing_accusations") or [])
    if not offline_only:
        try:
            usage, standing = _fetch_live_practice_telemetry(cfg)
        except Exception:
            pass

    scan_bundle = json.loads(cfg.leads_path.read_text(encoding="utf-8")) if cfg.leads_path.is_file() else {}
    all_leads = list(scan_bundle.get("leads") or [])
    outcomes_by_lead: dict[str, dict[str, Any]] = dict(state.get("outcomes_by_lead") or {})

    # Count distinct culprits found & wrong accusations from Cortea authoritative standing list
    correct_culprit_keys: set[str] = set()
    wrong_accusations = 0
    for acc in standing:
        if acc.get("correct") is True:
            key = str(acc.get("employee_id") or acc.get("name") or acc.get("accusation_id") or "").strip().lower()
            if key:
                correct_culprit_keys.add(key)
        elif acc.get("correct") is False:
            wrong_accusations += 1

    culprits_found = len(correct_culprit_keys)
    metered_units = int(usage.get("metered_units") or usage.get("transaction_units") or 0)
    units_per_culprit = round(metered_units / culprits_found, 2) if culprits_found > 0 else None

    per_lead_outcomes: list[dict[str, Any]] = []
    for rank, lead in enumerate(all_leads, start=1):
        lead_id = str(lead.get("lead_id") or f"lead-{rank:03d}")
        pp = lead.get("primary_person") or {}
        typologies = list(lead.get("typologies") or [])
        primary_typology = typologies[0] if typologies else "unknown"
        stored = outcomes_by_lead.get(lead_id)
        if stored:
            per_lead_outcomes.append(
                {
                    "rank": rank,
                    "lead_id": lead_id,
                    "typology": stored.get("typology") or primary_typology,
                    "typologies": stored.get("typologies") or typologies,
                    "primary_person": stored.get("primary_person") or pp.get("name"),
                    "entity_name": stored.get("entity_name") or lead.get("entity_name"),
                    "accused_person": stored.get("accused_person"),
                    "accused_employee_id": stored.get("accused_employee_id"),
                    "units_spent": int(stored.get("units_spent") or 0),
                    "entries_pulled": list(stored.get("entries_pulled") or []),
                    "verdict": stored.get("verdict") or "not_run",
                    "accusation_correct": stored.get("accusation_correct"),
                    "entries_matched": stored.get("entries_matched"),
                    "entries_cited": stored.get("entries_cited"),
                    "proving_or_clearing_document": stored.get("proving_or_clearing_document"),
                    "document_evidence_summary": stored.get("document_evidence_summary") or "",
                    "confidence": stored.get("confidence"),
                    "defense_benign_score": stored.get("defense_benign_score"),
                }
            )
        else:
            per_lead_outcomes.append(
                {
                    "rank": rank,
                    "lead_id": lead_id,
                    "typology": primary_typology,
                    "typologies": typologies,
                    "primary_person": pp.get("name"),
                    "entity_name": lead.get("entity_name"),
                    "accused_person": None,
                    "accused_employee_id": None,
                    "units_spent": 0,
                    "entries_pulled": [],
                    "verdict": "not_run",
                    "accusation_correct": None,
                    "entries_matched": None,
                    "entries_cited": None,
                    "proving_or_clearing_document": None,
                    "document_evidence_summary": "",
                    "confidence": None,
                    "defense_benign_score": None,
                }
            )

    runtime_seconds = float(state.get("cumulative_runtime_seconds") or round(time.perf_counter() - t0, 2))
    scorecard: dict[str, Any] = {
        "dataset": PRACTICE_DATASET,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "culprits_found": culprits_found,
        "culprits_total": PRACTICE_CULPRIT_COUNT,
        "wrong_accusations": wrong_accusations,
        "metered_pbc_units": metered_units,
        "units_per_correct_culprit": units_per_culprit,
        "pbc_requests_made": int(usage.get("requests") or 0),
        "unique_transaction_ids_pulled": int(usage.get("unique_transaction_ids") or 0),
        "gemini_calls_used": int(state.get("gemini_calls_used") or 0),
        "runtime_seconds": runtime_seconds,
        "blocked_reason": state.get("blocked_reason"),
        "cortea_usage": usage,
        "standing_accusations": standing,
        "per_lead_outcomes": per_lead_outcomes,
    }
    _atomic_write_json(cfg.scorecard_path, scorecard)
    return scorecard


def format_scorecard_table(scorecard: dict[str, Any]) -> str:
    """Format a concise human-readable Practice scorecard summary and per-lead table."""
    lines: list[str] = [
        "=== AUDIT CLUE PRACTICE SCORECARD ===",
        f"Culprits Found:           {scorecard['culprits_found']} / {scorecard['culprits_total']}",
        f"Wrong Accusations:        {scorecard['wrong_accusations']}",
        f"Metered PBC Units Spent:  {scorecard['metered_pbc_units']} (requests: {scorecard['pbc_requests_made']})",
        f"Units / Correct Culprit:  {scorecard['units_per_correct_culprit']}",
        f"Gemini Calls Used:        {scorecard['gemini_calls_used']}",
        f"Runtime (s):              {scorecard['runtime_seconds']:.2f}",
    ]
    if scorecard.get("blocked_reason"):
        lines.append(f"Blocked/Stop Reason:      {scorecard['blocked_reason']}")

    lines.append("")
    lines.append(
        f"{'#':>2} | {'Lead':<8} | {'Typology':<29} | {'U':>2} | {'Verdict':<21} | {'Accused':<22} | {'Proving/Clearing Doc'}"
    )
    lines.append("-" * 130)
    for row in scorecard.get("per_lead_outcomes") or []:
        if row.get("verdict") == "not_run":
            continue
        doc = str(row.get("proving_or_clearing_document") or "-")
        accused = str(row.get("accused_person") or "-")
        lines.append(
            f"{row['rank']:>2} | {row['lead_id']:<8} | {str(row['typology'])[:29]:<29} | "
            f"{row['units_spent']:>2} | {str(row['verdict'])[:21]:<21} | {accused[:22]:<22} | {doc[:42]}"
        )
    return "\n".join(lines)


def main() -> None:
    """CLI entrypoint: run or refresh the Practice scorecard and write `raw_data/scorecard.json`."""
    parser = argparse.ArgumentParser(description="Generate and print the Audit Clue Practice scorecard.")
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run the Practice PBC/Gemini/accuse loop before generating the scorecard.",
    )
    parser.add_argument(
        "--from-cache",
        action="store_true",
        help="Recompute scorecard strictly from cached state and live free telemetry (no new PBC pulls).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Do not query live Cortea /usage or /accuse endpoints; use cached state only.",
    )
    parser.add_argument("--max-leads", type=int, default=None, help="Optional lead cap when --run is passed.")
    parser.add_argument("--dry-run", action="store_true", help="When --run is passed, skip POST /accuse.")
    args = parser.parse_args()

    cfg = load_practice_config()
    should_run = bool(args.run) and not bool(args.from_cache)
    scorecard = build_scorecard(
        config=cfg,
        run_loop=should_run,
        max_leads=args.max_leads,
        dry_run=args.dry_run,
        offline_only=args.offline,
    )
    print(format_scorecard_table(scorecard))
    print(f"\nScorecard written: {cfg.scorecard_path}")


if __name__ == "__main__":
    main()
