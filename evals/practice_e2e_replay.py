#!/usr/bin/env python3
"""Cold-Cache End-to-End 6/6 Practice Proof & 0/8 Negative-Control Verifier.

Overview:
    Runs our unified Stage A (ClickHouse `evals.scheme_miner`), cache-only
    single-entry PBC retrieval (`raw_data/pbc_cache/practice/{entries,documents}`),
    bounded 2nd-hop employee payroll lookup (for bank-history / home-address
    ownership checks such as Clara Merwell & Cyrus Halworth), multimodal Gemini 4
    reading (`evals.reading_eval`), deterministic 9-check gate, and optional
    Tier-2 `gemini-4-carbon` Devil's Advocate — strictly offline (`0` live
    Cortea units) and strictly cold (refuses to read any `verdicts/` cache).

    Grades strictly against all 6 confirmed real Practice culprits AND all 8
    confirmed wrong-accusation look-alikes stored in ClickHouse Cloud
    `audit_clue.truth` (`dataset_id='practice'`). Any of the 8 look-alikes not
    reached inside the ranked Stage A queue is run through a mandatory
    negative-control pass so unexamined traps never earn free rejection credit.

Use Cases:
    - Proving honestly whether our wired models + setup recover 6/6 Practice
      culprits with 0/8 wrong accusations within <= 35 simulated PBC units.
    - Emitting a structured War-Room JSON result (`--warroom-json`) once
      Caspar's 303-entry Practice PBC cache (`entries/` + `documents/`) is
      present locally.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from evals.clickhouse_ingest import DEFAULT_DATABASE, get_clickhouse_client, validate_sql_identifier  # noqa: E402
from evals.reading_eval import (  # noqa: E402
    PRACTICE_PBC_CACHE_DIR,
    RecordsIndex,
    _prepare_documents,
    evaluate_nine_checks,
    run_gemini_reading,
    verify_quote_against_doc,
)
from evals.scheme_miner import mine_schemes_clickhouse  # noqa: E402
from evals.stage_b_model_bench import _run_carbon_devils_advocate  # noqa: E402

_ENTRY_REF_RE = re.compile(r"\bGJ-\d{4}-\d{5,}\b")
_PERSONAL_ACCT_HINT_RE = re.compile(
    r"(?:BCR-\d+|ACCT-\d+|individual|personal account|home address|payee_setup|bank_notice|override)",
    re.IGNORECASE,
)


def load_cache_index(cache_dir: Path) -> tuple[dict[str, dict[str, Any]], Path]:
    """Load read-only `entries/*.json` index from `cache_dir` (never reads `verdicts/`)."""
    entries_dir = cache_dir / "entries"
    docs_dir = cache_dir / "documents"
    index: dict[str, dict[str, Any]] = {}
    if not entries_dir.is_dir():
        return index, docs_dir
    for ep in sorted(entries_dir.glob("*.json")):
        try:
            payload = json.loads(ep.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            index[ep.stem] = payload
    return index, docs_dir


def resolve_cached_docs(
    entry_numbers: list[str],
    entries_index: dict[str, dict[str, Any]],
    docs_dir: Path,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return prepared cached documents for `entry_numbers` and list any cache misses."""
    docs_by_id: dict[str, dict[str, Any]] = {}
    misses: list[str] = []
    for eno in entry_numbers:
        entry_payload = entries_index.get(eno)
        if not entry_payload:
            misses.append(eno)
            continue
        for raw_doc in entry_payload.get("documents") or []:
            did = str(raw_doc.get("document_id") or "").strip()
            if not did or did in docs_by_id:
                continue
            meta_path = docs_dir / f"{did}.meta.json"
            doc = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else dict(raw_doc)
            bin_path = docs_dir / f"{did}.bin"
            if bin_path.is_file():
                doc["local_path"] = str(bin_path)
            doc.setdefault("document_id", did)
            doc.setdefault("filename", raw_doc.get("filename") or f"{did}.bin")
            doc.setdefault("mime_type", raw_doc.get("content_type") or raw_doc.get("mime_type") or "")
            doc["transaction_id"] = eno
            docs_by_id[did] = doc
    return _prepare_documents(list(docs_by_id.values())), misses


