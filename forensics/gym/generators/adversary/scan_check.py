"""Run the production zero-PBC scan and score its ranks in a separate process."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
import gzip
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def scan_only(root: Path, dataset: str) -> None:
    """Point loaders at ledger and free records in a sandbox, then run the normal scanner."""
    from forensics import records_parser, run_scan, sql_engine

    records_parser.RAW_DATA_DIR = sql_engine.RAW_DATA_DIR = run_scan.RAW_DATA_DIR = root
    run_scan.run_zero_pbc_scan(dataset)


def stage_ledger(source: Path, target: Path, *, iso_date_copy: bool) -> None:
    """Optionally normalize dates in a scratch copy without changing any accounting data."""
    if not iso_date_copy:
        target.symlink_to(source)
        return
    with gzip.open(source, "rt", encoding="utf-8", newline="") as original:
        with gzip.open(target, "wt", encoding="utf-8", newline="") as normalized:
            reader = csv.DictReader(original)
            writer = csv.DictWriter(normalized, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                row["Posting date"] = datetime.strptime(row["Posting date"], "%m/%d/%Y").date().isoformat()
                writer.writerow(row)


def evaluate(case: Path, *, iso_date_copy: bool = False) -> dict:
    """Score transaction overlap and named people after the scan process exits."""
    case = case.resolve()
    dataset = "adversary"
    with TemporaryDirectory(prefix="adversary-scan-") as directory:
        root = Path(directory)
        inputs = root / dataset
        inputs.mkdir()
        stage_ledger(case / "ledger.csv.gz", inputs / "ledger.csv.gz", iso_date_copy=iso_date_copy)
        (inputs / "records").symlink_to(case / "records")
        subprocess.run([sys.executable, "-m", __package__ + ".scan_check", "--scan-inputs", str(root),
                        "--dataset", dataset], check=True)
        bundle = json.loads((root / f"{dataset}_leads.json").read_text(encoding="utf-8"))
    truth = json.loads((case / "truth.json").read_text(encoding="utf-8"))
    score = {"iso_date_copy": iso_date_copy, "suspect_clusters": bundle["suspects_count"], "scan_seconds": bundle["runtime_seconds"]}
    for group in ("culprits", "lookalikes"):
        score[group] = []
        for item in truth[group]:
            tx = set(item["entry_numbers"])
            related = []
            for rank, lead in enumerate(bundle["leads"], 1):
                if not tx.intersection(lead["all_transaction_ids"]):
                    continue
                primary = lead["primary_person"] or {}
                people = [primary, *lead["related_people"]]
                related.append({
                    "rank": rank,
                    "primary": primary.get("name"),
                    "named": any(person.get("employee_id") == item["employee_id"] for person in people),
                    "diagnostic": bool(tx.intersection(lead["diagnostic_transaction_ids"])),
                })
            score[group].append({"person": item["person"], "ranks": related})
    return score


def main() -> None:
    """Run the scored scan or the subprocess's ledger-only entry point."""
    cli = argparse.ArgumentParser(description=__doc__)
    command = cli.add_mutually_exclusive_group(required=True)
    command.add_argument("--case", type=Path)
    command.add_argument("--scan-inputs", type=Path, help=argparse.SUPPRESS)
    cli.add_argument("--iso-date-copy", action="store_true", help="Stage a date-normalized copy for the ledger loader")
    cli.add_argument("--dataset", help=argparse.SUPPRESS)
    args = cli.parse_args()
    if args.scan_inputs is not None:
        scan_only(args.scan_inputs, args.dataset)
    else:
        print(json.dumps(evaluate(args.case, iso_date_copy=args.iso_date_copy), indent=2))


if __name__ == "__main__":
    main()
