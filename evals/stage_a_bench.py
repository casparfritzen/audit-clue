#!/usr/bin/env python3
"""Stage A Blind Zero-PBC Recall & Look-Alike Precision Scorer (ClickHouse Cloud).

Overview:
    Runs `evals.scheme_miner.mine_schemes_clickhouse(dataset)` strictly blind
    (the miner never queries `audit_clue.truth`), then scores the ranked scheme
    portfolio against ground truth in `audit_clue.truth` (for tuning datasets)
    or local `truth.json` files.

Use Cases:
    - Fast (<2s, 0 PBC, 0 Gemini) Stage A hillclimbing on ClickHouse Cloud Gym
      tuning datasets (e.g. `gym-inject-101`, `101-105`), measuring:
        * culprit `recall@10`, `recall@20`, `recall@all`
        * look-alike contamination in top 10 / top 20
        * per-family hits vs misses (tuning sets only; holdout sets output
          aggregate totals ONLY so holdout truth never leaks).
    - Timing 1M-row scale performance on `scale10` directly on ClickHouse Cloud.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.clickhouse_ingest import DEFAULT_DATABASE, get_clickhouse_client, validate_sql_identifier  # noqa: E402
from evals.scheme_miner import mine_schemes_clickhouse  # noqa: E402
from evals.stage_a_request_plan import candidate_entries as _candidate_entries  # noqa: E402
from evals.stage_a_request_plan import (  # noqa: E402
    REQUEST_BUDGETS,
    focused_request_order,
    paired_request_order,
    ranked_request_order,
)


def score_stage_a_requests(dataset: str, *, allow_holdout: bool = False) -> dict[str, Any]:
    """Grade the initial distinct-entry request order using aggregate counts only."""
    client = get_clickhouse_client()
    db = validate_sql_identifier((os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database")
    params: dict[str, Any] = {"ds": dataset}
    roles = client.query(
        f"SELECT role FROM {db}.cases WHERE dataset_id = {{ds:String}}", parameters=params
    ).result_rows
    role = str(roles[0][0]) if roles else "unknown"
    if role == "holdout" and not allow_holdout:
        raise RuntimeError(f"Dataset '{dataset}' requires --holdout-totals-only.")

    mined = mine_schemes_clickhouse(dataset, db=db)
    orders = {
        "paired": paired_request_order(mined["portfolio"]),
        "ranked": ranked_request_order(mined["portfolio"]),
        "focused": focused_request_order(mined["portfolio"]),
        "recommended": mined["recommended_request_entries"],
    }
    metrics: list[dict[str, Any]] = []
    counts = ["countIf(kind = 'culprit')", "countIf(kind = 'lookalike')"]
    for order, entries in orders.items():
        for budget in REQUEST_BUDGETS:
            parameter = f"{order}_{budget}"
            params[parameter] = entries[:budget]
            overlap = f"hasAny(entry_numbers, {{{parameter}:Array(String)}})"
            counts.extend(f"countIf(kind = '{kind}' AND {overlap})" for kind in ("culprit", "lookalike"))
            metrics.append({"order": order, "budget": budget, "requests": len(entries[:budget])})
    (row,) = client.query(
        f"SELECT {', '.join(counts)} FROM {db}.truth WHERE dataset_id = {{ds:String}}",
        parameters=params,
    ).result_rows
    for metric, exact, lookalikes in zip(metrics, row[2::2], row[3::2], strict=True):
        metric.update(exact_matches=exact, lookalike_matches=lookalikes)
    return {
        "dataset": dataset,
        "role": role,
        "culprits_total": row[0],
        "lookalikes_total": row[1],
        "request_coverage": metrics,
    }


def score_stage_a(dataset: str, *, allow_holdout: bool = False) -> dict[str, Any]:
    """Run blind Stage A miner and score against `audit_clue.truth`."""
    client = get_clickhouse_client()
    db = validate_sql_identifier((os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database")

    role_rows = client.query(
        f"SELECT role, company, planted_culprits, planted_lookalikes FROM {db}.cases WHERE dataset_id = {{ds:String}}",
        parameters={"ds": dataset},
    ).result_rows
    role = str(role_rows[0][0]) if role_rows else "unknown"
    if role == "holdout" and not allow_holdout:
        raise RuntimeError(f"Dataset '{dataset}' has role='holdout'. Pass --holdout-totals-only for aggregate scoring.")

    # 1. Run blind miner (zero access to truth table)
    mined = mine_schemes_clickhouse(dataset, db=db)
    portfolio = mined["portfolio"]

    # 2. Load ground truth ONLY after miner completes
    truth_rows = client.query(
        f"SELECT person, employee_id, kind, family, entry_numbers FROM {db}.truth WHERE dataset_id = {{ds:String}}",
        parameters={"ds": dataset},
    ).result_rows

    culprits = [
        {"person": r[0], "employee_id": r[1], "family": r[3], "entries": set(r[4] or [])}
        for r in truth_rows
        if r[2] == "culprit"
    ]
    lookalikes = [
        {"person": r[0], "employee_id": r[1], "family": r[3], "entries": set(r[4] or [])}
        for r in truth_rows
        if r[2] == "lookalike"
    ]

    # Also resolve supplier/entity names from truth entries in ledger so scheme-level hits count
    # when the miner surfaced the exact right supplier/person/scheme even if a different entry in the same scheme was picked as diag!
    all_truth_entries = sorted({e for t in (culprits + lookalikes) for e in t["entries"]})
    entry_meta: dict[str, dict[str, str]] = {}
    if all_truth_entries:
        em_rows = client.query(
            f"""
            SELECT
                entry_number,
                any(source) AS src,
                any(preparer) AS prep,
                any(approver) AS appr,
                any(memo) AS sample_memo,
                any(trim(extract(memo, '^(.+?) inv '))) AS sup_or_cust
            FROM {db}.ledger
            WHERE dataset = {{ds:String}} AND entry_number IN {{ents:Array(String)}}
            GROUP BY entry_number
            """,
            parameters={"ds": dataset, "ents": all_truth_entries},
        ).result_rows
        for eno, src, prep, appr, memo, ent_name in em_rows:
            entry_meta[str(eno)] = {
                "source": str(src),
                "preparer": str(prep),
                "approver": str(appr),
                "memo": str(memo),
                "entity": str(ent_name),
            }

    def _matches_truth(cand: dict[str, Any], t: dict[str, Any], *, strict_entry_only: bool = False) -> str | None:
        diag = str(cand.get("diagnostic_entry") or "").strip()
        if diag and diag in t["entries"]:
            return "exact_diag_entry"
        c_ents = _candidate_entries(cand)
        if c_ents & t["entries"]:
            return "exact_entry"
        if strict_entry_only:
            return None
        cand_blob = f"{cand.get('title', '')} {cand.get('entity', '')} {cand.get('rationale', '')}".lower()
        if t["person"] and t["person"].lower() in cand_blob:
            return "person_match"
        if t["employee_id"] and str(t["employee_id"]) in cand_blob:
            return "emp_id_match"
        for eno in t["entries"]:
            em = entry_meta.get(eno) or {}
            ent_name = em.get("entity", "").strip().lower()
            if len(ent_name) >= 5 and ent_name in cand_blob:
                return "entity_scheme_match"
        return None

    def _recall_at(
        k: int,
        targets: list[dict[str, Any]],
        *,
        strict_entry_only: bool = False,
    ) -> tuple[int, list[dict[str, Any]]]:
        top_k = portfolio[:k] if k > 0 else portfolio
        details: list[dict[str, Any]] = []
        hit = 0
        for t in targets:
            matched_rank: int | None = None
            matched_how: str | None = None
            matched_fam: str | None = None
            for idx, cand in enumerate(top_k, 1):
                how = _matches_truth(cand, t, strict_entry_only=strict_entry_only)
                if how:
                    matched_rank = idx
                    matched_how = how
                    matched_fam = cand["family"]
                    break
            if matched_rank is not None:
                hit += 1
            details.append(
                {
                    "family": t["family"],
                    "person": t["person"],
                    "entries": sorted(t["entries"]),
                    "hit_rank": matched_rank,
                    "match_type": matched_how,
                    "miner_family": matched_fam,
                }
            )
        return hit, details

    c_at_10, _ = _recall_at(10, culprits)
    c_at_20, _ = _recall_at(20, culprits)
    c_at_all, c_details = _recall_at(0, culprits)
    strict_at_10, _ = _recall_at(10, culprits, strict_entry_only=True)
    strict_at_20, _ = _recall_at(20, culprits, strict_entry_only=True)
    strict_at_all, _ = _recall_at(0, culprits, strict_entry_only=True)
    la_at_10, _ = _recall_at(10, lookalikes)
    la_at_20, la_details = _recall_at(20, lookalikes)

    report: dict[str, Any] = {
        "dataset": dataset,
        "role": role,
        "runtime_seconds": mined["runtime_seconds"],
        "total_candidates": mined["total_candidates"],
        "auto_cleared": mined["auto_cleared_count"],
        "culprits_total": len(culprits),
        "culprit_recall_at_10": c_at_10,
        "culprit_recall_at_20": c_at_20,
        "culprit_recall_at_all": c_at_all,
        "strict_entry_recall_at_10": strict_at_10,
        "strict_entry_recall_at_20": strict_at_20,
        "strict_entry_recall_at_all": strict_at_all,
        "lookalikes_total": len(lookalikes),
        "lookalike_hits_at_10": la_at_10,
        "lookalike_hits_at_20": la_at_20,
    }
    if role != "holdout":
        report["culprit_details"] = c_details
        report["lookalike_details_top20"] = [d for d in la_details if d["hit_rank"] is not None]
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage A blind ClickHouse Cloud recall/precision scorer")
    parser.add_argument("--datasets", nargs="+", default=["gym-inject-101"], help="Datasets to score")
    parser.add_argument("--holdout-totals-only", action="store_true", help="Allow aggregate-only scoring of holdout datasets")
    parser.add_argument("--requests-only", action="store_true", help="Compare initial per-entry request policies")
    args = parser.parse_args()

    for ds in args.datasets:
        if args.requests_only:
            report = score_stage_a_requests(ds, allow_holdout=args.holdout_totals_only)
            print(f"\n=== Stage A request coverage for {ds} (role={report['role']}) ===")
            for metric in report["request_coverage"]:
                print(
                    f"  {metric['order']} @ {metric['budget']} ({metric['requests']} distinct requests) "
                    f"exact={metric['exact_matches']}/{report['culprits_total']} "
                    f"look-alikes={metric['lookalike_matches']}/{report['lookalikes_total']}"
                )
            continue
        r = score_stage_a(ds, allow_holdout=args.holdout_totals_only)
        print(
            f"\n=== Stage A Score: {r['dataset']} (role={r['role']}) | "
            f"runtime={r['runtime_seconds']}s | candidates={r['total_candidates']} | auto_cleared={r['auto_cleared']} ==="
        )
        if r["culprits_total"] > 0:
            print(
                f"  Culprit Recall (scheme): @10={r['culprit_recall_at_10']}/{r['culprits_total']} | "
                f"@20={r['culprit_recall_at_20']}/{r['culprits_total']} | "
                f"@all={r['culprit_recall_at_all']}/{r['culprits_total']}"
            )
            print(
                f"  Culprit Recall (strict entry): @10={r['strict_entry_recall_at_10']}/{r['culprits_total']} | "
                f"@20={r['strict_entry_recall_at_20']}/{r['culprits_total']} | "
                f"@all={r['strict_entry_recall_at_all']}/{r['culprits_total']}"
            )
            print(
                f"  Look-Alike Contamination: @10={r['lookalike_hits_at_10']}/{r['lookalikes_total']} | "
                f"@20={r['lookalike_hits_at_20']}/{r['lookalikes_total']}"
            )
        if "culprit_details" in r:
            print("  Per-culprit breakdown (tuning only):")
            for d in r["culprit_details"]:
                tag = f"HIT #{d['hit_rank']:<2d} ({d['match_type']} via {d['miner_family']})" if d["hit_rank"] else "MISS"
                print(f"    - {d['family']:<38s} {tag:<50s} entries={d['entries'][:2]}")
            if r["lookalike_details_top20"]:
                print("  Look-alikes in top 20:")
                for d in r["lookalike_details_top20"]:
                    print(f"    - {d['family']:<38s} RANK #{d['hit_rank']:<2d} ({d['match_type']} via {d['miner_family']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
