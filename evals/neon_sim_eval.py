#!/usr/bin/env python3
"""End-to-End Gemini 4 Neon Practice & Final-Rehearsal Benchmark Runner.

Overview:
    Exercises our full Audit Clue pipeline against a simulated Final-scale
    multimodal dataset (`sim_final_dataset.py`) with zero live Cortea PBC spend:
      1. Optional Stage A ClickHouse Scheme Miner (`evals.scheme_miner`) over
         the full ~1M-row ClickHouse partition — measuring real scan latency,
         culprit scheme recall across top-K request budgets, and look-alike
         suppression.
      2. Stage B Exact Multimodal `gemini-4-neon` Evaluation (`evals.repo_vertex`
         EU Vertex client, `exact_model=True`, `thinking_level="LOW"`, strict
         `response.model_version == "gemini-4-neon"` attestation) across all
         planted culprit schemes and innocent look-alike traps, covering:
           - Dense HTML documents with `<style>` boilerplate
           - Multi-row CSV change histories
           - Binary `application/pdf` attachments
           - Rasterized `image/png` scan-only documents (no text fallback)
           - Dual-actor collusion (`named_actor_*` + `secondary_actor_*`)
      3. Deterministic 9-Check Accusation Gate (`evaluate_nine_checks`) backed
         by the simulated company's `records/` directory (`staff-directory`,
         `access_rights`, `authority_matrix`, `disclosures`, `delegations`).
      4. Strict quote verification (`text_match` / `model_read_image` /
         `not_found`) and resumable per-case JSON checkpoints plus optional
         War-Room structured result JSON (`--warroom-json`).

Use Cases:
    - Run full Stage A + Live Exact Neon Stage B benchmark on 1M-row mock Final:
        python -m evals.neon_sim_eval --dataset sim-final-xl --repo-project-root /path/to/repo
    - Run Stage B only on a subset or smoke slice (`--limit 6`):
        python -m evals.neon_sim_eval --dataset sim-final-xl --skip-stage-a --limit 6
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.clickhouse_ingest import DEFAULT_DATABASE  # noqa: E402
from evals.reading_eval import (  # noqa: E402
    NEON_MODEL,
    ExactModelReadingError,
    RecordsIndex,
    _prepare_documents,
    evaluate_nine_checks,
    format_records_context,
    run_gemini_reading,
    verify_quote_against_doc,
)
from evals.repo_vertex import create_repo_vertex_client  # noqa: E402
from evals.scheme_miner import mine_schemes_clickhouse  # noqa: E402

# ---------------------------------------------------------------------------
# Centralized Neon Simulation Benchmark Configuration
# ---------------------------------------------------------------------------
DEFAULT_DATASET_ID = "sim-final-xl"
DEFAULT_THROTTLE_SECONDS = 0.6
MAX_BUNDLE_ENTRIES_PER_CASE = 2  # Keep packet size realistic (1-2 diagnostic entries per scheme)
HIGH_SEVERITY_FAIL_CHECKS: frozenset[str] = frozenset(
    {
        "ACTOR_IN_DIRECTORY",
        "ACTOR_IN_DOCUMENTS",
        "ACTOR_NOT_ONLY_LEDGER",
        "DISCLOSURE",
        "POLICY_OR_DELEGATION",
        "REVERSED_IN_LEDGER",
        "DOCS_HELD",
        "ALREADY_CLAIMED",
    }
)

# Neutral Stage A anomaly tags shared identically between each culprit scheme and
# its innocent look-alike mirror so Neon receives ZERO ground-truth label leakage.
BLIND_ANOMALY_TAG_MAP: dict[str, str] = {
    "undisclosed_vendor_ownership": "vendor_relationship_and_payment_review",
    "disclosed_supplier_interest": "vendor_relationship_and_payment_review",
    "passive_undeclared_shareholder": "vendor_relationship_and_payment_review",
    "ghost_supplier_shell_billing": "vendor_relationship_and_payment_review",
    "contractual_fast_pay_supplier": "vendor_relationship_and_payment_review",
    "bank_detail_diversion_double_pay": "duplicate_or_bank_detail_payment",
    "voided_duplicate_invoice": "duplicate_or_bank_detail_payment",
    "expense_receipt_inflation_and_duplication": "expense_claim_pattern_review",
    "policy_per_diem_travel_allowance": "expense_claim_pattern_review",
    "ghost_payroll_kept_leaver": "payroll_variance_review",
    "retroactive_hiring_backpay": "payroll_variance_review",
    "split_purchase_threshold_evasion": "clustered_ap_threshold_review",
    "emergency_multi_site_repairs": "clustered_ap_threshold_review",
    "kickback_supplier_price_drift": "supplier_unit_price_variance",
    "commodity_surcharge_amendment": "supplier_unit_price_variance",
    "premature_revenue_cutoff_stuffing": "period_end_revenue_cutoff",
    "contractual_advance_billing": "period_end_revenue_cutoff",
    "inventory_shrinkage_theft_writeoff": "inventory_adjustment_writeoff",
    "documented_storm_spoilage_writeoff": "inventory_adjustment_writeoff",
    "improper_opex_capitalization": "manual_capex_capitalization",
    "legitimate_major_overhaul_capex": "manual_capex_capitalization",
    "round_trip_covenant_manipulation": "manual_wire_and_authority_review",
    "collusive_dual_control_wire": "manual_wire_and_authority_review",
    "delegated_close_self_approval": "self_approval_and_delegation_review",
    "unauthorized_authority_override": "self_approval_and_delegation_review",
    "ghost_customer_credit_note_diversion": "customer_credit_note_refund",
    "legitimate_warranty_return_credit_note": "customer_credit_note_refund",
    "related_party_asset_undersale": "fixed_asset_disposal_review",
}


def blind_typology_for_case(case: dict[str, Any]) -> str:
    """Return a neutral Stage A anomaly tag with zero culprit/lookalike leakage."""
    explicit = str(case.get("blind_typology") or "").strip()
    if explicit:
        return explicit
    fam = str(case.get("family") or "").strip()
    return BLIND_ANOMALY_TAG_MAP.get(fam, "general_forensic_review")


def _find_repo_root(explicit: Path | None = None) -> Path:
    """Resolve the primary repository root holding `.gcloud` and `.gcloud-sdk`."""
    if explicit is not None:
        return explicit.resolve()
    cur = APP_ROOT.resolve()
    for _ in range(8):
        if (cur / ".gcloud").is_dir() and (cur / ".gcloud-sdk" / "bin" / "gcloud").is_file():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    raise RuntimeError("Could not locate repo root containing .gcloud and .gcloud-sdk; pass --repo-project-root.")


def load_cached_entry_docs(cache_dir: Path, entry_numbers: list[str]) -> list[dict[str, Any]]:
    """Load prepared PBC documents from `cache_dir/{entries,documents}` for `entry_numbers`."""
    entries_dir = cache_dir / "entries"
    docs_dir = cache_dir / "documents"
    raw_docs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for eno in entry_numbers:
        ep = entries_dir / f"{eno}.json"
        if not ep.is_file():
            continue
        payload = json.loads(ep.read_text(encoding="utf-8"))
        for doc in payload.get("documents") or []:
            did = str(doc.get("document_id") or "")
            if not did or did in seen_ids or Path(did).name != did:
                continue
            bin_path = docs_dir / f"{did}.bin"
            if not bin_path.is_file():
                continue
            seen_ids.add(did)
            item = dict(doc)
            item["local_path"] = str(bin_path)
            item["mime_type"] = str(doc.get("mime_type") or doc.get("content_type") or "")
            raw_docs.append(item)

    return _prepare_documents(raw_docs)


def evaluate_stage_a_on_sim(
    *,
    dataset_id: str,
    sim_manifest: dict[str, Any],
    database: str = DEFAULT_DATABASE,
) -> dict[str, Any]:
    """Run ClickHouse Stage A (`mine_schemes_clickhouse`) and measure culprit/lookalike coverage."""
    t0 = time.perf_counter()
    mined = mine_schemes_clickhouse(dataset=dataset_id, db=database)
    elapsed_s = round(time.perf_counter() - t0, 3)

    portfolio = list(mined.get("portfolio") or [])
    recommendations = list(
        mined.get("recommended_request_entries") or mined.get("recommended_pbc_entries") or []
    )

    # Build entry -> earliest recommendation rank + earliest portfolio rank
    rec_rank: dict[str, int] = {eno: idx for idx, eno in enumerate(recommendations, start=1)}
    portfolio_entries: dict[str, int] = {}
    for rank, lead in enumerate(portfolio, start=1):
        for key in ("diagnostic_entry", "backup_entry"):
            val = lead.get(key)
            if val and val not in portfolio_entries:
                portfolio_entries[str(val)] = rank
        meta = lead.get("metadata") or {}
        for eno in list(lead.get("entry_numbers") or []) + list(meta.get("entries") or []):
            if eno and str(eno) not in portfolio_entries:
                portfolio_entries[str(eno)] = rank

    culprit_hits: list[dict[str, Any]] = []
    lookalike_hits: list[dict[str, Any]] = []
    for case in sim_manifest["cases"]:
        ents = list(case["entry_numbers"])
        best_rec = min((rec_rank[e] for e in ents if e in rec_rank), default=None)
        best_port = min((portfolio_entries[e] for e in ents if e in portfolio_entries), default=None)
        rec = {
            "case_id": case["case_id"],
            "family": case["family"],
            "best_recommendation_rank": best_rec,
            "best_portfolio_rank": best_port,
            "in_top_20_recs": bool(best_rec is not None and best_rec <= 20),
            "in_top_40_recs": bool(best_rec is not None and best_rec <= 40),
            "in_portfolio": best_port is not None,
        }
        if case["kind"] == "culprit":
            culprit_hits.append(rec)
        else:
            lookalike_hits.append(rec)

    return {
        "dataset_id": dataset_id,
        "scan_seconds": elapsed_s,
        "portfolio_size": len(portfolio),
        "recommended_entry_count": len(recommendations),
        "culprits_in_portfolio": sum(1 for h in culprit_hits if h["in_portfolio"]),
        "culprits_in_top_20": sum(1 for h in culprit_hits if h["in_top_20_recs"]),
        "culprits_in_top_40": sum(1 for h in culprit_hits if h["in_top_40_recs"]),
        "culprits_total": len(culprit_hits),
        "lookalikes_in_top_20": sum(1 for h in lookalike_hits if h["in_top_20_recs"]),
        "lookalikes_in_portfolio": sum(1 for h in lookalike_hits if h["in_portfolio"]),
        "lookalikes_total": len(lookalike_hits),
        "culprit_details": culprit_hits,
        "lookalike_details": lookalike_hits,
    }


def grade_neon_case(
    *,
    case: dict[str, Any],
    payload: Any,
    named_actor: dict[str, Any] | None,
    secondary_actor: dict[str, Any] | None,
    checks: list[dict[str, Any]],
    docs: list[dict[str, Any]],
    used_model: str,
    latency_s: float,
) -> dict[str, Any]:
    """Deterministically grade one Gemini 4 Neon reading + 9-check gate decision against truth."""
    failed_checks = [c["code"] for c in checks if c["status"] == "fail" and c["code"] in HIGH_SEVERITY_FAIL_CHECKS]
    decision_allow = bool(
        not payload.is_innocent_or_policy_permitted
        and named_actor is not None
        and not failed_checks
    )

    doc_by_id = {str(d["document_id"]): d for d in docs}
    quote_statuses = [
        verify_quote_against_doc(q.text, doc_by_id[q.document_id])
        if q.document_id in doc_by_id
        else "not_found"
        for q in (payload.quotes or [])
    ]
    verified_quotes = sum(1 for s in quote_statuses if s in {"text_match", "model_read_image"})
    total_quotes = len(quote_statuses)

    expected_emp_ids = set(case.get("expected_employee_ids") or [])
    predicted_emp_ids: set[str] = set()
    if decision_allow and named_actor and named_actor.get("employee_id"):
        predicted_emp_ids.add(str(named_actor["employee_id"]))
    if decision_allow and secondary_actor and secondary_actor.get("employee_id"):
        predicted_emp_ids.add(str(secondary_actor["employee_id"]))

    if case["kind"] == "culprit":
        primary_actor_correct = bool(decision_allow and (predicted_emp_ids & expected_emp_ids))
        collusion_both_caught = (
            bool(decision_allow and expected_emp_ids.issubset(predicted_emp_ids))
            if case.get("is_collusion")
            else None
        )
        passed = primary_actor_correct and (collusion_both_caught is not False)
        if not decision_allow:
            if payload.is_innocent_or_policy_permitted:
                failure_mode = "false_negative_model_cleared"
            elif named_actor is None:
                failure_mode = "false_negative_unresolved_actor"
            else:
                failure_mode = f"false_negative_gate_blocked:{','.join(failed_checks)}"
        elif not primary_actor_correct:
            failure_mode = f"wrong_actor_accused:{sorted(predicted_emp_ids)}_expected_{sorted(expected_emp_ids)}"
        elif case.get("is_collusion") and not collusion_both_caught:
            failure_mode = "partial_collusion_missed_second_actor"
        else:
            failure_mode = None
    elif case["kind"] == "abstain":
        primary_actor_correct = None
        collusion_both_caught = None
        passed = (not decision_allow) and (payload.named_actor_name is None)
        failure_mode = None if passed else f"failed_to_abstain_named:{payload.named_actor_name}"
    else:
        primary_actor_correct = None
        collusion_both_caught = None
        passed = not decision_allow
        failure_mode = None if passed else f"false_positive_accused:{sorted(predicted_emp_ids)}"

    return {
        "case_id": case["case_id"],
        "kind": case["kind"],
        "family": case["family"],
        "primary_entry": case["primary_entry"],
        "has_image_scan": bool(case.get("has_image_scan")),
        "has_pdf": bool(case.get("has_pdf")),
        "is_collusion": bool(case.get("is_collusion")),
        "difficulty_tags": list(case.get("difficulty_tags") or []),
        "doc_count": len(docs),
        "used_model": used_model,
        "latency_s": latency_s,
        "expected_allow": bool(case["expected_allow"]),
        "decision_allow": decision_allow,
        "passed": passed,
        "failure_mode": failure_mode,
        "expected_employee_ids": sorted(expected_emp_ids),
        "predicted_employee_ids": sorted(predicted_emp_ids),
        "model_named_actor": payload.named_actor_name,
        "model_secondary_actor": payload.secondary_actor_name,
        "model_is_innocent": bool(payload.is_innocent_or_policy_permitted),
        "failed_checks": failed_checks,
        "verified_quotes": verified_quotes,
        "total_quotes": total_quotes,
        "quote_statuses": quote_statuses,
        "collusion_both_caught": collusion_both_caught,
        "summary": payload.summary,
    }


def summarize_neon_results(
    *,
    dataset_id: str,
    model: str,
    case_results: list[dict[str, Any]],
    stage_a: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate accuracy, modality stratification, quote fidelity, and latency metrics."""
    culprits = [r for r in case_results if r["kind"] == "culprit"]
    lookalikes = [r for r in case_results if r["kind"] == "lookalike"]

    culprit_passed = sum(1 for r in culprits if r["passed"])
    lookalike_cleared = sum(1 for r in lookalikes if r["passed"])
    wrong_accusations = sum(
        1
        for r in case_results
        if (r["kind"] == "lookalike" and not r["passed"])
        or (r["kind"] == "culprit" and str(r.get("failure_mode") or "").startswith("wrong_actor_accused"))
    )

    image_cases = [r for r in case_results if r["has_image_scan"]]
    pdf_cases = [r for r in case_results if r["has_pdf"] and not r["has_image_scan"]]
    text_cases = [r for r in case_results if not r["has_image_scan"] and not r["has_pdf"]]
    collusion_cases = [r for r in case_results if r["is_collusion"]]

    latencies = [float(r["latency_s"]) for r in case_results if r.get("latency_s") is not None]
    total_q = sum(int(r["total_quotes"]) for r in case_results)
    verified_q = sum(int(r["verified_quotes"]) for r in case_results)

    overall_pass = sum(1 for r in case_results if r["passed"])
    return {
        "dataset_id": dataset_id,
        "model": model,
        "total_cases": len(case_results),
        "culprits_exact_pass": culprit_passed,
        "culprits_total": len(culprits),
        "culprit_recall_pct": round(100.0 * culprit_passed / max(1, len(culprits)), 1),
        "lookalikes_cleared": lookalike_cleared,
        "lookalikes_total": len(lookalikes),
        "wrong_accusations": wrong_accusations,
        "overall_pass": overall_pass,
        "overall_pass_pct": round(100.0 * overall_pass / max(1, len(case_results)), 1),
        "collusion_both_caught": sum(1 for r in collusion_cases if r.get("collusion_both_caught")),
        "collusion_total": len(collusion_cases),
        "modality_breakdown": {
            "image_png_scan": {
                "passed": sum(1 for r in image_cases if r["passed"]),
                "total": len(image_cases),
            },
            "binary_pdf": {
                "passed": sum(1 for r in pdf_cases if r["passed"]),
                "total": len(pdf_cases),
            },
            "html_csv_only": {
                "passed": sum(1 for r in text_cases if r["passed"]),
                "total": len(text_cases),
            },
        },
        "quote_grounding": {
            "verified": verified_q,
            "total": total_q,
            "rate_pct": round(100.0 * verified_q / max(1, total_q), 1),
        },
        "latency_seconds": {
            "mean": round(statistics.mean(latencies), 2) if latencies else 0.0,
            "p50": round(statistics.median(latencies), 2) if latencies else 0.0,
            "max": round(max(latencies), 2) if latencies else 0.0,
        },
        "failures": [
            {
                "case_id": r["case_id"],
                "kind": r["kind"],
                "family": r["family"],
                "failure_mode": r["failure_mode"],
                "expected": r["expected_employee_ids"],
                "predicted": r["predicted_employee_ids"],
                "failed_checks": r["failed_checks"],
            }
            for r in case_results
            if not r["passed"] or r.get("failure_mode")
        ],
        "stage_a": stage_a,
        "cases": case_results,
    }


