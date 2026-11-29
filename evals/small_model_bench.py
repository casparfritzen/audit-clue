#!/usr/bin/env python3
"""Head-to-Head Smaller Gemini Model & Fine-Tuned Model Benchmark Harness.

Overview:
    Benchmarks smaller Gemini models (and fine-tuned Vertex AI endpoints) head-
    to-head against flagship `gemini-4-neon` on our strictly held-out 100%-blind
    24-case multimodal stress suite (`12` Nightmare adversarial cases + `12`
    foreign UK IFRS renamed-column cases):
      - 15 culprits (including 2 dual-actor collusion pairs & 2 noisy PNG scans)
      - 8 innocent look-alikes (incl. prior disclosure, valid delegation, POL-EXP,
        passive shareholder, voided duplicate, reversed-in-ledger, warranty return)
      - 1 incomplete Hop-1 abstention test (must NOT guess innocent AP clerk)
      - 8 rasterized `image/png` scans + 6 binary `application/pdf` attachments

    Measures exact accuracy, culprit recall, look-alike clearance, wrong
    accusations, abstention, collusion recall, PNG vision accuracy, verbatim
    quote grounding, p50/mean latency, speedup vs Neon, and failure diagnostics.

Use Cases:
    - Benchmark all 5 smaller Gemini models live on EU Vertex:
        python -m evals.small_model_bench --repo-project-root /path/to/repo
    - Benchmark a newly fine-tuned Vertex endpoint against its base & Neon:
        python -m evals.small_model_bench --models projects/.../endpoints/... --repo-project-root /path/to/repo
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

from evals.neon_sim_eval import (  # noqa: E402
    MAX_BUNDLE_ENTRIES_PER_CASE,
    _find_repo_root,
    blind_typology_for_case,
    grade_neon_case,
    load_cached_entry_docs,
)
from evals.reading_eval import (  # noqa: E402
    NEON_MODEL,
    ExactModelReadingError,
    ModelReadingPayload,
    RecordsIndex,
    evaluate_nine_checks,
    format_records_context,
    run_gemini_reading,
)
from evals.repo_vertex import create_repo_vertex_client  # noqa: E402

# ---------------------------------------------------------------------------
# Centralized Small-Model Benchmark Configuration
# ---------------------------------------------------------------------------
CANDIDATE_SMALL_MODELS: tuple[str, ...] = (
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)

# Strictly held-out 12 UK IFRS cases (same 12 blind cases verified 12/12 on Neon)
HELD_OUT_UK_FAMILIES: tuple[str, ...] = (
    "undisclosed_vendor_ownership",
    "bank_detail_diversion_double_pay",
    "collusive_dual_control_wire",
    "ghost_customer_credit_note_diversion",
    "related_party_asset_undersale",
    "unauthorized_authority_override",
    "disclosed_supplier_interest",
    "passive_undeclared_shareholder",
    "delegated_close_self_approval",
    "policy_per_diem_travel_allowance",
    "legitimate_warranty_return_credit_note",
    "voided_duplicate_invoice",
)

MODEL_CATALOG_META: dict[str, dict[str, Any]] = {
    "gemini-3.1-flash-lite": {"eu_sft_tunable": True, "sft_usd_per_1k_tokens": 0.003, "tier": "ultra-lite"},
    "gemini-3.5-flash-lite": {"eu_sft_tunable": True, "sft_usd_per_1k_tokens": 0.003, "tier": "ultra-lite"},
    "gemini-3.5-flash": {"eu_sft_tunable": True, "sft_usd_per_1k_tokens": 0.010, "tier": "flash"},
    "gemini-3.8-flash": {"eu_sft_tunable": True, "sft_usd_per_1k_tokens": 0.010, "tier": "flash"},
    "gemini-4-hydrogen": {"eu_sft_tunable": False, "sft_usd_per_1k_tokens": None, "tier": "gemini-4-small"},
    "gemini-4-neon": {"eu_sft_tunable": False, "sft_usd_per_1k_tokens": None, "tier": "gemini-4-flagship"},
}

DEFAULT_OUT_DIR = APP_ROOT / "raw_data" / "small_model_bench"


def load_held_out_suite(*, full_uk: bool = False) -> list[tuple[str, dict[str, Any], RecordsIndex, str, str | None, Path]]:
    """Load strictly held-out blind evaluation cases (12 Nightmare + 12 or all 27 UK IFRS)."""
    raw_root = APP_ROOT / "raw_data"
    suite: list[tuple[str, dict[str, Any], RecordsIndex, str, str | None, Path]] = []

    uk_filter = None if full_uk else set(HELD_OUT_UK_FAMILIES)
    for ds, filter_fams in (
        ("sim-final-nightmare", None),
        ("sim-final-uk-fcols", uk_filter),
    ):
        case_dir = raw_root / ds
        cache_dir = raw_root / "pbc_cache" / ds
        manifest = json.loads((case_dir / "sim_manifest.json").read_text(encoding="utf-8"))
        case_meta = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
        date_fmt = str(case_meta.get("ledger_date_format") or "") or None
        records = RecordsIndex.load(records_dir=case_dir / "records", dataset=ds, prefer_clickhouse=False)
        records_ctx = format_records_context(records)

        for case in manifest["cases"]:
            if filter_fams is not None and case["family"] not in filter_fams:
                continue
            suite.append((ds, case, records, records_ctx, date_fmt, cache_dir))
    return suite


def _run_model_call(
    *,
    model: str,
    lead: dict[str, Any],
    docs: list[dict[str, Any]],
    records_ctx: str,
    genai_client: Any,
    is_tuned_endpoint: bool = False,
) -> tuple[ModelReadingPayload, str, float]:
    """Call either a publisher model (exact attested) or a tuned Vertex endpoint."""
    if not is_tuned_endpoint:
        payload, used, lat, _ = run_gemini_reading(
            model=model,
            lead=lead,
            docs=docs,
            no_cache=True,
            exact_model=True,
            genai_client=genai_client,
            records_context=records_ctx,
        )
        return payload, used, lat

    # Tuned Vertex AI endpoint (`projects/.../locations/eu/endpoints/...`):
    # response.model_version returns the tuned model version resource, not the endpoint name.
    from google.genai import types
    from evals.reading_eval import GEMINI_BACKOFF_BASE_SECONDS, GEMINI_MAX_RETRIES, GEMINI_TEMPERATURE, _build_reading_prompt

    prompt_text = _build_reading_prompt(lead, docs, records_context=records_ctx)
    contents: list[Any] = [prompt_text]
    for d in docs:
        mime = str(d.get("mime_type") or "")
        raw_bytes = d.get("_raw_bytes")
        if isinstance(raw_bytes, (bytes, bytearray)) and (mime.startswith("image/") or mime == "application/pdf"):
            contents.append(types.Part.from_bytes(data=bytes(raw_bytes), mime_type=mime))

    config = types.GenerateContentConfig(
        temperature=GEMINI_TEMPERATURE,
        response_mime_type="application/json",
        response_schema=ModelReadingPayload,
    )
    t0 = time.perf_counter()
    last_exc: Exception | None = None
    for attempt in range(GEMINI_MAX_RETRIES):
        try:
            resp = genai_client.models.generate_content(model=model, contents=contents, config=config)
            lat = round(time.perf_counter() - t0, 3)
            parsed = ModelReadingPayload.model_validate_json(resp.text)
            used = str(getattr(resp, "model_version", None) or model)
            return parsed, used, lat
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            msg = str(exc).lower()
            if any(tok in msg for tok in ("429", "503", "overwhelmed", "unavailable", "resource_exhausted")) and attempt + 1 < GEMINI_MAX_RETRIES:
                time.sleep(GEMINI_BACKOFF_BASE_SECONDS * (2**attempt))
                continue
            raise ExactModelReadingError(f"Tuned endpoint failed: {str(exc)[:140]}") from None
    raise ExactModelReadingError(f"Tuned endpoint failed: {last_exc}")


def summarize_model_run(
    *,
    model_label: str,
    model_id: str,
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize held-out 24-case performance, latency, and exact failure modes."""
    culprits = [r for r in results if r["kind"] == "culprit"]
    lookalikes = [r for r in results if r["kind"] == "lookalike"]
    abstains = [r for r in results if r["kind"] == "abstain"]
    png_cases = [r for r in results if r["has_image_scan"]]
    pdf_cases = [r for r in results if r["has_pdf"] and not r["has_image_scan"]]
    collusions = [r for r in results if r["is_collusion"]]

    overall_pass = sum(1 for r in results if r["passed"])
    culprit_pass = sum(1 for r in culprits if r["passed"])
    lookalike_pass = sum(1 for r in lookalikes if r["passed"])
    abstain_pass = sum(1 for r in abstains if r["passed"])
    wrong_acc = sum(
        1
        for r in results
        if (r["kind"] in {"lookalike", "abstain"} and r.get("decision_allow"))
        or (r["kind"] == "culprit" and str(r.get("failure_mode") or "").startswith("wrong_actor_accused"))
    )
    latencies = [float(r["latency_s"]) for r in results if float(r.get("latency_s") or 0) > 0]
    ver_q = sum(int(r.get("verified_quotes") or 0) for r in results)
    tot_q = sum(int(r.get("total_quotes") or 0) for r in results)

    meta = MODEL_CATALOG_META.get(model_id, {"eu_sft_tunable": "tuned_endpoint", "sft_usd_per_1k_tokens": None, "tier": "tuned"})
    return {
        "model_label": model_label,
        "model_id": model_id,
        **meta,
        "overall_pass": overall_pass,
        "total_cases": len(results),
        "overall_pct": round(100.0 * overall_pass / max(1, len(results)), 1),
        "culprits_pass": culprit_pass,
        "culprits_total": len(culprits),
        "lookalikes_cleared": lookalike_pass,
        "lookalikes_total": len(lookalikes),
        "abstains_pass": abstain_pass,
        "abstains_total": len(abstains),
        "wrong_accusations": wrong_acc,
        "collusion_both_caught": sum(1 for r in collusions if r.get("collusion_both_caught")),
        "collusion_total": len(collusions),
        "png_scans_pass": sum(1 for r in png_cases if r["passed"]),
        "png_scans_total": len(png_cases),
        "pdfs_pass": sum(1 for r in pdf_cases if r["passed"]),
        "pdfs_total": len(pdf_cases),
        "quote_verified": ver_q,
        "quote_total": tot_q,
        "quote_pct": round(100.0 * ver_q / max(1, tot_q), 1),
        "latency_p50_s": round(statistics.median(latencies), 2) if latencies else 0.0,
        "latency_mean_s": round(statistics.mean(latencies), 2) if latencies else 0.0,
        "latency_max_s": round(max(latencies), 2) if latencies else 0.0,
        "failures": [
            {
                "dataset": r.get("dataset"),
                "case_id": r["case_id"],
                "kind": r["kind"],
                "failure_mode": r["failure_mode"],
                "model_named_actor": r.get("model_named_actor"),
                "model_is_innocent": r.get("model_is_innocent"),
                "failed_checks": r.get("failed_checks"),
            }
            for r in results
            if not r["passed"] or r.get("failure_mode")
        ],
        "cases": results,
    }


