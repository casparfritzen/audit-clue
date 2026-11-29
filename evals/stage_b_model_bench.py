#!/usr/bin/env python3
"""Stage B Head-to-Head Model & Cascade Benchmark on Real Gym PBC Document Bundles.

Overview:
    Benchmarks candidate Gemini models and our two-tier multimodal cascade
    (`gemini-3.8-flash`, `gemini-4-neon`, `gemini-4-carbon`, and `neon->carbon`
    cascade) paired with the 9 deterministic `CONTRACT.md` §4.8 checks loaded
    directly from ClickHouse Cloud (`audit_clue.*`).

    Evaluates against REAL generated PBC document bundles (HTML/CSV/PDF files in
    `raw_data/gym/<case>/documents/`), scoring every culprit and look-alike
    against `truth.json` without ever leaking truth to the reader. Optionally
    logs every benchmark run directly into ClickHouse Cloud `audit_clue.pipeline_runs`.

Use Cases:
    - Empirically choosing the best production model & prompt architecture for
      `pbc_ai/config.py` across:
        1. `wrong_accusations` (hard gate: 0)
        2. `culprits_found / planted` (recall)
        3. `exact text_match quote%` (separate from image reads)
        4. `avg_latency_s` & total Gemini calls
    - Recording reproducible experiment runs in ClickHouse Cloud `audit_clue.pipeline_runs`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.clickhouse_ingest import DEFAULT_DATABASE, get_clickhouse_client, validate_sql_identifier  # noqa: E402
from evals.reading_eval import (  # noqa: E402
    EVAL_CACHE_DIR,
    FALLBACK_MODEL,
    GEMINI_BACKOFF_BASE_SECONDS,
    GEMINI_MAX_RETRIES,
    GEMINI_TEMPERATURE,
    ModelReadingPayload,
    RecordsIndex,
    _load_dotenv_if_needed,
    _prepare_documents,
    evaluate_nine_checks,
    run_gemini_reading,
    verify_quote_against_doc,
)

DEFENSE_PROMPT_VERSION = "s3-defense-v1"


class DefenseAdjudication(BaseModel):
    """Tier-2 Devil's Advocate adjudication deciding whether an innocent explanation clears the suspect."""

    uphold_accusation: bool
    benign_explanation_found: bool
    confirmed_employee_id: str | None = None
    confirmed_actor_name: str | None = None
    rationale: str = Field(min_length=10)


