"""Offline replay evaluation harness for Practice accusation decisions.

Overview:
    Replays every Practice lead that already has cached PBC documents using only
    local disk caches (`raw_data/pbc_cache/practice/` and `raw_data/practice/`).
    Makes zero Cortea PBC requests and zero accusation submissions. Scores each
    lead's decision against the known labeled accusation outcomes in
    `practice_loop_state.json` (1 known correct, 3 known wrong).

Use Cases:
    - Measuring before/after accusation accuracy when tuning deterministic gate
      rules without spending Cortea metered units or risking false accusations.
    - Producing reproducible per-lead Markdown tables and JSON reports showing
      old decision, new decision, accused person, truth match, and block reasons.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from forensics.records_parser import load_records
from pbc_ai.accusation_gate import AccusationGateResult, evaluate_accusation_gate
from pbc_ai.appeal import (
    AppealCourtDisposition,
    apply_appeal_court,
    build_person_screen_index,
)
from pbc_ai.config import (
    PRACTICE_DATASET,
    REPLAY_EVAL_OUTPUT_PATH,
    PracticeLoopConfig,
    load_practice_config,
)
from pbc_ai.cortea_client import _atomic_write_json
from pbc_ai.gemini_verifier import extract_document_text
from pbc_ai.practice_loop import (
    PracticeGeminiInvestigator,
    PracticeLeadDecision,
    StaffAndPolicyIndex,
    _fetch_ledger_rows_for_entries,
    _norm,
)


def _load_cached_entries_index(entries_dir: Path) -> dict[str, dict[str, Any]]:
    """Load all cached PBC entry payloads from disk (read-only, zero HTTP)."""
    index: dict[str, dict[str, Any]] = {}
    if not entries_dir.is_dir():
        return index
    for path in sorted(entries_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            index[path.stem] = data
    return index


def _load_cached_docs_for_entries(
    entries: Sequence[str],
    entries_index: dict[str, dict[str, Any]],
    documents_dir: Path,
) -> list[dict[str, Any]]:
    """Resolve and extract text for all cached PBC documents linked to `entries`."""
    docs_by_id: dict[str, dict[str, Any]] = {}
    for tx_id in entries:
        entry_payload = entries_index.get(tx_id) or {}
        for raw_doc in entry_payload.get("documents") or []:
            did = str(raw_doc.get("document_id") or "").strip()
            if not did:
                continue
            meta_path = documents_dir / f"{did}.meta.json"
            doc: dict[str, Any]
            if meta_path.is_file():
                try:
                    doc = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    doc = dict(raw_doc)
            else:
                doc = dict(raw_doc)

            # Re-bind local_path into this worktree's documents cache if copied from another machine/path.
            local_path = doc.get("local_path")
            bin_path = documents_dir / f"{did}.bin"
            if (not local_path or not Path(str(local_path)).is_file()) and bin_path.is_file():
                doc["local_path"] = str(bin_path)

            if not doc.get("filename"):
                doc["filename"] = raw_doc.get("filename") or f"{did}.bin"
            if not doc.get("mime_type"):
                doc["mime_type"] = raw_doc.get("content_type") or raw_doc.get("mime_type") or ""

            text, mime_type, sha256, _ = extract_document_text(doc)
            doc["extracted_text"] = text
            doc["mime_type"] = mime_type
            doc["sha256"] = sha256
            tx_ids = list(dict.fromkeys([*(doc.get("transaction_ids") or []), tx_id]))
            doc["transaction_ids"] = tx_ids
            doc.setdefault("transaction_id", tx_id)
            docs_by_id[did] = doc
    return list(docs_by_id.values())


def _find_cached_verdict(
    verdicts_dir: Path,
    lead_id: str,
    entries_pulled: Sequence[str],
    exact_cache_path: Path,
) -> tuple[PracticeLeadDecision, str] | None:
    """Look up an existing cached Gemini verdict by exact hash or matching lead+entries."""
    if exact_cache_path.is_file():
        try:
            payload = json.loads(exact_cache_path.read_text(encoding="utf-8"))
            return PracticeLeadDecision.model_validate(payload["decision"]), str(payload.get("model") or "cache")
        except Exception:
            pass

    target_entries = sorted(entries_pulled)
    candidates: list[tuple[str, PracticeLeadDecision, str]] = []
    if verdicts_dir.is_dir():
        for path in sorted(verdicts_dir.glob(f"{lead_id}_*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if sorted(payload.get("entries_pulled") or []) == target_entries:
                    dec = PracticeLeadDecision.model_validate(payload["decision"])
                    candidates.append((str(payload.get("cached_at") or ""), dec, str(payload.get("model") or "cache")))
            except Exception:
                continue
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1], candidates[0][2]
    return None


def _extract_known_truth(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build per-lead ground truth from recorded Practice accusation results in state."""
    truth: dict[str, dict[str, Any]] = {}
    for lead_id, out in (state.get("outcomes_by_lead") or {}).items():
        acc_correct = out.get("accusation_correct")
        if acc_correct is True or acc_correct is False:
            truth[lead_id] = {
                "expected_correct": bool(acc_correct),
                "accused_person": out.get("accused_person"),
                "accused_employee_id": str(out.get("accused_employee_id") or "").strip() or None,
                "old_verdict": out.get("verdict"),
            }
    return truth