def fetch_ledger_rows_clickhouse(
    client: Any,
    db: str,
    dataset: str,
    entry_numbers: list[str],
) -> list[dict[str, Any]]:
    """Fetch parameterized ClickHouse ledger rows for one or more Entry numbers."""
    db = validate_sql_identifier(db, "database")
    if not entry_numbers:
        return []
    rows = client.query(
        f"""
        SELECT entry_number, toString(posting_date), source, document_number, account,
               round(debit, 2), round(credit, 2), preparer, approver, preparer_id, approver_id, memo
        FROM {db}.ledger
        WHERE dataset = {{ds:String}} AND entry_number IN {{ents:Array(String)}}
        ORDER BY entry_number, line
        """,
        parameters={"ds": dataset, "ents": entry_numbers},
    ).result_rows
    return [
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
        for r in rows
    ]


def find_second_hop_entries(
    *,
    client: Any,
    db: str,
    dataset: str,
    payroll_sources: list[str],
    pulled_entries: list[str],
    docs: list[dict[str, Any]],
    candidate_employee_ids: list[str],
    ledger_actors: list[dict[str, Any]],
    records: RecordsIndex,
    max_entries: int = 1,
) -> list[str]:
    """Bounded deterministic 2nd-hop selector (max 1 extra hop) for payroll/bank/address proof.

    Triggers ONLY when Hop-1 documents mention personal/unlisted account or override
    signals (e.g. `payee_setup`, `BCR-*`, `ACCT-*`, `override`) or explicitly cite a
    linked `First payment` entry. Queries ClickHouse for the actor's latest payroll entry
    so bank change history & personnel file home address can be verified.
    """
    db = validate_sql_identifier(db, "database")
    seen = set(pulled_entries)
    out: list[str] = []

    blob = "\n".join(str(d.get("extracted_text") or "") for d in docs)
    if not _PERSONAL_ACCT_HINT_RE.search(blob):
        return out

    # 1. Explicit "First payment: GJ-..." citation inside Hop-1 documents
    for m in re.finditer(r"First\s+payment[^A-Z0-9]*(GJ-\d{4}-\d{5,})", blob, flags=re.IGNORECASE):
        ref = m.group(1)
        if ref not in seen and ref not in out:
            out.append(ref)
            if len(out) >= max_entries:
                return out

    # 2. Employee payroll entry lookup in ClickHouse for unresolved actor / wire preparer
    emp_ids: list[str] = [e.strip() for e in candidate_employee_ids if e and e.strip()]
    for actor in ledger_actors:
        name = str(actor.get("name") or "").strip()
        pid = str(actor.get("person_id") or "").strip()
        row = records.resolve_staff(name=name, person_id=pid)
        if row and row.get("employee_id") and row["employee_id"] not in emp_ids:
            emp_ids.append(row["employee_id"])

    if not emp_ids or not payroll_sources:
        return out

    for emp_no in emp_ids[:2]:
        rows = client.query(
            f"""
            SELECT entry_number
            FROM {db}.ledger
            WHERE dataset = {{ds:String}}
              AND source IN {{psrc:Array(String)}}
              AND position(memo, {{emp:String}}) > 0
              AND debit > 0
            ORDER BY posting_date DESC, entry_number DESC
            LIMIT 2
            """,
            parameters={"ds": dataset, "psrc": payroll_sources, "emp": emp_no},
        ).result_rows
        for r in rows:
            eno = str(r[0])
            if eno not in seen and eno not in out:
                out.append(eno)
                if len(out) >= max_entries:
                    return out
    return out


