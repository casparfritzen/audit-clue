"""Check the Case Gym format, evidence coverage, and ledger-level artifact leakage."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal
import gzip
import json
from pathlib import Path
import re

from . import config as cfg
from .artifacts import inspect_artifacts
from .records import csv_table, record_schema

TOKEN = re.compile(r"[a-z0-9]+")
ENTRY_ID = re.compile(r"GJ-(\d{4})-\d{7}")
LINE_ID = re.compile(r"JEL-\d{8}")
AMOUNT = re.compile(r"\d+\.\d{2}")


def require(condition: bool, reason: str) -> None:
    """Raise a concise validation error when a contract check fails."""
    if not condition:
        raise ValueError(reason)


def load_object(path: Path) -> dict:
    """Read a JSON object with a helpful wrong-type error."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(raw, dict), f"Expected a JSON object in {path.name}")
    return raw


def practice_names(practice: Path) -> dict[int, set[tuple[str, ...]]]:
    """Read prohibited exact identities without exposing reference data in output."""
    names = set()
    for name in ("staff-directory", "supplier-list", "customer-list"):
        _, rows = csv_table(practice / f"records/company/{name}.csv")
        names.update(row["Name"] for row in rows)
    with gzip.open(practice / "ledger.csv.gz", "rt", encoding="utf-8", newline="") as handle:
        names.add(next(csv.DictReader(handle))["Company"])
    by_length: dict[int, set] = {}
    for name in names:
        words = tuple(TOKEN.findall(name.lower()))
        if words:
            by_length.setdefault(len(words), set()).add(words)
    return by_length


def assert_fictional(text: str, forbidden: dict, location: str) -> None:
    """Check complete tokenized identity matches, including names next to punctuation."""
    words = TOKEN.findall(text.lower())
    for length, identities in forbidden.items():
        if any(tuple(words[start:start + length]) in identities for start in range(len(words) - length + 1)):
            raise ValueError(f"Practice identity found in {location}")


def validate_records(root: Path, schema: dict, forbidden: dict) -> dict[str, str]:
    """Validate the free record tree, index and staff directory."""
    actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    require(actual == set(schema), "Free record filenames differ from the Practice layout")
    for name, (columns, _) in schema.items():
        path = root / name
        if path.suffix == ".csv":
            require(csv_table(path)[0] == columns, f"Wrong CSV columns in {name}")
        assert_fictional(document_text(path), forbidden, name)
    _, index = csv_table(root / "index.csv")
    indexed = {row["path"]: row["kind"] for row in index}
    require(len(index) == len(indexed) and indexed == {name: kind for name, (_, kind) in schema.items()
                                                       if name != "index.csv"},
            "Free records index does not describe the generated tree")
    _, staff = csv_table(root / "company/staff-directory.csv")
    result = {row["Employee no"]: row["Name"] for row in staff}
    require(len(result) == len(staff), "Duplicate employee ID in staff directory")
    return result


def document_text(path: Path) -> str:
    """Read all extractable evidence text and check container signatures."""
    if path.suffix == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() for page in PdfReader(path).pages)
    raw = path.read_text(encoding="utf-8")
    if path.suffix == ".html":
        require(raw.startswith("<!doctype html>"), f"Invalid HTML file {path.name}")
        return re.sub(r"<[^>]+>", " ", raw)
    return raw


def validate_evidence(
    root: Path, truth: dict, public: dict, staff: dict[str, str], forbidden: dict,
) -> dict[str, str]:
    """Validate truth, evidence types, and the manifest's exact per-entry inventory."""
    require(set(truth) == {"generator", "seed", "culprits", "lookalikes"}, "Wrong truth.json keys")
    require(truth["generator"] == public["generator"] and truth["seed"] == public["seed"], "Truth seed or generator mismatch")
    groups: dict[str, str] = {}
    expected: dict[str, set[str]] = {}
    seen_people = set()
    for group, family, evidence in (
        ("culprits", "scheme_family", "proving_document_types"),
        ("lookalikes", "lookalike_family", "clearing_document_types"),
    ):
        require(len(truth[group]) == public[f"planted_{group}"], f"Wrong number of {group}")
        for row in truth[group]:
            require(set(row) == {"person", "employee_id", family, "entry_numbers", evidence, "summary", "targets"},
                    f"Wrong fields on a {group} item")
            person_id = row["employee_id"]
            require(person_id in staff and row["person"] == staff[person_id] and person_id not in seen_people,
                    f"Unresolved or repeated {group} employee ID")
            seen_people.add(person_id)
            require(bool(row[family]) and row["summary"].strip().endswith("."), "Missing family or auditor summary")
            require(bool(row["targets"]) and all(re.fullmatch(r"(?:forensics|pbc_ai)/\w+\.py:\w+", t)
                                                 for t in row["targets"]), "Invalid pipeline target tag")
            require(bool(row["entry_numbers"]) and bool(row[evidence]), "Missing truth entries or document types")
            for entry in row["entry_numbers"]:
                require(ENTRY_ID.fullmatch(entry) is not None and entry not in groups, f"Invalid or duplicate truth entry {entry}")
                groups[entry] = person_id
                expected[entry] = set(row[evidence])
    manifest = load_object(root / "manifest.json")
    require(set(expected) <= set(manifest), "Some truth entries lack evidence bundles")
    actual = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    declared = {"manifest.json"}
    for entry, bundle in manifest.items():
        require(ENTRY_ID.fullmatch(entry) is not None and bool(bundle), f"Invalid evidence bundle for {entry}")
        types = set()
        for item in bundle:
            require(set(item) == {"filename", "mime_type", "document_type"}, f"Wrong manifest columns for {entry}")
            filename, kind, mime = item["filename"], item["document_type"], item["mime_type"]
            require(re.fullmatch(r"[a-zA-Z0-9_.-]+", filename) is not None
                    and kind in cfg.EVIDENCE_TITLES and filename.startswith(f"{kind}-"),
                    f"Invalid document filename or type for {entry}")
            ext = Path(filename).suffix
            require({".html": "text/html", ".csv": "text/csv", ".pdf": "application/pdf"}.get(ext) == mime,
                    f"MIME differs from extension in {filename}")
            location = f"{entry}/{filename}"
            path = root / location
            require(location in actual and location not in declared and not path.is_symlink(),
                    f"Missing, repeated, or linked document {location}")
            content = document_text(path)
            require(bool(content.strip()) and "targets" not in content, f"Empty document or leaked tag in {location}")
            assert_fictional(content, forbidden, location)
            declared.add(location)
            types.add(kind)
        require(expected.get(entry, set()) <= types, f"Missing proving or clearing types for {entry}")
    require(actual == declared, "Unlisted files in documents/")
    return groups


