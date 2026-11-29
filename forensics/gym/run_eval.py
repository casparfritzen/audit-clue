"""End-to-end Audit Clue gym evaluation runner, scorecard aggregator, and reality check.

Overview:
    Generates (or loads) synthetic gym cases for requested seeds, executes the real
    production pipeline end-to-end against `LocalCorteaAPI`, enforces strict tuning
    (101-105) versus hold-out (901-905) reporting hygiene, aggregates per-case and
    total precision/recall/unit metrics with per-scheme-family and look-alike trap
    breakdowns, and optionally compares scan lead mixes against the real Practice ledger.

Use Cases:
    - Baseline and hill-climbing evals:
      `python -m forensics.gym.run_eval --seeds 101,102,103 --pipeline practice_loop`
    - Blind hold-out check (aggregate-only unless `--final-check` is passed):
      `python -m forensics.gym.run_eval --seeds 901,902,903,904,905 --final-check`
    - Reality sanity check comparing real Practice scan leads vs a generated gym seed:
      `python -m forensics.gym.run_eval --compare-practice --seeds 101`
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forensics.gym.adapter import (
    INTEGRATION_ONE_LINE_CHANGE,
    run_practice_loop_on_gym_case,
    run_scan_only_on_dir,
)
from forensics.gym.config import (
    DEFAULT_CULPRIT_COUNT,
    DEFAULT_EVAL_RUNS_DIR,
    DEFAULT_EVAL_SEEDS,
    DEFAULT_GYM_ROOT,
    HOLDOUT_SEEDS,
    REAL_PRACTICE_FALLBACK_DIR,
    SCHEME_FAMILIES,
    TUNING_SEEDS,
)
from forensics.gym.generate_case import generate_case


def _parse_seeds(raw: str) -> list[int]:
    seeds: list[int] = []
    for part in raw.split(","):
        s = part.strip()
        if s:
            seeds.append(int(s))
    if not seeds:
        raise ValueError("At least one seed must be provided.")
    return seeds


def check_holdout_guard(seeds: list[int], *, final_check: bool) -> bool:
    """Return True if any seed is a hold-out seed; enforce `--final-check` for per-case detail."""
    return any(s in HOLDOUT_SEEDS for s in seeds) and not final_check


def ensure_case_generated(
    seed: int,
    *,
    scale: int = 1,
    gym_root: Path = DEFAULT_GYM_ROOT,
    force_regenerate: bool = False,
) -> Path:
    """Return path to generated case dir for `(seed, scale)`, generating if absent."""
    case_dir = gym_root / f"seed_{seed}_s{scale}"
    if force_regenerate or not (case_dir / "truth.json").is_file() or not (case_dir / "ledger.csv.gz").is_file():
        generate_case(seed=seed, out_dir=case_dir, scale=scale, num_culprits=DEFAULT_CULPRIT_COUNT)
    return case_dir


def compare_with_real_practice(
    *,
    gym_seed: int = 101,
    scale: int = 1,
    practice_dir: Path | None = None,
    gym_root: Path = DEFAULT_GYM_ROOT,
) -> dict[str, Any]:
    """Run the production scanner in scan-only mode on real Practice and a gym case and compare lead mixes."""
    prac_path = practice_dir or REAL_PRACTICE_FALLBACK_DIR
    if not (prac_path / "ledger.csv.gz").is_file():
        raise FileNotFoundError(f"Real Practice dataset not found at {prac_path}")

    gym_case_dir = ensure_case_generated(gym_seed, scale=scale, gym_root=gym_root)
    real_bundle = run_scan_only_on_dir(prac_path)
    gym_bundle = run_scan_only_on_dir(gym_case_dir)

    def summarize_bundle(b: dict[str, Any]) -> dict[str, Any]:
        typo_counts: Counter[str] = Counter()
        primary_counts: Counter[str] = Counter()
        for lead in b.get("leads") or []:
            typos = lead.get("typologies") or []
            if typos:
                primary_counts[typos[0]] += 1
            for t in typos:
                typo_counts[t] += 1
        return {
            "ledger_rows": b.get("ledger_rows", 0),
            "unique_entries": b.get("unique_entries", 0),
            "runtime_seconds": b.get("runtime_seconds", 0.0),
            "suspects_count": len(b.get("leads") or []),
            "cleared_count": len(b.get("cleared") or []),
            "typology_counts": dict(typo_counts.most_common()),
            "primary_typology_counts": dict(primary_counts.most_common()),
        }

    real_sum = summarize_bundle(real_bundle)
    gym_sum = summarize_bundle(gym_bundle)
    real_typos = set(real_sum["typology_counts"])
    gym_typos = set(gym_sum["typology_counts"])

    return {
        "gym_seed": gym_seed,
        "gym_scale": scale,
        "real_practice": real_sum,
        "gym_case": gym_sum,
        "shared_typologies": sorted(real_typos & gym_typos),
        "only_in_real_practice": sorted(real_typos - gym_typos),
        "only_in_gym_case": sorted(gym_typos - real_typos),
    }


def evaluate_seeds(
    *,
    seeds: list[int],
    pipeline: str = "practice_loop",
    scale: int = 1,
    final_check: bool = False,
    max_leads: int | None = None,
    max_pbc_requests: int = 120,
    max_gemini_calls: int = 200,
    max_wrong_accusations: int = 3,
    gym_root: Path = DEFAULT_GYM_ROOT,
    eval_runs_dir: Path = DEFAULT_EVAL_RUNS_DIR,
    out_path: Path | None = None,
    force_regenerate: bool = False,
    reuse_verdicts_cache: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    """Run the selected pipeline across `seeds`, aggregate metrics, and write a scorecard JSON."""
    if pipeline != "practice_loop":
        raise ValueError(f"Unsupported pipeline {pipeline!r}; supported: 'practice_loop'.")

    redact_holdout_detail = check_holdout_guard(seeds, final_check=final_check)
    if redact_holdout_detail:
        raise PermissionError(
            f"Refusing to run/print per-case detail for HOLD-OUT seeds "
            f"{[s for s in seeds if s in HOLDOUT_SEEDS]} without --final-check. "
            f"Use tuning seeds {list(TUNING_SEEDS)} for iteration, or pass --final-check for blind final scoring."
        )

    per_case: list[dict[str, Any]] = []
    agg_family: dict[str, dict[str, int]] = {
        fam: {"planted": 0, "found": 0, "missed": 0} for fam in SCHEME_FAMILIES
    }
    agg_fooled: Counter[str] = Counter()
    all_fooled_events: list[dict[str, Any]] = []

    for seed in seeds:
        case_dir = ensure_case_generated(seed, scale=scale, gym_root=gym_root, force_regenerate=force_regenerate)
        work_dir = eval_runs_dir / f"{pipeline}_seed_{seed}_s{scale}"
        if verbose:
            print(f"\n==================== GYM EVAL SEED {seed} (scale={scale}) ====================")
        score, _scan_bundle, _state = run_practice_loop_on_gym_case(
            case_dir=case_dir,
            eval_work_dir=work_dir,
            max_leads=max_leads,
            max_pbc_requests=max_pbc_requests,
            max_gemini_calls=max_gemini_calls,
            max_wrong_accusations=max_wrong_accusations,
            reuse_verdicts_cache=reuse_verdicts_cache,
            verbose=verbose,
        )
        per_case.append(score)

        for fam, counts in (score.get("per_scheme_family") or {}).items():
            slot = agg_family.setdefault(fam, {"planted": 0, "found": 0, "missed": 0})
            slot["planted"] += int(counts.get("planted", 0))
            slot["found"] += int(counts.get("found", 0))
            slot["missed"] += int(counts.get("missed", 0))

        for fooled in score.get("fooled_lookalikes") or []:
            agg_fooled[fooled["family"]] += 1
            all_fooled_events.append({"seed": seed, **fooled})

    total_planted = sum(c["planted_culprits"] for c in per_case)
    total_found = sum(c["found_culprits"] for c in per_case)
    total_wrong = sum(c["wrong_accusations"] for c in per_case)
    total_units = sum(c["units_spent"] for c in per_case)
    total_runtime = round(sum(c["runtime_seconds"] for c in per_case), 2)
    total_gemini = sum(int(c.get("gemini_calls_used") or 0) for c in per_case)
    total_proved = sum(c.get("correct_with_proof", 0) for c in per_case)
    total_unproven = sum(c.get("correct_without_proof", 0) for c in per_case)
    total_acc = total_proved + total_unproven + total_wrong
    precision = round(total_proved / total_acc, 4) if total_acc > 0 else 0.0
    recall = round(total_found / total_planted, 4) if total_planted > 0 else 0.0
    units_per_culprit = round(total_units / total_found, 2) if total_found > 0 else None

    scorecard: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "pipeline": pipeline,
        "seeds": seeds,
        "scale": scale,
        "final_check": final_check,
        "tuning_seeds": list(TUNING_SEEDS),
        "holdout_seeds": list(HOLDOUT_SEEDS),
        "integration_seam_note": INTEGRATION_ONE_LINE_CHANGE,
        "totals": {
            "cases": len(per_case),
            "found_culprits": total_found,
            "planted_culprits": total_planted,
            "wrong_accusations": total_wrong,
            "correct_with_proof": total_proved,
            "correct_without_proof": total_unproven,
            "units_spent": total_units,
            "units_per_culprit": units_per_culprit,
            "precision": precision,
            "recall": recall,
            "runtime_seconds": total_runtime,
            "runtime_minutes": round(total_runtime / 60.0, 2),
            "gemini_calls_used": total_gemini,
        },
        "per_scheme_family": {k: v for k, v in agg_family.items() if v["planted"] > 0},
        "fooled_lookalike_counts": dict(agg_fooled.most_common()),
        "fooled_lookalike_events": all_fooled_events,
        "per_case": per_case,
    }

    target_out = out_path or (eval_runs_dir / f"scorecard_{pipeline}_{'-'.join(map(str, seeds))}_s{scale}.json")
    target_out.parent.mkdir(parents=True, exist_ok=True)
    target_out.write_text(json.dumps(scorecard, indent=2), encoding="utf-8")
    scorecard["output_path"] = str(target_out)
    return scorecard


def _print_scorecard(sc: dict[str, Any]) -> None:
    tot = sc["totals"]
    print("\n================ AUDIT CLUE GYM SCORECARD ================")
    print(f"Pipeline: {sc['pipeline']} | Seeds: {sc['seeds']} | Scale: {sc['scale']}")
    print(
        f"TOTAL: found={tot['found_culprits']}/{tot['planted_culprits']} "
        f"| wrong={tot['wrong_accusations']} "
        f"| precision={tot['precision']:.1%} | recall={tot['recall']:.1%} "
        f"| units={tot['units_spent']} | units/culprit={tot['units_per_culprit']} "
        f"| runtime={tot['runtime_seconds']}s ({tot['runtime_minutes']}m) "
        f"| gemini_calls={tot['gemini_calls_used']}"
    )
    print("\n--- Per-Case Summary ---")
    for c in sc["per_case"]:
        print(
            f"  seed={c['seed']} ({c['split']}, FY {c['fiscal_year']}, {c['company_name']}): "
            f"found={c['found_culprits']}/{c['planted_culprits']}, wrong={c['wrong_accusations']}, "
            f"P={c['precision']:.1%}, R={c['recall']:.1%}, units={c['units_spent']}, "
            f"time={c['runtime_seconds']}s, stop={c.get('blocked_reason') or 'completed'}"
        )
    print("\n--- Per-Scheme-Family Breakdown ---")
    for fam, counts in sorted(sc["per_scheme_family"].items()):
        print(f"  {fam:30s} found={counts['found']}/{counts['planted']} (missed={counts['missed']})")
    print("\n--- Look-Alikes That Fooled Us ---")
    if sc["fooled_lookalike_counts"]:
        for fam, cnt in sc["fooled_lookalike_counts"].items():
            print(f"  {fam:30s} fooled={cnt}")
    else:
        print("  (none)")
    print(f"\nScorecard written to: {sc.get('output_path')}")


def main() -> None:
    """CLI entrypoint for Audit Clue gym evaluation and Practice comparison."""
    parser = argparse.ArgumentParser(description="Run end-to-end Audit Clue gym evaluation.")
    parser.add_argument(
        "--seeds",
        type=str,
        default=",".join(map(str, DEFAULT_EVAL_SEEDS)),
        help="Comma-separated seeds (tuning: 101-105, hold-out: 901-905).",
    )
    parser.add_argument("--pipeline", type=str, default="practice_loop", help="Pipeline to evaluate (default: practice_loop).")
    parser.add_argument("--scale", type=int, choices=(1, 10), default=1, help="Case scale (1 or 10).")
    parser.add_argument("--max-leads", type=int, default=None, help="Optional cap on leads investigated per case.")
    parser.add_argument("--max-pbc-requests", type=int, default=120, help="Max PBC requests per case.")
    parser.add_argument("--max-gemini-calls", type=int, default=200, help="Max Gemini calls per case.")
    parser.add_argument("--max-wrong", type=int, default=3, help="Wrong accusation stop limit (default: 3).")
    parser.add_argument("--final-check", action="store_true", help="Required flag to run and print per-case detail for HOLD-OUT seeds 901-905.")
    parser.add_argument("--force-regenerate", action="store_true", help="Regenerate cases even if already present on disk.")
    parser.add_argument("--reuse-verdicts", action="store_true", help="Reuse cached Gemini verdicts under eval workdir.")
    parser.add_argument("--out", type=str, default=None, help="Optional explicit output path for scorecard JSON.")
    parser.add_argument("--compare-practice", action="store_true", help="Run scan-only comparison against real Practice ledger and exit.")
    parser.add_argument("--quiet", action="store_true", help="Reduce per-lead stdout verbosity.")
    args = parser.parse_args()

    seeds = _parse_seeds(args.seeds)

    if args.compare_practice:
        comp = compare_with_real_practice(gym_seed=seeds[0], scale=args.scale)
        print(json.dumps(comp, indent=2))
        return

    try:
        sc = evaluate_seeds(
            seeds=seeds,
            pipeline=args.pipeline,
            scale=args.scale,
            final_check=args.final_check,
            max_leads=args.max_leads,
            max_pbc_requests=args.max_pbc_requests,
            max_gemini_calls=args.max_gemini_calls,
            max_wrong_accusations=args.max_wrong,
            out_path=Path(args.out) if args.out else None,
            force_regenerate=args.force_regenerate,
            reuse_verdicts_cache=args.reuse_verdicts,
            verbose=not args.quiet,
        )
    except PermissionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)

    _print_scorecard(sc)


if __name__ == "__main__":
    main()