def _same_person(
    name_a: str | None,
    emp_a: str | None,
    name_b: str | None,
    emp_b: str | None,
) -> bool:
    """Return True if two person references identify the same employee."""
    if emp_a and emp_b and str(emp_a).strip() == str(emp_b).strip():
        return True
    return bool(name_a and name_b and _norm(name_a) == _norm(name_b))


def _decide_lead_replay_with_appeal(
    *,
    lead: dict[str, Any],
    decision: PracticeLeadDecision,
    documents: Sequence[dict[str, Any]],
    entries_pulled: Sequence[str],
    ledger_rows: Sequence[dict[str, Any]],
    staff_index: StaffAndPolicyIndex,
    cfg: PracticeLoopConfig,
    apply_gate: bool,
    apply_appeal: bool = True,
    person_screen_index: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str | None, str | None, AccusationGateResult | None, list[str], AppealCourtDisposition | None]:
    """Compute the final accuse/clear decision for one replayed lead."""
    docs_by_id = {str(d.get("document_id") or ""): d for d in documents if d.get("document_id")}
    cited_ids = [d for d in decision.proving_or_clearing_document_ids if d in docs_by_id]
    if not cited_ids and docs_by_id:
        cited_ids = list(docs_by_id.keys())[:3]

    resolved_staff = staff_index.resolve_person(
        name=decision.culprit_name,
        employee_id=decision.culprit_employee_id,
    )
    combined_doc_text = "\n".join(str(d.get("extracted_text") or "") for d in documents)

    # Baseline pre-gate checks (mirrors original practice_loop.py before the new gate).
    legacy_disclosures = staff_index.find_disclosures_for_person(
        person_row=resolved_staff,
        entity_name=str(lead.get("entity_name") or ""),
        entity_id=str(lead.get("entity_id") or ""),
        doc_text=combined_doc_text,
    )

    model_wants_accuse = (
        decision.decision == "accuse"
        and decision.prosecutor_confidence >= cfg.accuse_min_confidence
        and decision.defense_benign_score < cfg.accuse_max_benign_score
        and not decision.is_only_routine_clerk
        and not decision.is_disclosed_interest
        and resolved_staff is not None
        and bool(cited_ids)
        and bool(entries_pulled)
    )

    if not apply_gate:
        if legacy_disclosures or decision.is_disclosed_interest or decision.is_only_routine_clerk:
            return "cleared", None, None, None, ["Cleared by legacy disclosure/clerk check."], None
        if model_wants_accuse and not legacy_disclosures and resolved_staff is not None:
            return (
                "accuse",
                str(resolved_staff.get("Name") or "").strip(),
                str(resolved_staff.get("Employee no") or "").strip(),
                None,
                [],
                None,
            )
        return ("need_more" if decision.decision == "need_more" else "cleared"), None, None, None, [], None

    # Post-model deterministic accusation gate.
    gate_res: AccusationGateResult | None = None
    initial_dec: str
    if model_wants_accuse and resolved_staff is not None:
        canon_name = str(resolved_staff.get("Name") or "").strip()
        canon_emp_id = str(resolved_staff.get("Employee no") or "").strip()
        canon_pid = str(resolved_staff.get("Person ID") or "").strip() or None
        canon_title = str(resolved_staff.get("Title") or "").strip() or None
        gate_res = evaluate_accusation_gate(
            require_documented_intervention=True,
            lead=lead,
            candidate_name=canon_name,
            documents=documents,
            disclosures=staff_index.disclosures,
            ledger_rows=ledger_rows,
            candidate_person_id=canon_pid,
            candidate_employee_id=canon_emp_id,
            candidate_title=canon_title,
            model_flagged_routine_clerk=decision.is_only_routine_clerk,
        )
        initial_dec = "accuse" if gate_res.allowed else "gate_blocked"
    elif decision.decision == "need_more" and not (decision.is_disclosed_interest or decision.is_only_routine_clerk):
        initial_dec = "need_more"
    else:
        initial_dec = "clear"

    if apply_appeal and cfg.enable_appeal_court:
        disp = apply_appeal_court(
            lead=lead,
            original_decision=initial_dec,  # type: ignore[arg-type]
            clearing_summary=decision.proving_or_clearing_summary,
            clearing_reasoning=decision.evidence_reasoning,
            is_only_routine_clerk=decision.is_only_routine_clerk,
            is_disclosed_interest=decision.is_disclosed_interest,
            gate_result=gate_res,
            candidate_row=resolved_staff if initial_dec == "accuse" else None,
            cited_document_ids=cited_ids,
            entries_pulled=entries_pulled,
            documents=documents,
            ledger_rows=ledger_rows,
            staff_index=staff_index,
            fetch_ledger_rows_fn=_fetch_ledger_rows_for_entries,
            person_screen_index=person_screen_index,
            can_pull_more=False,
            enabled=True,
        )
        eff_gate = disp.gate_result or gate_res
        if disp.final_decision == "accuse" and disp.candidate_row is not None:
            return (
                "accuse",
                str(disp.candidate_row.get("Name") or "").strip(),
                str(disp.candidate_row.get("Employee no") or "").strip(),
                eff_gate,
                [disp.written_reason],
                disp,
            )
        final_lbl = "need_more" if disp.final_decision == "need_more" else "cleared"
        reasons = list(eff_gate.reasons) if (eff_gate and not eff_gate.allowed) else [disp.written_reason]
        return final_lbl, None, None, eff_gate, reasons, disp

    if initial_dec == "accuse" and resolved_staff is not None:
        return (
            "accuse",
            str(resolved_staff.get("Name") or "").strip(),
            str(resolved_staff.get("Employee no") or "").strip(),
            gate_res,
            [],
            None,
        )
    if initial_dec == "need_more":
        return "need_more", None, None, gate_res, [], None
    return "cleared", None, None, gate_res, list(gate_res.reasons) if gate_res else [], None


