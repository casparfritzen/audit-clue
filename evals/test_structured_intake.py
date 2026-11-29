"""Exercise deterministic intake through upload, source download, and review routes."""

from __future__ import annotations

import io
import json
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from evals.hydrogen_intake_app import create_app
from evals.hydrogen_intake_validation import (
    CSV_MIME, JSON_MIME, MAX_TRANSACTIONS, MIME_EXTENSIONS, XLSX_MIME,
)
from evals.structured_intake import MAX_STRUCTURED_TEXT_BYTES
from evals.test_hydrogen_intake import DOCUMENTS, MemoryStore, _expect_error, _local_client, _upload

_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_TYPE_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_INVOICE_CSV = b"\xef\xbb\xbfinvoice_number,invoice_date,total_minor,supplier_name\r\nI-002,2026-02-28, +001234 ,\"ACME, Inc.\"\r\n"
_INVOICE_JSON = b'{"fields":{"invoice_number":"I-002","due_date":null,"total_minor":-0,"supplier_name":"  ACME  "}}'


def _workbook(*, rows: str | None = None, extra_sheet: bool = False, xml_prefix: str = "",
              additional_parts: dict[str, str] | None = None) -> bytes:
    """Generate a single-table OOXML archive with relative and absolute relationships."""
    if rows is None:
        rows = (
            '<row r="1"><c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="inlineStr"><is><t>invoice_date</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>total_minor</t></is></c>'
            '<c r="D1" t="inlineStr"><is><t>supplier_name</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>I-002</t></is></c>'
            '<c r="B2" t="inlineStr"><is><t>2026-02-28</t></is></c>'
            '<c r="C2" t="n"><v>-1234</v></c><c r="D2" t="s"><v>1</v></c></row>'
        )
    sheets = '<sheet name="March &amp; April&quot;s" sheetId="1" r:id="rId1"/>'
    if extra_sheet:
        sheets += '<sheet name="Second" sheetId="2" r:id="rId2"/>'
    parts = {
        "[Content_Types].xml": (
            f'<Types xmlns="{_CONTENT_TYPE_NS}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            '</Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>'
        ),
        "xl/workbook.xml": (
            f'<workbook xmlns="{_SHEET_NS}" xmlns:r="{_OFFICE_REL_NS}"><sheets>{sheets}</sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            f'<Relationships xmlns="{_REL_NS}">'
            f'<Relationship Id="rId1" Type="{_OFFICE_REL_NS}/worksheet" Target="/xl/worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{_OFFICE_REL_NS}/sharedStrings" Target="sharedStrings.xml"/>'
            '</Relationships>'
        ),
        "xl/worksheets/sheet1.xml": f'{xml_prefix}<worksheet xmlns="{_SHEET_NS}"><sheetData>{rows}</sheetData></worksheet>',
        "xl/sharedStrings.xml": (
            f'<sst xmlns="{_SHEET_NS}"><si><t>invoice_number</t></si>'
            '<si><r><t xml:space="preserve">ACME </t></r><r><t>Ltd.</t></r></si></sst>'
        ),
        **(additional_parts or {}),
    }
    source = io.BytesIO()
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, part in parts.items():
            archive.writestr(name, part)
    return source.getvalue()


def _unexpected_extraction(_upload):
    """Fail loudly if structured inputs call the Hydrogen extractor."""
    pytest.fail("structured intake called a model")


def _send(client, source: bytes, mime: str, document_type: str = "invoice"):
    """Upload each structured source with its canonical MIME and extension."""
    return _upload(client, source, document_type=document_type, filename="source" + MIME_EXTENSIONS[mime][0], media_type=mime)


def _by_key(fields: list[dict]) -> dict[str, dict]:
    """Index the canonical extraction fields for assertions."""
    return {field["key"]: field for field in fields}