def benchmark_model_on_suite(
    *,
    model: str,
    model_label: str | None = None,
    suite: list[tuple[str, dict[str, Any], RecordsIndex, str, str | None, Path]],
    genai_client: Any,
    out_dir: Path = DEFAULT_OUT_DIR,
    throttle_s: float = 0.25,
    resume: bool = True,
) -> dict[str, Any]:
    """Run one model across all 24 held-out blind cases with resumable per-case checkpoints."""
    out_dir.mkdir(parents=True, exist_ok=True)
    label = model_label or model.split("/")[-1]
    safe_slug = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in label)
    ckpt_path = out_dir / f"bench_{safe_slug}.json"
    is_endpoint = "/endpoints/" in model

    prior: dict[str, dict[str, Any]] = {}
    if resume and ckpt_path.is_file():
        try:
            data = json.loads(ckpt_path.read_text(encoding="utf-8"))
            for row in data.get("cases") or []:
                key = f"{row.get('dataset')}|{row.get('case_id')}"
                prior[key] = row
        except (OSError, json.JSONDecodeError):
            prior = {}

    results: list[dict[str, Any]] = []
    print(f"\n=== BENCHMARKING {label} ({len(suite)} held-out blind cases) ===", flush=True)
    for idx, (ds, case, records, records_ctx, date_fmt, cache_dir) in enumerate(suite, start=1):
        key = f"{ds}|{case['case_id']}"
        if key in prior:
            results.append(prior[key])
            continue

        bundled = list(case.get("bundled_entries") or [])[:MAX_BUNDLE_ENTRIES_PER_CASE]
        docs = load_cached_entry_docs(cache_dir, bundled)
        lead_payload = {
            "lead_id": f"L-{ds}-{case['case_id']}",
            "typologies": [blind_typology_for_case(case)],
            "entity": {"id": None, "name": None, "kind": "none"},
            "ledger_actors": case.get("ledger_actors") or [],
            "ledger_rows": case.get("ledger_rows") or [],
        }
        try:
            payload, used, lat_s = _run_model_call(
                model=model,
                lead=lead_payload,
                docs=docs,
                records_ctx=records_ctx,
                genai_client=genai_client,
                is_tuned_endpoint=is_endpoint,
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
                preferred_date_fmt=date_fmt,
            )
            sec_actor: dict[str, Any] | None = None
            if payload.secondary_actor_name or payload.secondary_actor_employee_id or payload.secondary_actor_person_id:
                sec_matches = records.resolve_staff(
                    name=payload.secondary_actor_name,
                    employee_id=payload.secondary_actor_employee_id,
                    person_id=payload.secondary_actor_person_id,
                )
                if len(sec_matches) == 1:
                    r = sec_matches[0]
                    sec_actor = {
                        "person_id": r.get("Person ID") or None,
                        "employee_id": r.get("Employee no") or "",
                        "name": r.get("Name") or "",
                    }
            graded = grade_neon_case(
                case=case,
                payload=payload,
                named_actor=named_actor,
                secondary_actor=sec_actor,
                checks=checks,
                docs=docs,
                used_model=used,
                latency_s=lat_s,
            )
        except ExactModelReadingError as exc:
            graded = {
                "case_id": case["case_id"],
                "kind": case["kind"],
                "family": case["family"],
                "primary_entry": case["primary_entry"],
                "has_image_scan": bool(case.get("has_image_scan")),
                "has_pdf": bool(case.get("has_pdf")),
                "is_collusion": bool(case.get("is_collusion")),
                "doc_count": len(docs),
                "used_model": model,
                "latency_s": 0.0,
                "expected_allow": bool(case["expected_allow"]),
                "decision_allow": False,
                "passed": False,
                "failure_mode": f"model_error:{exc}",
                "expected_employee_ids": sorted(case.get("expected_employee_ids") or []),
                "predicted_employee_ids": [],
                "model_named_actor": None,
                "model_secondary_actor": None,
                "model_is_innocent": False,
                "failed_checks": [],
                "verified_quotes": 0,
                "total_quotes": 0,
                "collusion_both_caught": False if case.get("is_collusion") else None,
                "summary": str(exc),
            }
        graded["dataset"] = ds
        results.append(graded)
        st = "PASS" if graded["passed"] else f"FAIL ({graded['failure_mode']})"
        print(f"  [{idx:02d}/{len(suite):02d}] {st:<46s} {ds}:{case['case_id']} ({graded['latency_s']:.2f}s)", flush=True)

        summary = summarize_model_run(model_label=label, model_id=model, results=results)
        ckpt_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        if throttle_s > 0 and idx < len(suite):
            time.sleep(throttle_s)

    final = summarize_model_run(model_label=label, model_id=model, results=results)
    ckpt_path.write_text(json.dumps(final, indent=2) + "\n", encoding="utf-8")
    return final


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark candidate smaller Gemini models vs Neon on 24 held-out blind cases.")
    parser.add_argument("--models", nargs="*", default=list(CANDIDATE_SMALL_MODELS))
    parser.add_argument("--label", default=None, help="Optional display label when benchmarking a single tuned endpoint")
    parser.add_argument("--repo-project-root", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--throttle-s", type=float, default=0.25)
    parser.add_argument("--full-39", action="store_true", help="Evaluate all 39 held-out cases (12 Nightmare + all 27 UK IFRS)")
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args()

    suite = load_held_out_suite(full_uk=args.full_39)
    client = create_repo_vertex_client(_find_repo_root(args.repo_project_root))

    summaries = []
    for m in args.models:
        lbl = args.label if (args.label and len(args.models) == 1) else None
        s = benchmark_model_on_suite(
            model=m,
            model_label=lbl,
            suite=suite,
            genai_client=client,
            out_dir=args.out_dir,
            throttle_s=args.throttle_s,
            resume=not args.no_resume,
        )
        summaries.append({k: v for k, v in s.items() if k != "cases"})

    n_total = len(suite)
    print(f"\n=== SMALL-MODEL HEAD-TO-HEAD SUMMARY ({n_total} HELD-OUT BLIND CASES) ===")
    for s in summaries:
        print(
            f"  {s['model_label']:<28s} | pass={s['overall_pass']:2d}/{s['total_cases']} ({s['overall_pct']:5.1f}%) | "
            f"culp={s['culprits_pass']:2d}/{s['culprits_total']} | LA={s['lookalikes_cleared']}/{s['lookalikes_total']} | "
            f"wrong={s['wrong_accusations']} | PNG={s['png_scans_pass']}/{s['png_scans_total']} | "
            f"quotes={s['quote_pct']:5.1f}% | p50={s['latency_p50_s']:5.2f}s | SFT={s['eu_sft_tunable']}"
        )
    (args.out_dir / "summary_comparison.json").write_text(json.dumps(summaries, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