def ledger_rows(case: Path, public: dict, referenced: set[str], forbidden: dict):
    """Yield ledger rows while checking schema, identities, balance and all references."""
    balances: dict[str, Decimal] = {}
    parents: dict[str, str] = {}
    line_counts: Counter = Counter()
    count = 0
    with gzip.open(case / "ledger.csv.gz", "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        require(tuple(reader.fieldnames or ()) == cfg.LEDGER_COLUMNS, "Ledger columns differ from Practice")
        for row in reader:
            count += 1
            entry = row["Entry number"]
            day = datetime.strptime(row["Posting date"], "%m/%d/%Y").date()
            require(ENTRY_ID.fullmatch(entry) is not None and entry.split("-")[1] == str(day.year),
                    f"Invalid Entry number or Posting date on line {count}")
            require(row["Company"] == public["company"] and None not in row, f"Invalid company or row shape at {entry}")
            require(LINE_ID.fullmatch(row["Line ID"]) is not None and LINE_ID.fullmatch(row["Parent line ID"]) is not None,
                    f"Invalid line ID or parent at {entry}")
            parent = parents.setdefault(entry, row["Line ID"])
            line_counts[entry] += 1
            require(row["Parent line ID"] == parent and int(row["Line"]) == line_counts[entry], f"Broken line order at {entry}")
            debit, credit = row["Debit"], row["Credit"]
            require(bool(debit) != bool(credit) and AMOUNT.fullmatch(debit or credit) is not None,
                    f"Malformed debit or credit at {entry}")
            balances[entry] = balances.get(entry, Decimal(0)) + Decimal(debit or "0") - Decimal(credit or "0")
            assert_fictional(" ".join((row["Memo"], row["Preparer"], row["Approver"])), forbidden, entry)
            yield row
    require(count == public["ledger_lines"], "Ledger line count differs from case.json")
    require(referenced <= balances.keys(), "Truth or document manifest references a missing entry")
    require(all(balance == 0 for balance in balances.values()), "Unbalanced ledger entry")


def validate(case: Path) -> dict:
    """Run contract and artifact checks and return the measured balanced accuracy."""
    public = load_object(case / "case.json")
    require(set(public) == {"generator", "seed", "company", "fiscal_year", "ledger_lines",
                            "planted_culprits", "planted_lookalikes"}, "Wrong case.json keys")
    require(public["generator"] == cfg.GENERATOR and public["planted_lookalikes"] >= public["planted_culprits"] >= 8,
            "Wrong generator or insufficient truth item counts")
    practice = cfg.practice_path()
    with gzip.open(practice / "ledger.csv.gz", "rt", newline="") as handle:
        require(tuple(next(csv.reader(handle))) == cfg.LEDGER_COLUMNS, "Configured ledger headers differ from Practice")
    forbidden = practice_names(practice)
    truth = load_object(case / "truth.json")
    assert_fictional(json.dumps(public) + json.dumps(truth), forbidden, "case or truth metadata")
    schema = record_schema(practice, public["fiscal_year"])
    staff = validate_records(case / "records", schema, forbidden)
    groups = validate_evidence(case / "documents", truth, public, staff, forbidden)
    manifest = load_object(case / "documents/manifest.json")
    report = inspect_artifacts(ledger_rows(case, public, set(manifest), forbidden), groups, public)
    passed = report["balanced_accuracy"] <= cfg.ARTIFACT_MAX_ACCURACY
    return {"contract": "pass", "artifact_test": "pass" if passed else "fail", **report}


def main() -> None:
    """Validate a generated case and exit nonzero on contract or artifact failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = validate(args.case)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Validation failed: {error}\n")
    print(json.dumps(report, indent=2))
    if report["artifact_test"] == "fail":
        parser.exit(1, f"Balanced accuracy exceeded {cfg.ARTIFACT_MAX_ACCURACY:.0%}\n")


if __name__ == "__main__":
    main()