@pytest.mark.parametrize(("mime", "source", "total", "locator", "quote"), [
    pytest.param(CSV_MIME, _INVOICE_CSV, 1234, "Row 2, column 3", " +001234 ", id="csv"),
    pytest.param(JSON_MIME, _INVOICE_JSON, 0, "/fields/total_minor", "-0", id="json"),
    pytest.param(XLSX_MIME, _workbook(), -1234, "'March & April\"s'!C2", "-1234", id="xlsx"),
])
def test_structured_file_round_trip(mime: str, source: bytes, total: int, locator: str, quote: str):
    """Save original bytes and exact citations, then recover the review on a retry."""
    store = MemoryStore()
    with _local_client(create_app(store, _unexpected_extraction)) as client:
        response = _send(client, source, mime)
        assert response.status_code == 201, response.text
        document = response.json()
        assert document["model_version"] == "deterministic"
        assert document["page_count"] == 0
        assert document["transactions"] == []
        fields = _by_key(document["fields"])
        assert fields["invoice_number"]["value"] == "I-002"
        assert fields["due_date"] == {"key": "due_date", "value": None, "citation": None}
        assert fields["total_minor"] == {
            "key": "total_minor", "value": total,
            "citation": {"locator": locator, "text": quote, "verification": "exact_value"},
        }
        expected_supplier = {CSV_MIME: "ACME, Inc.", JSON_MIME: "ACME", XLSX_MIME: "ACME Ltd."}[mime]
        assert fields["supplier_name"]["value"] == expected_supplier
        url = f"{DOCUMENTS}/{document['document_id']}"
        original = client.get(f"{url}/source")
        assert original.content == source
        assert original.headers["Content-Type"].split(";", 1)[0] == mime
        assert original.headers["Content-Disposition"] == "attachment"
        assert original.headers["Cache-Control"] == "no-store"
        assert original.headers["X-Content-Type-Options"] == "nosniff"
        saved = client.post(f"{url}/reviews", json={
            "decision": "approved", "reviewer": "Auditor", "note": "Compared to source.", "expected_review_id": None,
        })
        assert saved.status_code == 200, saved.text
        assert saved.json()["review"]["decision"] == "approved"

    with _local_client(create_app(store, _unexpected_extraction)) as restarted:
        duplicate = _send(restarted, source, mime)
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json() == saved.json() == restarted.get(url).json()
    assert len(store.review_events) == 1


def test_statement_table_uses_first_populated_normalized_field_and_record_locators():
    """Ignore blank fields and cite logical CSV records even when a cell spans lines."""
    source = (
        b"account_reference,currency,opening_balance_minor,posted_on,description,debit_minor\r\n"
        b',eur, +0042,2026-01-02,"First line\nSecond line",-17\r\n'
        b"AC-7,EUR,42,2026-01-03,Refund,8\r\n"
        b"AC-7,,42,,,\r\n"
    )
    with _local_client(create_app(MemoryStore(), _unexpected_extraction)) as client:
        response = _send(client, source, CSV_MIME, "bank_statement")
        assert response.status_code == 201, response.text
    document = response.json()
    fields = _by_key(document["fields"])
    assert fields["account_reference"]["citation"]["locator"] == "Row 3, column 1"
    assert fields["currency"]["value"] == "EUR"
    assert fields["currency"]["citation"] == {"locator": "Row 2, column 2", "text": "eur", "verification": "exact_value"}
    assert fields["opening_balance_minor"]["value"] == 42
    first, second = [_by_key(row["fields"]) for row in document["transactions"]]
    assert first["description"]["citation"]["text"] == "First line\nSecond line"
    assert second["posted_on"]["citation"]["locator"] == "Row 3, column 4"


def test_json_statement_cites_original_row_index_after_null_transaction():
    """Leave blank transaction values and rows empty without changing source pointers."""
    source = b'{"fields":{},"transactions":[{"description":null},{"description":"Fee","debit_minor":-8}]}'
    with _local_client(create_app(MemoryStore(), _unexpected_extraction)) as client:
        response = _send(client, source, JSON_MIME, "bank_statement")
        assert response.status_code == 201, response.text
    document = response.json()
    assert all(field["value"] is None for field in document["fields"])
    rows = document["transactions"]
    assert len(rows) == 1
    transaction = _by_key(rows[0]["fields"])
    assert transaction["debit_minor"] == {
        "key": "debit_minor", "value": -8,
        "citation": {"locator": "/transactions/1/debit_minor", "text": "-8", "verification": "exact_value"},
    }


def test_xlsx_sparse_statement_cites_visible_cell_addresses():
    """Retain exact worksheet coordinates across missing cells and rows."""
    xml = (
        '<row r="1"><c r="A1" t="inlineStr"><is><t>account_reference</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>debit_minor</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>description</t></is></c></row>'
        '<row r="2"><c r="B2"><v>-17</v></c></row>'
        '<row r="4"><c r="A4" t="inlineStr"><is><t>A7</t></is></c>'
        '<c r="C4" t="inlineStr"><is><t>Refund_x000D_Processed</t></is></c></row>'
    )
    with _local_client(create_app(MemoryStore(), _unexpected_extraction)) as client:
        response = _send(client, _workbook(rows=xml), XLSX_MIME, "bank_statement")
        assert response.status_code == 201, response.text
    document = response.json()
    assert _by_key(document["fields"])["account_reference"]["citation"]["locator"].endswith("!A4")
    first, second = [_by_key(row["fields"]) for row in document["transactions"]]
    assert first["debit_minor"]["citation"]["locator"].endswith("!B2")
    assert second["description"]["citation"]["locator"].endswith("!C4")
    assert second["description"]["citation"]["text"] == "Refund\rProcessed"


