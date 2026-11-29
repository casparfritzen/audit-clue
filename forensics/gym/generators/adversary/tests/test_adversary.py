"""Exercise reproducibility, contract checks and readable evidence without Practice data."""

from __future__ import annotations

from collections import defaultdict
import csv
import gzip
import json
from pathlib import Path

import pytest

from forensics.gym.generators.adversary import config as cfg
from forensics.gym.generators.adversary.artifacts import artifact_test
from forensics.gym.generators.adversary.documents import write_csv
from forensics.gym.generators.adversary.generate import generate
from forensics.gym.generators.adversary.ledger import Case
from forensics.gym.generators.adversary.validate import validate
from pbc_ai.accusation_gate import extract_actor_evidence
from pbc_ai.gemini_verifier import extract_document_text


@pytest.fixture
def practice(tmp_path, monkeypatch):
    """Make a minimal schema reference with one recognizable name to catch copies."""
    root = tmp_path / "reference"
    records = root / "records"
    tables = {
        "company/staff-directory.csv": ("Person ID", "Employee no", "Name", "Title", "Department", "Site", "Manager"),
        "company/supplier-list.csv": ("Supplier ID", "Name", "Category", "City"),
        "company/customer-list.csv": ("Customer ID", "Name", "City"),
        "disclosures/all.csv": ("Filed on", "Employee", "Supplier", "Supplier ID", "Nature"),
        "delegations/all.csv": ("From", "To", "Valid from", "Valid to", "Scope"),
        "chart_of_accounts/all.csv": ("Account", "Name"),
        "trial_balance/2025-01.csv": ("Account", "Opening balance", "Debits", "Credits", "Closing balance"),
    }
    for rel, columns in tables.items():
        path = records / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [("p-00999", "199999", "Remington Exampleton", "CEO", "Finance", "SITE-01", "-")]
        write_csv(path, (("Source", "Exampleton Metals Inc."),), columns, rows if "staff-directory" in rel else [])
    write_csv(records / "index.csv", (("Source", "Exampleton Metals Inc."),), ("path", "kind", "subject ids", "title"),
              [(rel, rel.split("/")[0], Path(rel).stem, rel) for rel in tables])
    with gzip.open(root / "ledger.csv.gz", "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, cfg.LEDGER_COLUMNS)
        writer.writeheader()
        writer.writerow({"Company": "Exampleton Metals Inc."})
    monkeypatch.setenv(cfg.PRACTICE_ENV, str(root))
    return root


def test_deterministic_case(practice, tmp_path):
    """The same seed emits byte-identical files, including gzip and PDF."""
    first, second = tmp_path / "first", tmp_path / "second"
    generate(101, first, base_entries=3000)
    generate(101, second, base_entries=3000)
    for path in first.rglob("*"):
        if path.is_file():
            assert path.read_bytes() == (second / path.relative_to(first)).read_bytes()
    report = validate(first)
    assert report["contract"] == "pass"
    assert report["planted_entries"] == 72
    assert report["background_entries"] == 216


def test_tuning_and_holdout_namespaces():
    """Roster and counterparty identities never repeat across the designated seeds."""
    cases = [Case(seed) for seed in [*range(101, 106), *range(901, 906)]]
    for values in (
        [case.year for case in cases],
        [case.company for case in cases],
        [person.name for case in cases for person in case.staff],
        [party.name for case in cases for party in case.suppliers + case.customers],
    ):
        assert len(set(values)) == len(values)


def test_detects_missing_file_and_practice_identity(practice, tmp_path):
    """A missing manifest file or copied employee identity fails validation."""
    case = tmp_path / "case"
    generate(101, case, base_entries=3000)
    manifest = json.loads((case / "documents/manifest.json").read_text(encoding="utf-8"))
    entry = next(iter(manifest))
    file = case / "documents" / entry / manifest[entry][0]["filename"]
    original = file.read_bytes()
    file.unlink()
    with pytest.raises(ValueError, match="Missing, repeated"):
        validate(case)
    file.write_bytes(original)
    records = case / "records/company/staff-directory.csv"
    records.write_text(records.read_text(encoding="utf-8") + "\nRemington Exampleton\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Practice identity"):
        validate(case)


def test_bundle_integrates_with_production_text_extractor(practice, tmp_path):
    """The evidence extractor sees who claimed each trip and why the visits did not happen."""
    case = tmp_path / "case"
    generate(101, case, base_entries=3000)
    truth = json.loads((case / "truth.json").read_text(encoding="utf-8"))
    claim = next(item for item in truth["culprits"] if item["scheme_family"] == "fictitious_travel_approved")
    entry = claim["entry_numbers"][0]
    manifest = json.loads((case / "documents/manifest.json").read_text(encoding="utf-8"))
    docs = []
    for item in manifest[entry]:
        content = (case / "documents" / entry / item["filename"]).read_bytes()
        text, *_ = extract_document_text({**item, "content_bytes": content})
        docs.append({**item, "text": text})
    actor = extract_actor_evidence(claim["person"], docs, candidate_employee_id=claim["employee_id"])
    assert "claimant" in actor.roles
    assert any("cancellation acknowledgments" in doc["text"] for doc in docs)


def test_artifact_classifier_catches_a_synthetic_id_leak():
    """A memo token present only on planted rows is detected on unseen groups."""
    planted = {f"group-{i}": [("General", ("memo/syntheticmark", "id/9", "order/9"))] for i in range(10)}
    background = defaultdict(list)
    for i in range(30):
        background["General"].append(({
            "Posting date": "02/02/2040", "Entry number": f"GJ-2040-{i + 1:07d}", "Document number": "JV-204",
            "Debit": "58.32", "Memo": "Ordinary courier payment",
        }, i))
    report = artifact_test(planted, background, 10_000, 2040, 101)
    assert report["balanced_accuracy"] == 1