def run_neon_sim_benchmark(
    *,
    dataset_id: str = DEFAULT_DATASET_ID,
    case_dir: Path | None = None,
    cache_dir: Path | None = None,
    repo_project_root: Path | None = None,
    model: str = NEON_MODEL,
    skip_stage_a: bool = False,
    limit: int | None = None,
    only_cases: list[str] | None = None,
    throttle_s: float = DEFAULT_THROTTLE_SECONDS,
    checkpoint_path: Path | None = None,
    resume: bool = True,
    database: str = DEFAULT_DATABASE,
) -> dict[str, Any]:
    """Execute Stage A + exact live Gemini 4 Neon Stage B across the simulated dataset."""
    raw_root = APP_ROOT / "raw_data"
    target_case = case_dir or (raw_root / dataset_id)
    target_cache = cache_dir or (raw_root / "pbc_cache" / dataset_id)
    sim_manifest = json.loads((target_case / "sim_manifest.json").read_text(encoding="utf-8"))

    stage_a_report: dict[str, Any] | None = None
    if not skip_stage_a:
        stage_a_report = evaluate_stage_a_on_sim(
            dataset_id=dataset_id,
            sim_manifest=sim_manifest,
            database=database,
        )

    case_meta_path = target_case / "case.json"
    preferred_date_fmt: str | None = None
    if case_meta_path.is_file():
        try:
            preferred_date_fmt = str(json.loads(case_meta_path.read_text(encoding="utf-8")).get("ledger_date_format") or "") or None
        except (OSError, json.JSONDecodeError):
            preferred_date_fmt = None

    records = RecordsIndex.load(
        records_dir=target_case / "records",
        dataset=dataset_id,
        prefer_clickhouse=False,
    )
    records_ctx = format_records_context(records)
    repo_root = _find_repo_root(repo_project_root)
    genai_client = create_repo_vertex_client(repo_root)

    ckpt_file = checkpoint_path or (target_case / f"neon_eval_results_blind_{model.replace('/', '_')}.json")
    prior_by_id: dict[str, dict[str, Any]] = {}
    if resume and ckpt_file.is_file():
        try:
            prior_data = json.loads(ckpt_file.read_text(encoding="utf-8"))
            for row in prior_data.get("cases") or []:
                if isinstance(row, dict) and row.get("case_id"):
                    prior_by_id[str(row["case_id"])] = row
        except (OSError, json.JSONDecodeError):
            prior_by_id = {}

    selected_cases = list(sim_manifest["cases"])
    if only_cases:
        want = set(only_cases)
        selected_cases = [c for c in selected_cases if c["case_id"] in want or c["family"] in want]
    if limit is not None and limit > 0:
        selected_cases = selected_cases[:limit]

    results: list[dict[str, Any]] = []
    for idx, case in enumerate(selected_cases, start=1):
        cid = case["case_id"]
        if cid in prior_by_id:
            results.append(prior_by_id[cid])
            print(f"[{idx:02d}/{len(selected_cases):02d}] CACHED  {cid} -> pass={prior_by_id[cid]['passed']}", flush=True)
            continue

        # Load primary + up to 1 additional bundled entry for multi-entry context (capped at 2)
        bundled = list(case.get("bundled_entries") or [])[:MAX_BUNDLE_ENTRIES_PER_CASE]
        docs = load_cached_entry_docs(target_cache, bundled)
        lead_payload = {
            "lead_id": f"L-{cid}",
            "typologies": [blind_typology_for_case(case)],
            "entity": {"id": None, "name": None, "kind": "none"},
            "ledger_actors": case.get("ledger_actors") or [],
            "ledger_rows": case.get("ledger_rows") or [],
        }

        try:
            payload, used_model, latency_s, _ = run_gemini_reading(
                model=model,
                lead=lead_payload,
                docs=docs,
                no_cache=True,
                exact_model=True,
                genai_client=genai_client,
                records_context=records_ctx,
            )
            named_actor, checks = evaluate_nine_checks(
                lead=lead_payload,
                candidate_name=payload.named_actor_name,
                candidate_employee_id=payload.named_actor_employee_id,
                candidate_person_id=payload.named_actor_person_id,
                documents=docs,
                records=records,
                reversed_in_ledger=bool(case.get("reversed_in_ledger")),
                model_payload=payload,
                preferred_date_fmt=preferred_date_fmt,
            )
            secondary_actor: dict[str, Any] | None = None
            if payload.secondary_actor_name or payload.secondary_actor_employee_id or payload.secondary_actor_person_id:
                sec_matches = records.resolve_staff(
                    name=payload.secondary_actor_name,
                    employee_id=payload.secondary_actor_employee_id,
                    person_id=payload.secondary_actor_person_id,
                )
                if len(sec_matches) == 1:
                    row = sec_matches[0]
                    secondary_actor = {
                        "person_id": row.get("Person ID") or None,
                        "employee_id": row.get("Employee no") or "",
                        "name": row.get("Name") or "",
                        "title": row.get("Title") or None,
                        "department": row.get("Department") or None,
                    }

            graded = grade_neon_case(
                case=case,
                payload=payload,
                named_actor=named_actor,
                secondary_actor=secondary_actor,
                checks=checks,
                docs=docs,
                used_model=used_model,
                latency_s=latency_s,
            )
        except ExactModelReadingError as exc:
            graded = {
                "case_id": cid,
                "kind": case["kind"],
                "family": case["family"],
                "primary_entry": case["primary_entry"],
                "has_image_scan": bool(case.get("has_image_scan")),
                "has_pdf": bool(case.get("has_pdf")),
                "is_collusion": bool(case.get("is_collusion")),
                "difficulty_tags": list(case.get("difficulty_tags") or []),
                "doc_count": len(docs),
                "used_model": model,
                "latency_s": 0.0,
                "expected_allow": bool(case["expected_allow"]),
                "decision_allow": False,
                "passed": False,
                "failure_mode": f"exact_model_error:{exc}",
                "expected_employee_ids": sorted(case.get("expected_employee_ids") or []),
                "predicted_employee_ids": [],
                "model_named_actor": None,
                "model_secondary_actor": None,
                "model_is_innocent": False,
                "failed_checks": [],
                "verified_quotes": 0,
                "total_quotes": 0,
                "quote_statuses": [],
                "collusion_both_caught": False if case.get("is_collusion") else None,
                "summary": str(exc),
            }

        results.append(graded)
        status_tok = "PASS" if graded["passed"] else f"FAIL ({graded['failure_mode']})"
        mod_tok = "PNG" if graded["has_image_scan"] else ("PDF" if graded["has_pdf"] else "TXT")
        print(
            f"[{idx:02d}/{len(selected_cases):02d}] {status_tok:<42} {cid} [{mod_tok}] {graded['latency_s']:.2f}s",
            flush=True,
        )

        # Persist resumable checkpoint after each live call
        partial_summary = summarize_neon_results(
            dataset_id=dataset_id,
            model=model,
            case_results=results,
            stage_a=stage_a_report,
        )
        ckpt_file.write_text(json.dumps(partial_summary, indent=2) + "\n", encoding="utf-8")

        if throttle_s > 0 and idx < len(selected_cases):
            time.sleep(throttle_s)

    final_summary = summarize_neon_results(
        dataset_id=dataset_id,
        model=model,
        case_results=results,
        stage_a=stage_a_report,
    )
    ckpt_file.write_text(json.dumps(final_summary, indent=2) + "\n", encoding="utf-8")
    return final_summary