def _decide_lead_replay(
    *,
    lead: dict[str, Any],
    decision: PracticeLeadDecision,
    documents: Sequence[dict[str, Any]],
    entries_pulled: Sequence[str],
    ledger_rows: Sequence[dict[str, Any]],
    staff_index: StaffAndPolicyIndex,
    cfg: PracticeLoopConfig,
    apply_gate: bool,
    apply_appeal: bool = True,
    person_screen_index: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str | None, str | None, AccusationGateResult | None, list[str]]:
    """Backward-compatible 5-tuple replay decision helper."""
    dec, name, emp, gate_res, reasons, _ = _decide_lead_replay_with_appeal(
        lead=lead,
        decision=decision,
        documents=documents,
        entries_pulled=entries_pulled,
        ledger_rows=ledger_rows,
        staff_index=staff_index,
        cfg=cfg,
        apply_gate=apply_gate,
        apply_appeal=apply_appeal,
        person_screen_index=person_screen_index,
    )
    return dec, name, emp, gate_res, reasons


def run_offline_replay(
    *,
    config: PracticeLoopConfig | None = None,
    apply_gate: bool = True,
    allow_live_gemini: bool = False,
    force_fresh_gemini: bool = False,
) -> dict[str, Any]:
    """Replay all Practice leads with cached PBC documents and score against known truth.

    Never calls Cortea PBC or accusation endpoints. Uses cached Gemini verdicts when
    available, falling back to hash-cached Gemini evaluation (with backoff & fallback)
    only if a lead with cached documents has no cached verdict yet.
    """
    cfg = config or load_practice_config()
    scan_bundle = json.loads(cfg.leads_path.read_text(encoding="utf-8"))
    all_leads: list[dict[str, Any]] = list(scan_bundle.get("leads") or [])
    state = (
        json.loads(cfg.loop_state_path.read_text(encoding="utf-8"))
        if cfg.loop_state_path.is_file()
        else {"outcomes_by_lead": {}, "standing_accusations": []}
    )
    outcomes_by_lead: dict[str, dict[str, Any]] = dict(state.get("outcomes_by_lead") or {})
    known_truth = _extract_known_truth(state)

    entries_dir = cfg.pbc_cache_dir / "entries"
    documents_dir = cfg.pbc_cache_dir / "documents"
    entries_index = _load_cached_entries_index(entries_dir)

    records = load_records(PRACTICE_DATASET)
    staff_index = StaffAndPolicyIndex(records)
    person_screen_index = (
        build_person_screen_index(Path(records["records_dir"]).parent)
        if apply_gate and cfg.enable_appeal_court and records.get("records_dir")
        else {}
    )
    investigator = PracticeGeminiInvestigator(cfg, api_key=None if allow_live_gemini else "")
    if allow_live_gemini:
        investigator.preflight()

    rows: list[dict[str, Any]] = []
    totals = {
        "leads_replayed": 0,
        "would_accuse_correct": 0,
        "would_accuse_wrong": 0,
        "would_accuse_unlabeled": 0,
        "cleared": 0,
        "need_more": 0,
        "known_correct_total": sum(1 for t in known_truth.values() if t["expected_correct"]),
        "known_wrong_total": sum(1 for t in known_truth.values() if not t["expected_correct"]),
        "known_wrong_blocked": 0,
        "known_correct_kept": 0,
        "gemini_live_calls_this_replay": 0,
        "skipped_missing_verdict": 0,
    }

    for rank, lead in enumerate(all_leads, start=1):
        lead_id = str(lead.get("lead_id") or f"lead-{rank:03d}")
        prev_out = outcomes_by_lead.get(lead_id) or {}

        # Prefer the exact entries pulled in the recorded run if cached; otherwise any cached entries for this lead.
        prev_entries = [tx for tx in (prev_out.get("entries_pulled") or []) if tx in entries_index]
        if prev_entries:
            entries_pulled = prev_entries
        else:
            all_tx = list(
                dict.fromkeys(
                    [*(lead.get("diagnostic_transaction_ids") or []), *(lead.get("all_transaction_ids") or [])]
                )
            )
            entries_pulled = [tx for tx in all_tx if tx in entries_index]

        if not entries_pulled:
            continue

        documents = _load_cached_docs_for_entries(entries_pulled, entries_index, documents_dir)
        if not documents:
            continue

        ledger_rows = _fetch_ledger_rows_for_entries(entries_pulled)
        exact_cache = investigator._cache_path(
            lead_id=lead_id,
            entries_pulled=entries_pulled,
            doc_shas=[d["sha256"] for d in documents],
        )

        decision: PracticeLeadDecision | None = None
        model_used = "cache"
        from_cache = True

        if not force_fresh_gemini:
            cached_hit = _find_cached_verdict(cfg.verdicts_cache_dir, lead_id, entries_pulled, exact_cache)
            if cached_hit is not None:
                decision, model_used = cached_hit
                from_cache = True

        if decision is None:
            if not allow_live_gemini:
                totals["skipped_missing_verdict"] += 1
                continue
            decision, model_used, from_cache = investigator.evaluate_lead(
                lead=lead,
                entries_pulled=entries_pulled,
                ledger_rows=ledger_rows,
                documents=documents,
                staff_index=staff_index,
                already_found_culprits=[],
                can_pull_more=False,
            )
            if not from_cache:
                totals["gemini_live_calls_this_replay"] += 1

        new_decision, accused_name, accused_emp_id, gate_res, reasons, appeal_disp = _decide_lead_replay_with_appeal(
            lead=lead,
            decision=decision,
            documents=documents,
            entries_pulled=entries_pulled,
            ledger_rows=ledger_rows,
            staff_index=staff_index,
            cfg=cfg,
            apply_gate=apply_gate,
            apply_appeal=apply_gate,
            person_screen_index=person_screen_index,
        )

        old_verdict = str(prev_out.get("verdict") or "unrecorded")
        old_accused = prev_out.get("accused_person")
        truth = known_truth.get(lead_id)

        truth_label = "unlabeled"
        matches_truth: str = "unlabeled"
        if truth is not None:
            if truth["expected_correct"]:
                truth_label = f"correct ({truth['accused_person']})"
                if new_decision == "accuse" and _same_person(
                    accused_name, accused_emp_id, truth["accused_person"], truth["accused_employee_id"]
                ):
                    matches_truth = "match_correct"
                    totals["would_accuse_correct"] += 1
                    totals["known_correct_kept"] += 1
                elif new_decision == "accuse":
                    matches_truth = "different_person"
                    totals["would_accuse_unlabeled"] += 1
                else:
                    matches_truth = "missed_correct"
            else:
                truth_label = f"wrong ({truth['accused_person']})"
                if new_decision == "accuse" and _same_person(
                    accused_name, accused_emp_id, truth["accused_person"], truth["accused_employee_id"]
                ):
                    matches_truth = "still_wrong"
                    totals["would_accuse_wrong"] += 1
                elif new_decision == "accuse":
                    matches_truth = "different_person"
                    totals["would_accuse_unlabeled"] += 1
                else:
                    matches_truth = "blocked_wrong"
                    totals["known_wrong_blocked"] += 1
        else:
            if new_decision == "accuse":
                totals["would_accuse_unlabeled"] += 1

        if new_decision == "cleared":
            totals["cleared"] += 1
        elif new_decision == "need_more":
            totals["need_more"] += 1

        totals["leads_replayed"] += 1
        rows.append(
            {
                "rank": rank,
                "lead_id": lead_id,
                "typology": (lead.get("typologies") or ["unknown"])[0],
                "entries_pulled": entries_pulled,
                "doc_count": len(documents),
                "model_used": model_used,
                "from_cache": from_cache,
                "model_decision": decision.decision,
                "model_culprit": decision.culprit_name,
                "model_confidence": decision.prosecutor_confidence,
                "model_benign_score": decision.defense_benign_score,
                "old_decision": old_verdict,
                "old_accused": old_accused,
                "new_decision": new_decision,
                "would_accuse": accused_name,
                "would_accuse_employee_id": accused_emp_id,
                "truth": truth_label,
                "matches_truth": matches_truth,
                "blocked_rules": list(gate_res.blocked_rules) if gate_res else [],
                "reasons": reasons,
                "actor_roles": list(gate_res.actor_evidence.roles) if gate_res else [],
                "appeal_outcome": appeal_disp.appeal_outcome if appeal_disp else None,
                "appeal_result": appeal_disp.to_appeal_record() if appeal_disp else None,
            }
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset": cfg.dataset,
        "apply_gate": apply_gate,
        "totals": totals,
        "leads": rows,
        "known_limit": (
            "Only 4 of 15 cached leads have ground-truth accusation labels (1 correct, 3 wrong); "
            "this proves the gate fixes known mistakes, not that it generalizes to unseen fraud schemes."
        ),
    }


