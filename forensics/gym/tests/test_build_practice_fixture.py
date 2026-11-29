"""Exercise Practice fixture assembly with synthetic ledger and cache inputs."""

import gzip
import json
from pathlib import Path

import pytest

from forensics.gym.build_practice_fixture import build_fixture, build_truth
from forensics.gym.case_loader import CaseEvidence, read_json

FIRST = "GJ-2040-0000001"
SECOND = "GJ-2040-0000002"
UNCACHED = "GJ-2040-0000003"


def write(path, data):
    """Write a synthetic private input."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def truth_inputs():
    """Use one culprit and one look-alike with separate evidence entries."""
    reviewed = [
        {"person": "Casey Example", "employee_id": "81", "kind": "culprit",
         "entry_numbers": [FIRST, FIRST], "family": "approval_override",
         "document_types": ["entry_change_history"], "summary": "Approval bypass confirmed."},
        {"person": "Jamie Example", "employee_id": "82", "kind": "lookalike",
         "entry_numbers": [SECOND], "family": "valid_delegation",
         "document_types": ["entry_correspondence"], "summary": "Delegation was valid."},
    ]
    standing = [
        {"name": row["person"], "employee_id": row["employee_id"],
         "correct": row["kind"] == "culprit", "transaction_ids": [UNCACHED]}
        for row in reviewed
    ]
    return reviewed, standing


def test_truth_uses_reviewed_entries_and_checks_organizer():
    """Organizer records verify classification without supplying evidence entries."""
    reviewed, standing = truth_inputs()
    truth = build_truth(reviewed, standing, {FIRST, SECOND, UNCACHED}, counts=(1, 1))
    assert truth["culprits"][0]["entry_numbers"] == [FIRST]
    assert truth["culprits"][0]["proving_document_types"] == ["entry_change_history"]
    assert truth["lookalikes"][0]["summary"] == "Delegation was valid."
    assert truth["lookalikes"][0]["clearing_document_types"] == ["entry_correspondence"]
    standing[0]["employee_id"] = "99"
    with pytest.raises(ValueError, match="organizer standings"):
        build_truth(reviewed, standing, {FIRST, SECOND}, counts=(1, 1))


def test_fixture_assigns_mixed_bundles_and_builds_idempotently(tmp_path: Path):
    """History and correspondence stay with their own entry across duplicated records."""
    practice = tmp_path / "input"
    cache = tmp_path / "cache"
    output = tmp_path / "fixture"
    index = practice / "records" / "index.csv"
    index.parent.mkdir(parents=True)
    index.write_text("path,kind\n", encoding="utf-8")
    with gzip.open(practice / "ledger.csv.gz", "wt", encoding="utf-8") as ledger:
        ledger.write("Entry number,Company,Posting date\n")
        for entry in (FIRST, SECOND, UNCACHED):
            ledger.write(f"{entry},Fictional Company,01/01/2040\n")
    docs = [
        "payee_setup-account.html", "entry_correspondence-1.html", "entry_change_history-1.csv",
        "entry_correspondence-2.html", "entry_change_history-2.csv",
    ]
    descriptors = []
    for number, filename in enumerate(docs):
        doc = {"document_id": f"doc-{number}", "filename": filename,
               "content_type": "text/plain", "transaction_ids": [FIRST, SECOND]}
        descriptors.append(doc)
        prefix = cache / "documents" / doc["document_id"]
        write(prefix.with_suffix(".meta.json"), doc)
        prefix.with_suffix(".bin").write_bytes(filename.encode())
    descriptors.append({"document_id": "doc-missing", "transaction_id": SECOND,
                        "transaction_ids": [SECOND], "filename": "extra-2.html",
                        "content_type": "text/html"})
    write(cache / "documents" / "doc-missing.meta.json", descriptors[-1])
    for entry in (FIRST, SECOND):
        write(cache / "entries" / f"{entry}.json", {"documents": descriptors})
    reviewed, standing = truth_inputs()
    args = (practice, cache, reviewed, standing, output)

    assert build_fixture(*args, counts=(1, 1)) == (3, 2, 5, 1)
    manifest_path = output / "documents" / "manifest.json"
    manifest = read_json(manifest_path)
    assert [d["filename"] for d in manifest[FIRST]] == docs[:3]
    assert [d["filename"] for d in manifest[SECOND]] == docs[3:]
    evidence = CaseEvidence(output, "practice", False)
    assert [d["content"] for d in evidence.documents(SECOND)] == [name.encode() for name in docs[3:]]
    assert UNCACHED in evidence.entries and UNCACHED not in manifest
    assert (output / "ledger.csv.gz").samefile(practice / "ledger.csv.gz")
    assert (output / "documents" / FIRST / docs[0]).samefile(cache / "documents" / "doc-0.bin")
    before = manifest_path.stat().st_mtime_ns
    assert build_fixture(*args, counts=(1, 1)) == (3, 2, 5, 1)
    assert manifest_path.stat().st_mtime_ns == before