@pytest.mark.parametrize(("mime", "source", "kind", "status"), [
    pytest.param(CSV_MIME, b"invoice_number,invoice_number\nA,B", "invoice", 422, id="duplicate-header"),
    pytest.param(CSV_MIME, b"invoice_number,unknown\nA,B", "invoice", 422, id="unknown-header"),
    pytest.param(CSV_MIME, b"invoice_number,total_minor\nA", "invoice", 422, id="ragged-csv"),
    pytest.param(CSV_MIME, b"invoice_number\nA\nB", "invoice", 422, id="invoice-rows"),
    pytest.param(CSV_MIME, b"invoice_number\n\xff", "invoice", 422, id="non-utf8"),
    pytest.param(CSV_MIME, b"currency,credit_minor\nEUR,20\nUSD,30", "bank_statement", 422, id="conflicting-statement"),
    pytest.param(JSON_MIME, b'{"fields":{"invoice_date":"2026-02-29"}}', "invoice", 422, id="invalid-date"),
    pytest.param(JSON_MIME, b'{"fields":{"total_minor":1.25}}', "invoice", 422, id="fractional-amount"),
    pytest.param(JSON_MIME, b'{"fields":{"total_minor":true}}', "invoice", 422, id="boolean-amount"),
    pytest.param(JSON_MIME, b'{"fields":{"total_minor":9007199254740992}}', "invoice", 422, id="unsafe-amount"),
    pytest.param(JSON_MIME, b'{"fields":{"total_minor":NaN}}', "invoice", 422, id="nonstandard-amount"),
    pytest.param(JSON_MIME, b'{"fields":{"supplier_name":{"id":"A","id":"B"}}}', "invoice", 422, id="nested-dupe"),
    pytest.param(JSON_MIME, b'{"fields":{"supplier_name":"A","supplier_\\u006eame":"B"}}', "invoice", 422, id="decoded-dupe"),
    pytest.param(JSON_MIME, b'{"fields":{"invoice_number":null}}', "invoice", 422, id="no-value"),
    pytest.param(JSON_MIME, b'{"fields":{"supplier_name":"\\ud800"}}', "invoice", 422, id="invalid-scalar"),
    pytest.param(JSON_MIME, b'{"fields":{"supplier_name":"A"},"transactions":[]}', "invoice", 422, id="invoice-transactions"),
    pytest.param(JSON_MIME, b'{"fields":{},"transactions":[{"supplier_name":"A"}]}', "bank_statement", 422, id="transaction-key"),
    pytest.param(XLSX_MIME, b"not an archive", "invoice", 415, id="xlsx-signature"),
    pytest.param(XLSX_MIME, _workbook(extra_sheet=True), "invoice", 422, id="multiple-sheets"),
    pytest.param(XLSX_MIME, _workbook(rows='<row r="2"><c r="A2"><f>2+2</f><v>4</v></c></row>'), "invoice", 422, id="uncalculated-formula"),
    pytest.param(XLSX_MIME, _workbook(rows='<row r="2"><c r="A2" t="d"><v>2026-01-01</v></c></row>'), "invoice", 422, id="native-date"),
    pytest.param(XLSX_MIME, _workbook(rows='<row r="2"><c r="A2"><v>1</v><v>2</v></c></row>'), "invoice", 422, id="ambiguous-cell"),
    pytest.param(XLSX_MIME, _workbook(rows='<row r="2"><c r="L2"><v>1</v></c></row>'), "invoice", 422, id="column-cap"),
    pytest.param(XLSX_MIME, _workbook(rows='<row r="81"/>'), "invoice", 422, id="sparse-row-cap"),
    pytest.param(XLSX_MIME, _workbook(xml_prefix='<!DOCTYPE worksheet [<!ENTITY test "abc">]>'), "invoice", 422, id="doctype"),
])
def test_invalid_structured_file_leaves_no_document(mime: str, source: bytes, kind: str, status: int):
    """Reject invalid layouts and unsafe types without storing bytes or extracting."""
    with _local_client(create_app(MemoryStore(), _unexpected_extraction)) as client:
        _expect_error(_send(client, source, mime, kind), status)
        assert client.get(DOCUMENTS).json() == {"documents": []}


def test_structured_file_limits_are_enforced_before_storage():
    """Cap JSON and CSV sizes, XLSX expansion, and the number of statement rows."""
    too_large_workbook = _workbook(additional_parts={"docProps/large.xml": "x" * (16 * 1024 * 1024)})
    transactions = [{"debit_minor": 2}] * MAX_TRANSACTIONS
    source = json.dumps({"fields": {}, "transactions": transactions}).encode("utf-8")
    with _local_client(create_app(MemoryStore(), _unexpected_extraction)) as client:
        _expect_error(_send(client, b" " * (MAX_STRUCTURED_TEXT_BYTES + 1), JSON_MIME), 413)
        _expect_error(_send(client, too_large_workbook, XLSX_MIME), 422)
        _expect_error(_send(client, source, JSON_MIME, "bank_statement"), 422)
        response = _send(client, b"debit_minor\n" + b"2\n" * (MAX_TRANSACTIONS - 1), CSV_MIME, "bank_statement")
        assert response.status_code == 201, response.text
        assert len(response.json()["transactions"]) == MAX_TRANSACTIONS - 1
