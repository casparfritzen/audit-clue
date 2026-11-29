"""Check the published mock Practice fixtures against their intake manifest."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from evals.generate_intake_fixtures import main
from evals.hydrogen_intake_validation import validate_upload


def test_practice_fixture_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Generate without Poppler and verify signed, page-scoped cited facts."""
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(sys, "argv", ["generate_intake_fixtures.py", "--practice", "--out", str(tmp_path)])
    main()

    invoice_filename = "mock-practice-invoice.pdf"
    statement_filename = "mock-practice-bank-statement.pdf"
    manifest = json.loads((tmp_path / "expected.json").read_text(encoding="utf-8"))
    assert set(manifest) == {invoice_filename, statement_filename}
    assert {path.name for path in tmp_path.iterdir()} == set(manifest) | {"expected.json"}

    for filename, fixture in manifest.items():
        upload = validate_upload(fixture["document_type"], filename, "application/pdf",
                                 (tmp_path / filename).read_bytes())
        assert len(upload.page_texts) == fixture["page_count"]
        assert all(page and "Mock Practice" in page for page in upload.page_texts)
        for fields in [fixture["fields"], *(row["fields"] for row in fixture["transactions"])]:
            for field in fields:
                quote = field["citation"]
                if field["value"] is None:
                    assert quote is None
                    continue
                assert quote["verification"] == "text_match"
                assert 1 <= quote["page"] <= len(upload.page_texts)
                assert quote["text"] in upload.page_texts[quote["page"] - 1]
        if filename == invoice_filename:
            assert "Terms: Net 30" in upload.page_texts[0]
            assert "Due date:" not in upload.page_texts[0]

    invoice = {field["key"]: field for field in manifest[invoice_filename]["fields"]}
    statement = manifest[statement_filename]
    assert invoice["due_date"] == {"key": "due_date", "value": None, "citation": None}
    assert statement["page_count"] == 2
    closing_balance = next(field for field in statement["fields"] if field["key"] == "closing_balance_minor")
    assert closing_balance["citation"]["page"] == 2
    payment, fee, refund = [{field["key"]: field for field in row["fields"]} for row in statement["transactions"]]
    assert payment["description"]["value"] == f"Invoice {invoice['invoice_number']['value']}"
    assert payment["debit_minor"]["value"] == -invoice["total_minor"]["value"]
    assert fee["debit_minor"]["value"] == -9600
    assert fee["credit_minor"]["value"] is None
    assert refund["debit_minor"]["value"] is None
    assert refund["credit_minor"]["value"] == 9600
    assert refund["reference"]["citation"]["page"] == 2
