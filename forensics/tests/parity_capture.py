"""Capture every ledger-backed scanner output on one dataset for engine parity checks.

Overview:
    Runs the full zero-PBC scan (detectors, reconcilers, person screen) and the ledger
    lookup helpers used by the run loops and the backend, then writes one canonical JSON
    file. Run it once before and once after an engine change and diff the two files with
    `parity_diff.py`. Volatile fields (timings, timestamps, absolute paths) are dropped.

Use cases:
    - Proving the ClickHouse scanner returns the same leads, clears and lookups as before.
    - `PYTHONPATH=. python -m forensics.tests.parity_capture --dataset practice --out base.json`
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

_VOLATILE_KEY = re.compile(r"(seconds|_ms$|elapsed|runtime|generated_at|timestamp|_at$|path$|dir$|^engine)", re.I)


def _canonical(value: Any) -> Any:
    """Drop volatile keys, round floats and sort dict keys so two runs compare exactly."""
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
                if not _VOLATILE_KEY.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    if isinstance(value, float):
        return round(value, 4)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if value is None or isinstance(value, (bool, int, str)):
        return value
    return str(value)


def capture(dataset: str) -> dict[str, Any]:
    """Run each ledger consumer once and return its canonical outputs keyed by consumer."""
    from forensics.reconcilers import run_reconcilers_with_clears
    from forensics.records_parser import RAW_DATA_DIR
    from forensics.run_scan import run_zero_pbc_scan
    from forensics.person_screen import run_person_screen
    from forensics.sql_engine import get_ledger_connection
    from pbc_ai.appeal import find_person_payroll_entry
    from pbc_ai.final_run import _fetch_ledger_rows, _validate_entries_in_ledger
    from pbc_ai.stage_a_leads import local_entry_numbers
    from backend import ledger as backend_ledger

    out: dict[str, Any] = {}
    timings: dict[str, float] = {}

    def timed(name: str, fn):
        t = time.perf_counter()
        result = fn()
        timings[name] = round(time.perf_counter() - t, 2)
        return result

    dataset_dir = RAW_DATA_DIR / dataset
    scan = timed("detectors", lambda: run_zero_pbc_scan(dataset))
    out["detectors"] = scan
    leads, clears = timed("reconcilers", lambda: run_reconcilers_with_clears(dataset_dir))
    out["reconcilers"] = {"leads": leads, "clears": clears}
    out["person_screen"] = timed("person_screen", lambda: run_person_screen(dataset_dir))

    entries = sorted({e for lead in scan.get("leads", []) for e in (lead.get("diagnostic_transaction_ids") or [])})[:25]
    probe = entries + ["GJ-0000-0000000"]
    out["fetch_ledger_rows"] = timed("fetch_ledger_rows", lambda: _fetch_ledger_rows(dataset, entries))
    out["validate_entries"] = _validate_entries_in_ledger(dataset, probe)
    out["local_entry_numbers"] = sorted(local_entry_numbers(dataset, probe))
    con = get_ledger_connection(dataset)
    staff = [r for r in con.execute('SELECT "Person ID", "Employee no", "Name", "Title" FROM staff ORDER BY "Person ID" LIMIT 40').fetchall()]
    out["payroll_entry"] = {
        r[0]: find_person_payroll_entry(con, {"Person ID": r[0], "Employee no": r[1], "Name": r[2], "Title": r[3]})
        for r in staff
    }
    out["backend"] = {
        "lookup": [backend_ledger.lookup_entry(dataset, e) for e in entries[:5]],
        "summaries": backend_ledger.entry_summaries(dataset, entries),
        "existing": sorted(backend_ledger.existing_entries(dataset, probe)),
        "reversals": backend_ledger.reversal_entries(dataset, entries),
        "counts": list(backend_ledger.ledger_counts(dataset)),
    }
    return {"dataset": dataset, "timings": timings, "outputs": _canonical(out)}


def main() -> None:
    """Write the canonical capture for one dataset."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", default="practice")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = capture(args.dataset)
    args.out.write_text(json.dumps(result, indent=1, sort_keys=True, default=str), encoding="utf-8")
    print(json.dumps(result["timings"]))


if __name__ == "__main__":
    main()