def format_replay_table(report: dict[str, Any]) -> str:
    """Format a single replay report as a readable Markdown table with totals."""
    lines = [
        "| Lead | Typology | Old Decision | New Decision | Would Accuse | Truth Match | Gate Block Reason |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in report["leads"]:
        accused = r["would_accuse"] or "-"
        reason = "; ".join(r["blocked_rules"]) if r["blocked_rules"] else "-"
        lines.append(
            f"| {r['lead_id']} | {r['typology']} | {r['old_decision']} | {r['new_decision']} "
            f"| {accused} | {r['matches_truth']} | {reason} |"
        )
    t = report["totals"]
    lines.append("")
    lines.append(
        f"Totals (apply_gate={report['apply_gate']}): "
        f"leads={t['leads_replayed']} | "
        f"would-accuse-correct={t['would_accuse_correct']}/{t['known_correct_total']} | "
        f"would-accuse-wrong={t['would_accuse_wrong']}/{t['known_wrong_total']} | "
        f"known-wrong-blocked={t['known_wrong_blocked']}/{t['known_wrong_total']} | "
        f"would-accuse-unlabeled={t['would_accuse_unlabeled']} | "
        f"cleared={t['cleared']}"
    )
    return "\n".join(lines)


def format_before_after_table(before: dict[str, Any], after: dict[str, Any]) -> str:
    """Format side-by-side before/after replay comparison table."""
    after_by_id = {r["lead_id"]: r for r in after["leads"]}
    lines = [
        "| Lead | Typology | Before (No Gate) | After (With Gate) | Would Accuse | Truth Match | Block Rule |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for b in before["leads"]:
        a = after_by_id[b["lead_id"]]
        b_label = f"{b['new_decision']} ({b['would_accuse']})" if b["would_accuse"] else b["new_decision"]
        a_label = f"{a['new_decision']} ({a['would_accuse']})" if a["would_accuse"] else a["new_decision"]
        accused = a["would_accuse"] or "-"
        rule = ", ".join(a["blocked_rules"]) if a["blocked_rules"] else "-"
        lines.append(
            f"| {b['lead_id']} | {b['typology']} | {b_label} | {a_label} | {accused} | {a['matches_truth']} | {rule} |"
        )
    bt = before["totals"]
    at = after["totals"]
    lines.append("")
    lines.append(
        f"Before: would-accuse-correct={bt['would_accuse_correct']}/{bt['known_correct_total']}, "
        f"would-accuse-wrong={bt['would_accuse_wrong']}/{bt['known_wrong_total']}, cleared={bt['cleared']}"
    )
    lines.append(
        f"After:  would-accuse-correct={at['would_accuse_correct']}/{at['known_correct_total']}, "
        f"would-accuse-wrong={at['would_accuse_wrong']}/{at['known_wrong_total']}, "
        f"known-wrong-blocked={at['known_wrong_blocked']}/{at['known_wrong_total']}, cleared={at['cleared']}"
    )
    return "\n".join(lines)


def main() -> None:
    """CLI entrypoint for offline Practice accusation replay evaluation."""
    parser = argparse.ArgumentParser(
        description="Offline replay harness for cached Practice leads (zero Cortea requests)."
    )
    parser.add_argument(
        "--no-gate",
        action="store_true",
        help="Replay without the deterministic accusation gate (baseline mode).",
    )
    parser.add_argument(
        "--compare",
        action="store_true",
        help="Run both before (no gate) and after (with gate) replay and output side-by-side comparison.",
    )
    parser.add_argument(
        "--fresh-gemini",
        action="store_true",
        help="Re-run Gemini with hash-cache instead of reusing prior verdict cache entries.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPLAY_EVAL_OUTPUT_PATH,
        help="Path to write structured JSON replay output.",
    )
    args = parser.parse_args()

    cfg = load_practice_config()
    if args.compare:
        before = run_offline_replay(config=cfg, apply_gate=False, force_fresh_gemini=args.fresh_gemini, allow_live_gemini=args.fresh_gemini)
        after = run_offline_replay(config=cfg, apply_gate=True, force_fresh_gemini=args.fresh_gemini, allow_live_gemini=args.fresh_gemini)
        payload = {"before": before, "after": after}
        _atomic_write_json(args.output, payload)
        print(format_before_after_table(before, after))
        print(f"\nSaved JSON report to {args.output}")
    else:
        report = run_offline_replay(
            config=cfg,
            apply_gate=not args.no_gate,
            force_fresh_gemini=args.fresh_gemini,
            allow_live_gemini=args.fresh_gemini,
        )
        _atomic_write_json(args.output, report)
        print(format_replay_table(report))
        print(f"\nSaved JSON report to {args.output}")


if __name__ == "__main__":
    main()
