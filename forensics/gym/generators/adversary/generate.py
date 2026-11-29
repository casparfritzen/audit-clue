"""CLI for generating reproducible synthetic audits with balanced culpability labels."""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import config as cfg
from .documents import render_bundle
from .ledger import Case, Entry, write_json, write_ledger
from .records import record_schema, write_records
from .scenarios import BUILDERS, Packet, amount, selected_people


def routine(case: Case, slot: int) -> list[Entry]:
    """Generate ordinary postings using the same references, entities and memo conventions."""
    day = case.day()
    vendor = case.rng.choice(case.suppliers[24:])
    clerk = case.staff[4 + slot % 16]
    director = case.staff[slot % 4]
    choice = case.rng.randrange(10)
    if choice < 6:
        doc = case.ref("INV")
        cents = amount(case, 120, 32_000)
        inv_key = case.rng.choice(("parts", "repair", "machine", "freight"))
        return [
            Entry(day, "Accounts Payable", doc, f"{vendor.name} inv {doc}", cents, inv_key, "ap", clerk, director),
            Entry(day + timedelta(days=case.rng.randint(15, 34)), "Cash Disbursements", case.ref("PAYREF"),
                  f"AP pymt - {vendor.name} inv {doc}", cents, "ap", "cash", clerk, director),
        ]
    if choice < 8:
        person = case.staff[40 + slot % 16]
        period = f"{case.year}-{day.month:02d}"
        doc = case.ref(f"PAYSLIP-{period}")
        return [Entry(day, "Payroll", doc, f"Payroll {period} employee {person.employee_id}",
                      amount(case, 2300, 7200), "wages", "cash", None)]
    party = case.rng.choice(case.customers)
    doc = case.ref("RCPT")
    return [Entry(day, "Cash Receipts", doc, f"Receipt {doc} - {party.name}", amount(case, 2200, 32_000),
                  "cash", "ar", None)]


def populate(case: Case, size: int) -> tuple[list[Packet], list[Packet], list[Packet]]:
    """Build matched planted groups and interleave them with routine activity."""
    culprits, lookalikes = [], []
    pairs = selected_people(case)
    for slot, (builder, pair) in enumerate(zip(BUILDERS, pairs, strict=True)):
        for is_guilty, person, target in ((True, pair[0], culprits), (False, pair[1], lookalikes)):
            packet = builder(case, person, is_guilty, slot)
            case.entries.extend(packet.entries)
            target.append(packet)
    reserved = {person for pair in pairs for person in pair}
    eligible = [person for person in case.staff if person not in reserved]
    controls = []
    for builder, (_, lookalike) in zip(BUILDERS, pairs, strict=True):
        candidates = [person for person in eligible if person.title == lookalike.title]
        for index in range(cfg.DOCUMENTED_CONTROL_COHORTS):
            packet = builder(case, candidates[index % len(candidates)], False, index + len(BUILDERS))
            controls.append(packet)
            case.entries.extend(packet.entries)
    raise_capital = date(case.year, 1, 1)
    case.entries.append(Entry(raise_capital, "General", "Not applicable - internal journal",
                              "Opening balances carried forward from prior-year close",
                              size * cfg.OPENING_CAPITAL_CENTS_PER_ENTRY, "cash", "equity", None, case.staff[0]))
    field = case.staff_in("Field Technician")[4:]
    ops = case.staff_in("Operations Manager")[9:]
    for index in range(cfg.BACKGROUND_DUPLICATE_COHORTS):
        case.entries.extend(BUILDERS[-1](case, ops[index % len(ops)], None, index).entries)
    if len(case.entries) > size:
        raise ValueError("Case size is smaller than the evidence and control cohorts.")
    while len(case.entries) < size:
        draw = case.rng.randrange(100)
        slot = case.rng.randrange(88)
        if draw < 6:
            person = case.rng.choice(field)
            count = 4 if draw < 3 else 10
            builder = BUILDERS[0] if count == 4 else BUILDERS[1]
            entries = builder(case, person, None, slot).entries
        elif draw < 9:
            entries = BUILDERS[2](case, case.rng.choice(ops), None, slot).entries
        elif draw < 12:
            entries = BUILDERS[3](case, case.rng.choice(ops), None, slot).entries
        elif draw < 34:
            entries = BUILDERS[4](case, case.rng.choice(ops), None, slot).entries
        elif draw < 43:
            entries = BUILDERS[5](case, case.rng.choice(ops), None, slot).entries
        elif draw < 52:
            entries = BUILDERS[6](case, case.rng.choice(ops), None, slot).entries
        else:
            entries = routine(case, slot)
        remaining = size - len(case.entries)
        if len(entries) <= remaining:
            case.entries.extend(entries)
        elif remaining == 1:
            case.entries.append(Entry(case.day(), "General", case.ref("JV"), "Warehouse courier charges",
                                      amount(case, 140, 900), "freight", "cash", case.staff[22], case.staff[0]))
    return culprits, lookalikes, controls


def generate(seed: int, output: Path, scale: int = 1, *, base_entries: int = cfg.BASE_ENTRIES) -> dict:
    """Generate a case publishable as a directory after its files are complete."""
    if scale not in cfg.SCALES:
        raise ValueError(f"Scale must be one of {cfg.SCALES}")
    output = output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise FileExistsError(f"Choose an empty output directory: {output}")
    practice = cfg.practice_path()
    case = Case(seed)
    schema = record_schema(practice, case.year)
    culprits, lookalikes, controls = populate(case, base_entries * scale)
    public = {
        "generator": cfg.GENERATOR, "seed": seed, "company": case.company, "fiscal_year": case.year,
        "ledger_lines": len(case.entries) * 2, "planted_culprits": len(culprits), "planted_lookalikes": len(lookalikes),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".adversary-", dir=output.parent) as temporary:
        root = Path(temporary) / "case"
        root.mkdir()
        monthly = write_ledger(root / "ledger.csv.gz", case)
        write_records(root / "records", case, monthly, schema)
        docs = root / "documents"
        docs.mkdir()
        packets = {entry.number: (entry, packet) for packet in culprits + lookalikes + controls for entry in packet.entries}
        manifest = {number: render_bundle(docs / number, case, entry, packet)
                    for number, (entry, packet) in sorted(packets.items())}
        write_json(docs / "manifest.json", manifest)
        write_json(root / "case.json", public)
        write_json(root / "truth.json", {
            "generator": cfg.GENERATOR, "seed": seed,
            "culprits": [packet.truth(True) for packet in culprits],
            "lookalikes": [packet.truth(False) for packet in lookalikes],
        })
        root.rename(output)
    return public


def main() -> None:
    """Parse the Case Gym CLI and report case dimensions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True, type=int)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--scale", type=int, choices=cfg.SCALES, default=1)
    args = parser.parse_args()
    summary = generate(args.seed, args.out, args.scale)
    print(f"Generated {args.out}: {summary['ledger_lines']:,} lines, "
          f"{summary['planted_culprits']} culprits, {summary['planted_lookalikes']} look-alikes")


if __name__ == "__main__":
    main()
