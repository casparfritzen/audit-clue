"""Offline evaluation script measuring `pbc_ai.docparse` coverage and case conclusions.

Overview:
    Reads a local cached PBC directory (e.g. `raw_data/pbc_cache/practice/`),
    measures exact parse coverage per document type (`full`, `partial`, `failed`),
    and runs `analyze_bundle` over labeled and cleared leads in a scorecard /
    loop state file. Contains zero hardcoded case names, entries, or accounts.

Use Cases:
    - Reproducing honest parser coverage and forensic accuracy metrics offline
      with zero Cortea or Gemini API calls:
      `python -m pbc_ai.docparse.eval_practice --raw-data <path/to/raw_data>`
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from . import analyze_bundle, load_cached_document, parse_document


def _load_delegations(path: Path) -> list[dict[str, str]]:
    """Load `delegations/all.csv` skipping its metadata header block if present."""
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(lines):
        if not line.strip():
            return list(csv.DictReader(lines[idx + 1 :]))
    return list(csv.DictReader(lines)) if lines else []


def evaluate_practice_cache(raw_data_dir: Path) -> dict[str, Any]:
    """Run coverage and lead-level evaluation on a cached Cortea PBC directory."""
    cache_dir = raw_data_dir / "pbc_cache" / "practice"
    doc_dir = cache_dir / "documents"
    entries_dir = cache_dir / "entries"
    delegations = _load_delegations(raw_data_dir / "practice" / "records" / "delegations" / "all.csv")

    coverage_by_type: dict[str, Counter[str]] = defaultdict(Counter)
    failed_docs: list[dict[str, str]] = []
    partial_docs: list[dict[str, Any]] = []
    docs_by_id: dict[str, dict[str, Any]] = {}

    for mp in sorted(doc_dir.glob("*.meta.json")):
        raw_doc = load_cached_document(mp)
        docs_by_id[raw_doc["document_id"]] = raw_doc
        parsed = parse_document(raw_doc)
        coverage_by_type[parsed.doc_type][parsed.parse_status] += 1
        if parsed.parse_status == "failed":
            failed_docs.append(
                {"doc_type": parsed.doc_type, "filename": parsed.filename, "error": parsed.error or ""}
            )
        elif parsed.parse_status == "partial":
            partial_docs.append(
                {"doc_type": parsed.doc_type, "filename": parsed.filename, "unparsed": parsed.unparsed_fragments}
            )

    def _bundle_for_entries(entry_ids: list[str]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        docs: list[dict[str, Any]] = []
        for eid in entry_ids:
            ef = entries_dir / f"{eid}.json"
            if not ef.is_file():
                continue
            ed = json.loads(ef.read_text(encoding="utf-8"))
            for dmeta in ed.get("documents") or []:
                did = dmeta.get("document_id")
                if did and did not in seen and did in docs_by_id:
                    seen.add(did)
                    docs.append(docs_by_id[did])
        return docs

    scorecard_path = raw_data_dir / "scorecard.json"
    known_cases: list[dict[str, Any]] = []
    cleared_cases: list[dict[str, Any]] = []
    if scorecard_path.is_file():
        sc = json.loads(scorecard_path.read_text(encoding="utf-8"))
        for item in sc.get("per_lead_outcomes") or []:
            verdict = item.get("verdict")
            entries = list(item.get("entries_pulled") or [])
            if not entries:
                continue
            analysis = analyze_bundle(_bundle_for_entries(entries), delegations=delegations)
            if verdict in {"accused_correct", "accused_wrong"}:
                accused = item.get("accused_person")
                prof = analysis.person_profile(name=accused) if accused else None
                known_cases.append(
                    {
                        "lead_id": item.get("lead_id"),
                        "truth": verdict,
                        "accused_person": accused,
                        "entries": entries,
                        "profile": prof.to_dict() if prof else None,
                        "signals": [s.to_dict() for s in analysis.signals],
                    }
                )
            elif verdict == "cleared":
                actors = [p.to_dict() for p in analysis.people.values() if p.has_active_role]
                cleared_cases.append(
                    {
                        "lead_id": item.get("lead_id"),
                        "typology": item.get("typology"),
                        "primary_person": item.get("primary_person"),
                        "entries": entries,
                        "active_actors": actors,
                        "signals": [s.to_dict() for s in analysis.signals],
                    }
                )

    totals = Counter()
    for c in coverage_by_type.values():
        totals.update(c)

    return {
        "totals": dict(totals),
        "doc_types_count": len(coverage_by_type),
        "coverage_by_type": {k: dict(v) for k, v in sorted(coverage_by_type.items())},
        "failed_docs": failed_docs,
        "partial_docs": partial_docs,
        "known_cases": known_cases,
        "cleared_cases": cleared_cases,
    }


def main() -> None:
    """CLI entry point for offline practice-cache evaluation."""
    parser = argparse.ArgumentParser(description="Evaluate pbc_ai.docparse on cached practice documents.")
    parser.add_argument(
        "--raw-data",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "raw_data",
        help="Path to raw_data directory containing pbc_cache/practice/",
    )
    parser.add_argument("--json", action="store_true", help="Output full JSON report.")
    args = parser.parse_args()

    report = evaluate_practice_cache(args.raw_data)
    if args.json:
        print(json.dumps(report, indent=2))
        return

    t = report["totals"]
    total = sum(t.values())
    print(
        f"Parsed {total} docs across {report['doc_types_count']} types: "
        f"full={t.get('full', 0)}, partial={t.get('partial', 0)}, failed={t.get('failed', 0)}"
    )
    for dt, counts in report["coverage_by_type"].items():
        print(
            f"  {dt:26s} full={counts.get('full', 0):3d} "
            f"partial={counts.get('partial', 0):3d} failed={counts.get('failed', 0):3d}"
        )
    print("\nKnown-truth cases:")
    for kc in report["known_cases"]:
        prof = kc["profile"] or {}
        inc = [s["pattern"] for s in kc["signals"] if s["polarity"] == "incriminating"]
        exc = [s["pattern"] for s in kc["signals"] if s["polarity"] == "exculpatory"]
        print(
            f"  {kc['lead_id']} ({kc['truth']}, {kc['accused_person']}): "
            f"actor_roles={prof.get('actor_roles')} passive={prof.get('passive_roles')} "
            f"incriminating={inc} exculpatory={exc}"
        )


if __name__ == "__main__":
    main()
