"""Compare one scanner section, run now, against a saved engine-parity baseline.

Overview:
    Runs a single consumer (detectors, reconcilers, person_screen or lookups), canonicalizes
    its output the same way as `parity_capture.py`, and prints the differing JSON paths
    against the baseline file. Exit code 0 means identical.

Use cases:
    - `PYTHONPATH=. python -m forensics.tests.parity_diff --baseline base.json --section detectors`
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from forensics.tests.parity_capture import _canonical


def _run_section(section: str, dataset: str) -> Any:
    """Run one consumer and return its raw output in the capture's shape."""
    from forensics.records_parser import RAW_DATA_DIR

    dataset_dir = RAW_DATA_DIR / dataset
    if section == "detectors":
        from forensics.run_scan import run_zero_pbc_scan
        return run_zero_pbc_scan(dataset)
    if section == "reconcilers":
        from forensics.reconcilers import run_reconcilers_with_clears
        leads, clears = run_reconcilers_with_clears(dataset_dir)
        return {"leads": leads, "clears": clears}
    if section == "person_screen":
        from forensics.person_screen import run_person_screen
        return run_person_screen(dataset_dir)
    if section == "lookups":
        from forensics.tests.parity_capture import capture
        full = capture(dataset)["outputs"]
        return {k: v for k, v in full.items() if k not in {"detectors", "reconcilers", "person_screen"}}
    raise SystemExit(f"Unknown section {section!r}")


def diff(a: Any, b: Any, path: str = "$", out: list[str] | None = None, limit: int = 60) -> list[str]:
    """List JSON paths where `a` (baseline) and `b` (current) differ."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}.{k}: only in current")
            elif k not in b:
                out.append(f"{path}.{k}: only in baseline")
            else:
                diff(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: length {len(a)} -> {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(f"{path}: {json.dumps(a)[:150]} -> {json.dumps(b)[:150]}")
    return out


def main() -> None:
    """Print differences for one section and exit non-zero if any."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--section", required=True, choices=["detectors", "reconcilers", "person_screen", "lookups"])
    parser.add_argument("--dataset", default="practice")
    parser.add_argument("--limit", type=int, default=60)
    args = parser.parse_args()
    base = json.loads(args.baseline.read_text())["outputs"]
    current = _canonical(_run_section(args.section, args.dataset))
    expected = base[args.section] if args.section != "lookups" else {
        k: v for k, v in base.items() if k not in {"detectors", "reconcilers", "person_screen"}
    }
    problems = diff(expected, current, limit=args.limit)
    for line in problems:
        print(line)
    print(f"{args.section}: {'IDENTICAL' if not problems else f'{len(problems)}+ differences'}")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