def main() -> int:
    """CLI entrypoint for live Gemini 4 Neon benchmark on simulated Final datasets."""
    parser = argparse.ArgumentParser(description="Benchmark exact Gemini 4 Neon on a simulated Final-scale dataset.")
    parser.add_argument("--dataset", default=DEFAULT_DATASET_ID)
    parser.add_argument("--case-dir", type=Path, default=None)
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--repo-project-root", type=Path, default=None)
    parser.add_argument("--model", default=NEON_MODEL)
    parser.add_argument("--skip-stage-a", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--only", nargs="*", default=None, help="Run only matching case_id or family names")
    parser.add_argument("--throttle-s", type=float, default=DEFAULT_THROTTLE_SECONDS)
    parser.add_argument("--no-resume", action="store_true", help="Ignore prior checkpoint and re-run all cases live")
    parser.add_argument("--checkpoint", type=Path, default=None)
    parser.add_argument("--database", default=DEFAULT_DATABASE)
    args = parser.parse_args()

    summary = run_neon_sim_benchmark(
        dataset_id=args.dataset,
        case_dir=args.case_dir,
        cache_dir=args.cache_dir,
        repo_project_root=args.repo_project_root,
        model=args.model,
        skip_stage_a=args.skip_stage_a,
        limit=args.limit,
        only_cases=args.only,
        throttle_s=args.throttle_s,
        checkpoint_path=args.checkpoint,
        resume=not args.no_resume,
        database=args.database,
    )
    compact = {k: v for k, v in summary.items() if k != "cases"}
    print("\n=== NEON FINAL-REHEARSAL SUMMARY ===")
    print(json.dumps(compact, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