def _run_carbon_devils_advocate(
    *,
    tier1: ModelReadingPayload,
    lead: dict[str, Any],
    docs: list[dict[str, Any]],
    defense_model: str = "gemini-4-carbon",
    no_cache: bool = False,
) -> tuple[DefenseAdjudication, float, bool]:
    """Run Tier-2 Devil's Advocate cross-examination ONLY on suspects flagged by Tier-1."""
    cache_src = json.dumps(
        {
            "doc_hashes": sorted(str(d.get("sha256") or "") for d in docs),
            "tier1_actor": tier1.named_actor_name,
            "tier1_emp": tier1.named_actor_employee_id,
            "prompt_version": DEFENSE_PROMPT_VERSION,
            "model": defense_model,
        },
        sort_keys=True,
    )
    chash = hashlib.sha256(cache_src.encode("utf-8")).hexdigest()[:24]
    cpath = EVAL_CACHE_DIR / f"defense_{defense_model.replace('/', '_')}_{chash}.json"
    if not no_cache and cpath.is_file():
        cached = json.loads(cpath.read_text(encoding="utf-8"))
        return DefenseAdjudication.model_validate(cached["payload"]), float(cached.get("latency_s") or 0.0), True

    _load_dotenv_if_needed()
    from google import genai
    from google.genai import types

    client = genai.Client()
    doc_blocks = []
    for d in docs:
        doc_blocks.append(f"\n[DOC: {d['document_id']} | {d.get('filename')} | {d.get('mime_type')}]\n{d.get('extracted_text') or '(binary)'}")

    prompt = (
        "You are a senior Forensic Defense Auditor (Devil's Advocate).\n"
        "A Tier-1 extractor accused the following employee based on held PBC documents:\n"
        f"  Accused Name: {tier1.named_actor_name}\n"
        f"  Employee ID: {tier1.named_actor_employee_id}\n"
        f"  Active Role Claimed: {tier1.actor_active_role}\n"
        f"  Tier-1 Summary: {tier1.summary}\n\n"
        "YOUR JOB IS TO TRY HARD TO EXONERATE THEM. Reject the accusation (uphold_accusation=false, benign_explanation_found=true) if ANY of the following hold:\n"
        "1. PASSIVE OWNER / BYSTANDER: The person only owns shares/directorship in a registry extract, while a different employee onboarded, ordered, approved, and accepted the goods.\n"
        "2. POLICY / ALLOWANCE EXEMPTION: The expense claim is a manager-approved daily travel allowance under POL-EXP (no receipt required, paid to registered payroll account), or contractual advance/staged billing, or legal severance.\n"
        "3. ROUTINE AP/GL/AR CLERK: The person only keyed/posted an invoice or payment run per instruction from someone else, with no personal diversion or self-enrichment.\n"
        "4. STANDING DELEGATION / PRIOR DISCLOSURE / REVERSAL: The act was authorized by a valid delegation, disclosed prior to the transaction, or honestly reversed/refunded.\n"
        "5. WEAK / SPECULATIVE EVIDENCE: Documents show normal commercial delivery/services with no falsification, diversion, kickback, override, or sham.\n\n"
        "Set uphold_accusation=true ONLY if held documents prove an unmistakable, active wrongful act by this specific person.\n"
        "--- HELD PBC DOCUMENTS ---" + "".join(doc_blocks)
    )
    contents: list[Any] = [prompt]
    for d in docs:
        mime = str(d.get("mime_type") or "")
        raw_bytes = d.get("_raw_bytes")
        if isinstance(raw_bytes, (bytes, bytearray)) and (mime.startswith("image/") or mime == "application/pdf"):
            contents.append(types.Part.from_bytes(data=bytes(raw_bytes), mime_type=mime))

    t0 = time.perf_counter()
    last_exc: Exception | None = None
    for cand_model in (defense_model, FALLBACK_MODEL):
        for attempt in range(GEMINI_MAX_RETRIES):
            try:
                resp = client.models.generate_content(
                    model=cand_model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        temperature=GEMINI_TEMPERATURE,
                        response_mime_type="application/json",
                        response_schema=DefenseAdjudication,
                    ),
                )
                lat = round(time.perf_counter() - t0, 3)
                parsed = DefenseAdjudication.model_validate_json(resp.text)
                EVAL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                cpath.write_text(json.dumps({"latency_s": lat, "payload": parsed.model_dump()}, indent=2), encoding="utf-8")
                return parsed, lat, False
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                msg = str(exc).lower()
                if any(tok in msg for tok in ("429", "503", "overwhelmed", "unavailable", "resource_exhausted")):
                    time.sleep(GEMINI_BACKOFF_BASE_SECONDS * (2**attempt))
                    continue
                break
    raise RuntimeError(f"Defense adjudication failed: {last_exc}")


