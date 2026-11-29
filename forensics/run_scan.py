"""CLI and entrypoint for running the zero-PBC forensics scan."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from forensics.detectors import run_all_detectors
from forensics.records_parser import RAW_DATA_DIR
from forensics.scan_metrics import format_detector_metrics


def run_zero_pbc_scan(dataset: str = "practice") -> dict[str, Any]:
    """Run all zero-PBC forensic detectors, write raw_data/{dataset}_leads.json, and return ScanBundle."""
    t0 = time.perf_counter()
    bundle = run_all_detectors(dataset)
    elapsed_s = round(time.perf_counter() - t0, 3)

    bundle["runtime_seconds"] = elapsed_s
    bundle["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    basename = Path(dataset).name
    _write_json(RAW_DATA_DIR / f"{basename}_data_profile.json", bundle["data_profile"])
    _write_json(RAW_DATA_DIR / f"{basename}_leads.json", bundle)
    return bundle


def _write_json(out_path: Path, payload: dict[str, Any]) -> None:
    """Atomically publish a scan artifact."""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.stem}_", suffix=".tmp", dir=str(out_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
        os.replace(tmp_name, out_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run zero-PBC Audit Clue forensic scan.")
    parser.add_argument("--dataset", default="practice", help="Dataset directory name under raw_data/ (default: practice)")
    args = parser.parse_args()

    bundle = run_zero_pbc_scan(args.dataset)
    print(f"Dataset: {bundle['dataset']}")
    print(f"Runtime: {bundle['runtime_seconds']:.3f}s")
    print(f"Ledger rows: {bundle['ledger_rows']:,} | Unique Entry numbers: {bundle['unique_entries']:,}")
    print(f"Suspect clusters: {bundle['suspects_count']} | Cleared innocent look-alikes: {bundle['cleared_count']}")
    print(f"Deduplicated total exposure: ${bundle['total_exposure']:,.2f}")
    print(f"Output written: {Path(RAW_DATA_DIR) / (Path(args.dataset).name + '_leads.json')}")

    print(f"Data profile: {RAW_DATA_DIR / (Path(args.dataset).name + '_data_profile.json')}")

    print("\n" + format_detector_metrics(bundle["data_profile"]["detectors"]))
    print("\n--- Top 10 Suspect Clusters ---")
    for lead in bundle["leads"][:10]:
        pp = lead.get("primary_person") or {}
        pname = pp.get("name", "N/A")
        pemp = pp.get("employee_id", "")
        print(
            f"[{lead['lead_id']}] EVOI={lead['evoi_score']} Risk={lead['risk_score']} | "
            f"${lead['exposure_amount']:,.2f} ({lead['distinct_entry_count']} entries) | "
            f"{lead['title']}"
        )
        print(
            f"   Primary: {pname} ({pemp}) | Entity: {lead.get('entity_name')} | "
            f"Diag IDs: {lead['diagnostic_transaction_ids']}"
        )
        for sig in lead["signals"][:2]:
            print(f"   Signal [{sig['code']}]: {sig['summary']}")
        if lead.get("ap_clerk_trap_warning"):
            print(f"   Trap Warning: {lead['ap_clerk_trap_warning']}")

    print("\n--- Cleared Innocent Look-Alikes ---")
    for cl in bundle["cleared"]:
        print(f"[{cl['lead_id']}] {cl['title']} -> {cl['cleared_reason']}")


if __name__ == "__main__":
    main()