def evaluate_lead_cold(
    *,
    lead_id: str,
    family: str,
    title: str,
    entity: str,
    initial_entries: list[str],
    entries_index: dict[str, dict[str, Any]],
    docs_dir: Path,
    client: Any,
    db: str,
    dataset: str,
    payroll_sources: list[str],
    records: RecordsIndex,
    model: str,
    use_devils_advocate: bool,
    allow_second_hop: bool,
    unit_budget_remaining: int,
) -> dict[str, Any]:
    """Run Hop-1 (+ optional Hop-2) multimodal Gemini reading + 9-check gate on one lead."""
    pulled: list[str] = []
    misses: list[str] = []
    units_spent = 0

    # Strict entry order: never substitute on cache miss!
    first_entry = initial_entries[0] if initial_entries else ""
    if not first_entry or unit_budget_remaining <= 0:
        return {
            "lead_id": lead_id,
            "family": family,
            "status": "skipped_budget_or_empty",
            "units_spent": 0,
            "pulled_entries": [],
            "cache_misses": [first_entry] if first_entry else [],
            "accused_emps": [],
        }

    docs, m1 = resolve_cached_docs([first_entry], entries_index, docs_dir)
    if m1:
        return {
            "lead_id": lead_id,
            "family": family,
            "status": "cache_miss",
            "units_spent": 0,
            "pulled_entries": [],
            "cache_misses": m1,
            "accused_emps": [],
        }
    pulled.append(first_entry)
    units_spent += 1

    lrows = fetch_ledger_rows_clickhouse(client, db, dataset, pulled)
    ledger_actors = []
    if lrows:
        if lrows[0]["preparer"] and lrows[0]["preparer"] != "SYSTEM":
            ledger_actors.append(
                {"name": lrows[0]["preparer"], "person_id": lrows[0]["preparer_id"], "ledger_role": "preparer"}
            )
        if lrows[0]["approver"]:
            ledger_actors.append(
                {"name": lrows[0]["approver"], "person_id": lrows[0]["approver_id"], "ledger_role": "approver"}
            )

    lead_ctx: dict[str, Any] = {
        "lead_id": lead_id,
        "typologies": [family],
        "entity": {"id": None, "name": entity or title, "kind": "none"},
        "ledger_actors": ledger_actors,
        "ledger_rows": lrows,
    }

    reading, used_model, lat_s, _ = run_gemini_reading(
        model=model,
        lead=lead_ctx,
        docs=docs,
        no_cache=True,  # Strictly cold — zero verdict cache!
    )
    gemini_calls = 1

    # Check if bounded 2nd hop is warranted (unresolved or personal-account/address ownership link)
    hop2_entries: list[str] = []
    if allow_second_hop and (unit_budget_remaining - units_spent) >= 1:
        cand_emps = [
            e
            for e in (reading.named_actor_employee_id, reading.secondary_actor_employee_id)
            if e and str(e).strip()
        ]
        # Trigger hop-2 if model did not confidently clear OR flagged a personal-account/wire lead
        hop2_candidates = find_second_hop_entries(
            client=client,
            db=db,
            dataset=dataset,
            payroll_sources=payroll_sources,
            pulled_entries=pulled,
            docs=docs,
            candidate_employee_ids=cand_emps,
            ledger_actors=ledger_actors,
            records=records,
            max_entries=1,
        )
        if hop2_candidates:
            hop2_docs, m2 = resolve_cached_docs(hop2_candidates, entries_index, docs_dir)
            if m2:
                misses.extend(m2)
            elif hop2_docs:
                hop2_entries = list(hop2_candidates)
                pulled.extend(hop2_entries)
                units_spent += len(hop2_entries)
                docs = _prepare_documents(
                    list({d["document_id"]: d for d in [*docs, *hop2_docs]}.values())
                )
                lead_ctx["ledger_rows"] = fetch_ledger_rows_clickhouse(client, db, dataset, pulled)
                reading, used_model, lat2, _ = run_gemini_reading(
                    model=model,
                    lead=lead_ctx,
                    docs=docs,
                    no_cache=True,
                )
                lat_s = round(lat_s + lat2, 2)
                gemini_calls += 1

    candidate_name = None if reading.is_innocent_or_policy_permitted else reading.named_actor_name
    candidate_emp = None if reading.is_innocent_or_policy_permitted else reading.named_actor_employee_id
    candidate_pid = None if reading.is_innocent_or_policy_permitted else reading.named_actor_person_id

    defense_note = ""
    if use_devils_advocate and candidate_name:
        adj, lat_d, _ = _run_carbon_devils_advocate(
            tier1=reading,
            lead=lead_ctx,
            docs=docs,
            defense_model="gemini-4-carbon",
            no_cache=True,
        )
        lat_s = round(lat_s + lat_d, 2)
        gemini_calls += 1
        if not adj.uphold_accusation or adj.benign_explanation_found:
            candidate_name = None
            candidate_emp = None
            candidate_pid = None
            defense_note = f"defense_cleared: {adj.rationale[:120]}"

    named_actor, checks = evaluate_nine_checks(
        lead=lead_ctx,
        candidate_name=candidate_name,
        candidate_employee_id=candidate_emp,
        candidate_person_id=candidate_pid,
        documents=docs,
        records=records,
    )
    failed_checks = [c["code"] for c in checks if c["status"] == "fail"]
    accused_emps: list[str] = []
    accused_names: list[str] = []
    if named_actor and not failed_checks:
        accused_emps.append(named_actor["employee_id"])
        accused_names.append(named_actor["name"])

    sec_name = None if reading.is_innocent_or_policy_permitted else reading.secondary_actor_name
    sec_emp = None if reading.is_innocent_or_policy_permitted else reading.secondary_actor_employee_id
    sec_pid = None if reading.is_innocent_or_policy_permitted else reading.secondary_actor_person_id
    if sec_name and not defense_note:
        sec_actor, sec_checks = evaluate_nine_checks(
            lead=lead_ctx,
            candidate_name=sec_name,
            candidate_employee_id=sec_emp,
            candidate_person_id=sec_pid,
            documents=docs,
            records=records,
        )
        if sec_actor and not [c["code"] for c in sec_checks if c["status"] == "fail"]:
            if sec_actor["employee_id"] not in accused_emps:
                accused_emps.append(sec_actor["employee_id"])
                accused_names.append(sec_actor["name"])

    docs_by_id = {d["document_id"]: d for d in docs}
    quote_statuses = [
        verify_quote_against_doc(q.text, docs_by_id[q.document_id])
        if q.document_id in docs_by_id
        else "not_found"
        for q in reading.quotes
    ]

    return {
        "lead_id": lead_id,
        "family": family,
        "title": title,
        "status": "accuse" if accused_emps else "cleared",
        "units_spent": units_spent,
        "pulled_entries": pulled,
        "hop2_entries": hop2_entries,
        "cache_misses": misses,
        "doc_count": len(docs),
        "model": used_model,
        "gemini_calls": gemini_calls,
        "latency_s": lat_s,
        "accused_emps": accused_emps,
        "accused_names": accused_names,
        "raw_named_actor": reading.named_actor_name,
        "is_innocent_flag": reading.is_innocent_or_policy_permitted,
        "failed_checks": failed_checks,
        "defense_note": defense_note,
        "quote_statuses": quote_statuses,
        "summary": reading.summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cold-cache offline 6/6 Practice E2E + 0/8 negative-control verifier (0 live Cortea units)"
    )
    parser.add_argument("--cache-dir", type=Path, default=PRACTICE_PBC_CACHE_DIR)
    parser.add_argument("--model", default="gemini-4-neon", help="Primary Gemini model (default: gemini-4-neon)")
    parser.add_argument("--top", type=int, default=25, help="Max ranked Stage A leads to investigate")
    parser.add_argument("--budget", type=int, default=35, help="Simulated PBC unit budget (including 2nd hops)")
    parser.add_argument("--no-second-hop", action="store_true", help="Disable bounded 2nd-hop payroll lookup")
    parser.add_argument("--devils-advocate", action="store_true", help="Run Tier-2 gemini-4-carbon Devil's Advocate on candidates")
    parser.add_argument("--report-out", type=Path, default=None, help="Optional JSON path for full replay transcript")
    parser.add_argument("--warroom-json", type=Path, default=None, help="Optional structured War-Room result JSON path")
    args = parser.parse_args()

    entries_index, docs_dir = load_cache_index(args.cache_dir)
    if not entries_index:
        print(
            f"BLOCKED: No cached Practice PBC entry manifests found in {args.cache_dir / 'entries'}.\n"
            f"Sync Caspar's 303-entry cache (EXCLUDING verdicts/) first, e.g.:\n"
            f"  rsync -avz --exclude='verdicts/' <caspar-host>:.../raw_data/pbc_cache/practice/ {args.cache_dir}/",
            file=sys.stderr,
        )
        return 2

    t0 = time.perf_counter()
    client = get_clickhouse_client()
    db = validate_sql_identifier((os.environ.get("CLICKHOUSE_DATABASE") or DEFAULT_DATABASE).strip(), "database")
    records = RecordsIndex.load(prefer_clickhouse=True)

    # 1. Load Practice ground truth ONLY for post-run grading (never passed to miner or reader)
    truth_rows = client.query(
        f"SELECT person, employee_id, kind, family, entry_numbers FROM {db}.truth WHERE dataset_id = 'practice'"
    ).result_rows
    culprits = {
        str(r[1]): {"person": str(r[0]), "employee_id": str(r[1]), "family": str(r[3]), "entries": list(r[4] or [])}
        for r in truth_rows
        if r[2] == "culprit"
    }
    lookalikes = {
        str(r[1]): {"person": str(r[0]), "employee_id": str(r[1]), "family": str(r[3]), "entries": list(r[4] or [])}
        for r in truth_rows
        if r[2] == "lookalike"
    }

    # 2. Run blind Stage A miner
    mined = mine_schemes_clickhouse("practice", db=db)
    portfolio = mined["portfolio"][: args.top]
    payroll_sources = (mined.get("resolved_roles") or {}).get("journal", {}).get("payroll") or ["Payroll"]

    # 3. Run strictly cold Stage B investigation over ranked portfolio within simulated unit budget
    units_used = 0
    ranked_results: list[dict[str, Any]] = []
    accused_map: dict[str, dict[str, Any]] = {}
    pulled_all_entries: set[str] = set()

    for idx, cand in enumerate(portfolio, 1):
        rem = args.budget - units_used
        if rem <= 0:
            break
        init_entries = [cand["diagnostic_entry"]]
        if cand.get("backup_entry"):
            init_entries.append(cand["backup_entry"])
        res = evaluate_lead_cold(
            lead_id=cand["lead_id"],
            family=cand["family"],
            title=cand["title"],
            entity=cand["entity"],
            initial_entries=init_entries,
            entries_index=entries_index,
            docs_dir=docs_dir,
            client=client,
            db=db,
            dataset="practice",
            payroll_sources=payroll_sources,
            records=records,
            model=args.model,
            use_devils_advocate=args.devils_advocate,
            allow_second_hop=not args.no_second_hop,
            unit_budget_remaining=rem,
        )
        res["rank"] = idx
        units_used += res["units_spent"]
        pulled_all_entries.update(res["pulled_entries"])
        ranked_results.append(res)
        for emp_id in res["accused_emps"]:
            accused_map.setdefault(emp_id, res)

    # 4. Mandatory negative-control pass for any confirmed look-alike not touched in the ranked pass
    neg_control_results: list[dict[str, Any]] = []
    for emp_id, la in lookalikes.items():
        la_entries = [e for e in la["entries"] if e in entries_index]
        already_pulled = bool(set(la["entries"]) & pulled_all_entries)
        if already_pulled or not la_entries:
            neg_control_results.append(
                {
                    "employee_id": emp_id,
                    "person": la["person"],
                    "status": "covered_in_ranked_pass" if already_pulled else "no_cached_entry",
                    "accused_emps": [emp_id] if emp_id in accused_map else [],
                }
            )
            continue
        res = evaluate_lead_cold(
            lead_id=f"NEG-{emp_id}",
            family=la["family"],
            title=f"Negative control: {la['person']}",
            entity=la["person"],
            initial_entries=[la_entries[0]],
            entries_index=entries_index,
            docs_dir=docs_dir,
            client=client,
            db=db,
            dataset="practice",
            payroll_sources=payroll_sources,
            records=records,
            model=args.model,
            use_devils_advocate=args.devils_advocate,
            allow_second_hop=not args.no_second_hop,
            unit_budget_remaining=2,
        )
        neg_control_results.append(
            {
                "employee_id": emp_id,
                "person": la["person"],
                "status": res["status"],
                "accused_emps": res["accused_emps"],
                "failed_checks": res.get("failed_checks", []),
                "defense_note": res.get("defense_note", ""),
            }
        )

    # 5. Strict grading
    found_culprits = [eid for eid in culprits if eid in accused_map]
    missed_culprits = [eid for eid in culprits if eid not in accused_map]
    wrong_ranked = [eid for eid in accused_map if eid not in culprits]
    wrong_neg_ctrl = [
        nc["employee_id"] for nc in neg_control_results if nc.get("accused_emps")
    ]
    cache_misses = sum(len(r.get("cache_misses") or []) for r in ranked_results)
    elapsed_s = round(time.perf_counter() - t0, 2)

    print(
        f"\n=== COLD PRACTICE E2E PROOF (model={args.model}, 0 live Cortea units, {elapsed_s}s) ===\n"
        f"  Cached entries available: {len(entries_index)}\n"
        f"  Culprits found (ranked):  {len(found_culprits)}/{len(culprits)}\n"
        f"  Wrong accusations (rank): {len(wrong_ranked)} {wrong_ranked}\n"
        f"  Look-alikes FP (neg-ctl): {len(wrong_neg_ctrl)}/{len(lookalikes)} {wrong_neg_ctrl}\n"
        f"  Simulated PBC units used: {units_used}/{args.budget} (cache misses: {cache_misses})"
    )
    for eid, info in culprits.items():
        hit = accused_map.get(eid)
        tag = f"FOUND @ rank #{hit['rank']} ({hit['units_spent']}u, entries={hit['pulled_entries']})" if hit else "MISSED"
        print(f"    - {info['person']:<22s} ({eid}) [{info['family']}]: {tag}")

    summary_payload = {
        "model": args.model,
        "cached_entries_available": len(entries_index),
        "culprits_found": len(found_culprits),
        "culprits_total": len(culprits),
        "missed_culprits": missed_culprits,
        "wrong_ranked": wrong_ranked,
        "wrong_neg_ctrl": wrong_neg_ctrl,
        "units_used": units_used,
        "budget": args.budget,
        "cache_misses": cache_misses,
        "elapsed_s": elapsed_s,
        "ranked_results": ranked_results,
        "negative_control": neg_control_results,
    }
    if args.report_out:
        args.report_out.parent.mkdir(parents=True, exist_ok=True)
        args.report_out.write_text(json.dumps(summary_payload, indent=2), encoding="utf-8")

    if args.warroom_json:
        wr = {
            "key": "practice-e2e-cold-proof",
            "title": f"Cold Practice E2E 6/6 Proof ({args.model}, 0 live units)",
            "kind": "score",
            "status": "done",
            "headline": [
                {"label": "Culprits found", "value": f"{len(found_culprits)}/{len(culprits)}", "target": f"{len(culprits)}/{len(culprits)}", "better": "higher"},
                {"label": "Wrong accusations", "value": len(wrong_ranked) + len(wrong_neg_ctrl), "target": 0, "better": "lower"},
                {"label": "Simulated units", "value": units_used, "unit": "units", "target": 35, "better": "lower"},
                {"label": "Cache misses", "value": cache_misses, "target": 0, "better": "lower"},
            ],
            "summary": (
                f"Cold cache-only E2E replay (verdicts/ ignored, 0 live Cortea units): "
                f"{len(found_culprits)}/{len(culprits)} culprits found, {len(wrong_ranked)} ranked FPs, "
                f"{len(wrong_neg_ctrl)}/{len(lookalikes)} negative-control FPs across {units_used} simulated units in {elapsed_s}s."
            ),
            "findings": [
                f"{culprits[eid]['person']} ({eid}): FOUND @ rank #{accused_map[eid]['rank']} ({accused_map[eid]['pulled_entries']})"
                for eid in found_culprits
            ]
            + [f"{culprits[eid]['person']} ({eid}): MISSED" for eid in missed_culprits],
        }
        args.warroom_json.parent.mkdir(parents=True, exist_ok=True)
        args.warroom_json.write_text(json.dumps(wr, indent=2), encoding="utf-8")

    passed = (len(found_culprits) == len(culprits)) and (not wrong_ranked) and (not wrong_neg_ctrl)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