def load_gym_pbc_eval_cases(case_dir: Path, dataset_id: str) -> list[dict[str, Any]]:
    """Load every culprit and look-alike from a `GYM_CONTRACT.md` case dir with its real PBC bundle."""
    truth = json.loads((case_dir / "truth.json").read_text(encoding="utf-8"))
    docs_root = case_dir / "documents"
    manifest = json.loads((docs_root / "manifest.json").read_text(encoding="utf-8"))

    # Fetch ledger metadata for each entry from ClickHouse Cloud so the reader gets realistic lead context
    client = get_clickhouse_client()
    db = validate_sql_identifier((os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database")

    raw_items: list[tuple[bool, dict[str, Any]]] = []
    for c in truth.get("culprits") or []:
        raw_items.append((False, c))
    for la in truth.get("lookalikes") or []:
        raw_items.append((True, la))

    all_entries = sorted({str(e) for _, item in raw_items for e in (item.get("entry_numbers") or [])})
    ledger_by_entry: dict[str, list[dict[str, Any]]] = {}
    if all_entries:
        rows = client.query(
            f"""
            SELECT entry_number, posting_date, source, document_number, account,
                   round(debit, 2), round(credit, 2), preparer, approver, preparer_id, approver_id, memo
            FROM {db}.ledger
            WHERE dataset = {{ds:String}} AND entry_number IN {{ents:Array(String)}}
            ORDER BY entry_number, line
            """,
            parameters={"ds": dataset_id, "ents": all_entries},
        ).result_rows
        for r in rows:
            ledger_by_entry.setdefault(str(r[0]), []).append(
                {
                    "entry_number": str(r[0]),
                    "posting_date": str(r[1]),
                    "source": str(r[2]),
                    "document_number": str(r[3]),
                    "account": str(r[4]),
                    "debit": float(r[5]),
                    "credit": float(r[6]),
                    "preparer": str(r[7]),
                    "approver": str(r[8]),
                    "preparer_id": str(r[9]),
                    "approver_id": str(r[10]),
                    "memo": str(r[11]),
                }
            )

    eval_cases: list[dict[str, Any]] = []
    for idx, (is_trap, item) in enumerate(raw_items, 1):
        entries = [str(e) for e in (item.get("entry_numbers") or []) if str(e) in manifest]
        if not entries:
            continue
        # Pick 1 diagnostic entry (realistic 1-unit PBC budget!) — choose the last/largest entry in the bundle
        diag_entry = entries[-1]
        entry_dir = docs_root / diag_entry
        docs: list[dict[str, Any]] = []
        for meta in manifest.get(diag_entry) or []:
            fname = str(meta.get("filename") or "")
            fpath = entry_dir / fname
            if not fpath.is_file():
                continue
            doc_id = f"{diag_entry}__{fname}"
            docs.append(
                {
                    "document_id": doc_id,
                    "filename": fname,
                    "mime_type": str(meta.get("mime_type") or ""),
                    "local_path": str(fpath),
                    "transaction_id": diag_entry,
                }
            )
        if not docs:
            continue

        lrows = ledger_by_entry.get(diag_entry) or []
        ledger_actors = []
        if lrows:
            if lrows[0]["preparer"] and lrows[0]["preparer"] != "SYSTEM":
                ledger_actors.append({"name": lrows[0]["preparer"], "person_id": lrows[0]["preparer_id"], "ledger_role": "preparer"})
            if lrows[0]["approver"]:
                ledger_actors.append({"name": lrows[0]["approver"], "person_id": lrows[0]["approver_id"], "ledger_role": "approver"})

        fam = str(item.get("lookalike_family" if is_trap else "scheme_family") or "unknown")
        eval_cases.append(
            {
                "case_id": f"{'TRAP' if is_trap else 'CULP'}_{idx:02d}_{fam}",
                "family": fam,
                "is_trap": is_trap,
                "expected_employee_id": None if is_trap else str(item.get("employee_id") or ""),
                "expected_person": str(item.get("person") or ""),
                "diagnostic_entry": diag_entry,
                "lead": {
                    "lead_id": f"L-{hashlib.sha256(f'{dataset_id}|{diag_entry}'.encode()).hexdigest()[:8]}",
                    "typologies": [fam],
                    "entity": {"id": None, "name": lrows[0]["memo"][:40] if lrows else diag_entry, "kind": "none"},
                    "ledger_actors": ledger_actors,
                    "ledger_rows": lrows,
                },
                "documents": docs,
            }
        )
    return eval_cases


def _eval_one_case(
    *,
    mode_name: str,
    case: dict[str, Any],
    records: RecordsIndex,
    no_cache: bool,
) -> dict[str, Any]:
    docs = _prepare_documents(case["documents"])
    docs_by_id = {d["document_id"]: d for d in docs}

    primary_model = "gemini-4-neon" if mode_name == "neon->carbon" else mode_name
    t0 = time.perf_counter()
    reading, used_model, lat1, cached1 = run_gemini_reading(
        model=primary_model,
        lead=case["lead"],
        docs=docs,
        no_cache=no_cache,
    )
    calls = 1
    defense_note = ""
    lat2 = 0.0

    # Quote verification (strictly separate text_match from model_read_image!)
    q_total = 0
    q_text = 0
    q_img = 0
    for q in reading.quotes:
        doc = docs_by_id.get(q.document_id)
        st = verify_quote_against_doc(q.text, doc) if doc else "not_found"
        q_total += 1
        if st == "text_match":
            q_text += 1
        elif st == "model_read_image":
            q_img += 1

    candidate_name = None if reading.is_innocent_or_policy_permitted else reading.named_actor_name
    candidate_emp = None if reading.is_innocent_or_policy_permitted else reading.named_actor_employee_id
    candidate_pid = None if reading.is_innocent_or_policy_permitted else reading.named_actor_person_id

    # Tier-2 Carbon Devil's Advocate cascade (ONLY when Tier-1 accuses!)
    if mode_name == "neon->carbon" and candidate_name:
        adj, lat2, _ = _run_carbon_devils_advocate(
            tier1=reading,
            lead=case["lead"],
            docs=docs,
            defense_model="gemini-4-carbon",
            no_cache=no_cache,
        )
        calls += 1
        if not adj.uphold_accusation or adj.benign_explanation_found:
            candidate_name = None
            candidate_emp = None
            candidate_pid = None
            defense_note = f"defense_cleared: {adj.rationale[:80]}"

    named_actor, checks = evaluate_nine_checks(
        lead=case["lead"],
        candidate_name=candidate_name,
        candidate_employee_id=candidate_emp,
        candidate_person_id=candidate_pid,
        documents=docs,
        records=records,
    )
    failed_checks = [c["code"] for c in checks if c["status"] == "fail"]
    accused_emps: list[str] = []
    if (named_actor is not None) and (not failed_checks):
        accused_emps.append(named_actor["employee_id"])

    # Also check optional collusive secondary_actor when Tier-1 explicitly identified a co-conspirator
    sec_name = None if reading.is_innocent_or_policy_permitted else reading.secondary_actor_name
    sec_emp = None if reading.is_innocent_or_policy_permitted else reading.secondary_actor_employee_id
    sec_pid = None if reading.is_innocent_or_policy_permitted else reading.secondary_actor_person_id
    if sec_name and not defense_note:
        sec_actor, sec_checks = evaluate_nine_checks(
            lead=case["lead"],
            candidate_name=sec_name,
            candidate_employee_id=sec_emp,
            candidate_person_id=sec_pid,
            documents=docs,
            records=records,
        )
        if sec_actor and not [c["code"] for c in sec_checks if c["status"] == "fail"]:
            if sec_actor["employee_id"] not in accused_emps:
                accused_emps.append(sec_actor["employee_id"])

    accused = bool(accused_emps)
    accused_emp = accused_emps[0] if accused_emps else None

    total_lat = round(lat1 + lat2, 2)
    extra_wrong_emps = [e for e in accused_emps if case["is_trap"] or e != case["expected_employee_id"]]
    is_wrong = bool(extra_wrong_emps)
    is_tp = (not case["is_trap"]) and (case["expected_employee_id"] in accused_emps) and (not is_wrong)

    return {
        "case_id": case["case_id"],
        "family": case["family"],
        "is_trap": case["is_trap"],
        "accused": accused,
        "accused_emp": accused_emp,
        "accused_emps": accused_emps,
        "extra_wrong_emps": extra_wrong_emps,
        "expected_emp": case["expected_employee_id"],
        "is_tp": is_tp,
        "is_wrong": is_wrong,
        "failed_checks": failed_checks,
        "defense_note": defense_note,
        "calls": calls,
        "latency_s": total_lat,
        "q_text": q_text,
        "q_img": q_img,
        "q_total": q_total,
    }


def log_run_to_clickhouse(
    *,
    dataset_id: str,
    mode_name: str,
    summary: dict[str, Any],
) -> None:
    """Insert benchmark result row into ClickHouse Cloud `audit_clue.pipeline_runs`."""
    client = get_clickhouse_client()
    db = validate_sql_identifier((os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database")
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=APP_ROOT, text=True).strip()
        branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=APP_ROOT, text=True).strip()
    except Exception:
        commit, branch = "unknown", "unknown"

    run_id = f"stageb-{dataset_id}-{mode_name.replace('->', '_')}-{int(time.time())}"
    client.insert(
        f"{db}.pipeline_runs",
        [
            [
                run_id,
                datetime.now(timezone.utc),
                commit,
                branch,
                f"stage-b model bench: {mode_name}",
                dataset_id,
                dataset_id.split("-")[1] if "-" in dataset_id else "gym",
                101,
                int(summary["tp"]),
                int(summary["culprits_total"]),
                int(summary["wrong"]),
                int(summary["cases_total"]),
                float(summary["precision"]),
                float(summary["recall"]),
                round(summary["cases_total"] / summary["tp"], 2) if summary["tp"] > 0 else None,
                float(summary["wall_seconds"]),
                "bench",
            ]
        ],
        column_names=[
            "run_id",
            "started_at",
            "git_commit",
            "branch",
            "label",
            "dataset_id",
            "generator",
            "seed",
            "culprits_found",
            "planted",
            "wrong_accusations",
            "document_units",
            "precision",
            "recall",
            "units_per_culprit",
            "runtime_seconds",
            "kept",
        ],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage B Head-to-Head Model Benchmark on Real Gym PBC Docs")
    parser.add_argument("--case-dir", type=Path, default=APP_ROOT / "raw_data" / "gym" / "patterns_101")
    parser.add_argument("--dataset", default="gym-patterns-101")
    parser.add_argument(
        "--modes",
        nargs="+",
        default=["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"],
        help="Model configs to benchmark head-to-head",
    )
    parser.add_argument("--workers", type=int, default=4, help="Parallel API workers (respects rate limits)")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--log-clickhouse", action="store_true", help="Write runs to audit_clue.pipeline_runs")
    args = parser.parse_args()

    records = RecordsIndex.load(dataset=args.dataset, prefer_clickhouse=True)
    cases = load_gym_pbc_eval_cases(args.case_dir, args.dataset)
    culp_cnt = sum(1 for c in cases if not c["is_trap"])
    trap_cnt = sum(1 for c in cases if c["is_trap"])
    print(f"Loaded {len(cases)} real PBC bundles from {args.case_dir} ({culp_cnt} culprits, {trap_cnt} look-alikes) | records from ClickHouse Cloud ({len(records.staff_rows)} staff)\n")

    summaries: list[dict[str, Any]] = []
    for mode_name in args.modes:
        t0 = time.perf_counter()
        rows: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(_eval_one_case, mode_name=mode_name, case=c, records=records, no_cache=args.no_cache): c for c in cases}
            for fut in as_completed(futs):
                rows.append(fut.result())
        rows.sort(key=lambda r: r["case_id"])
        wall_s = round(time.perf_counter() - t0, 2)

        tp = sum(1 for r in rows if r["is_tp"])
        wrong = sum(1 for r in rows if r["is_wrong"])
        total_accused = sum(1 for r in rows if r["accused"])
        q_text = sum(r["q_text"] for r in rows)
        q_img = sum(r["q_img"] for r in rows)
        q_tot = sum(r["q_total"] for r in rows)
        calls = sum(r["calls"] for r in rows)
        avg_lat = round(sum(r["latency_s"] for r in rows) / max(1, len(rows)), 2)
        prec = round(tp / total_accused, 4) if total_accused else 1.0
        rec = round(tp / culp_cnt, 4) if culp_cnt else 0.0
        q_pct = round(100.0 * q_text / q_tot, 1) if q_tot else 0.0

        summary = {
            "mode": mode_name,
            "tp": tp,
            "culprits_total": culp_cnt,
            "wrong": wrong,
            "traps_total": trap_cnt,
            "cases_total": len(cases),
            "precision": prec,
            "recall": rec,
            "text_quote_match_pct": q_pct,
            "q_text": q_text,
            "q_img": q_img,
            "q_tot": q_tot,
            "calls": calls,
            "avg_latency_s": avg_lat,
            "wall_seconds": wall_s,
            "details": rows,
        }
        summaries.append(summary)
        if args.log_clickhouse:
            log_run_to_clickhouse(dataset_id=args.dataset, mode_name=mode_name, summary=summary)

    print(f"{'Architecture':<18} {'Recall':<9} {'Wrong':<7} {'Prec':<8} {'TextQuote%':<14} {'Calls':<6} {'AvgLat':<8} {'Wall'}")
    print("-" * 82)
    for s in summaries:
        print(
            f"{s['mode']:<18} "
            f"{s['tp']}/{s['culprits_total']:<7} "
            f"{s['wrong']:<7} "
            f"{s['precision']*100:>5.1f}%  "
            f"{s['text_quote_match_pct']:>5.1f}% ({s['q_text']}/{s['q_tot']}) "
            f"{s['calls']:<6} "
            f"{s['avg_latency_s']:>5.2f}s  "
            f"{s['wall_seconds']:>5.1f}s"
        )

    for s in summaries:
        misses = [r for r in s["details"] if (not r["is_trap"] and not r["is_tp"]) or r["is_wrong"]]
        if misses:
            print(f"\n[{s['mode']}] errors ({len(misses)}):")
            for m in misses:
                kind = "WRONG_ACCUSATION" if m["is_wrong"] else "MISSED_CULPRIT"
                print(
                    f"  - {kind:<16} {m['case_id']:<42} accused={m['accused_emp'] or 'none':<7} "
                    f"expected={m['expected_emp'] or 'none':<7} failed={m['failed_checks']} {m['defense_note']}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
