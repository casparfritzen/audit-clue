"""Verify Practice case routes, evidence checks and retry behavior without live providers."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from evals.generate_intake_fixtures import PRACTICE_INVOICE, PRACTICE_STATEMENT
from evals.hydrogen_intake_app import create_app
from evals.hydrogen_intake_validation import DOCUMENT_FIELDS, TRANSACTION_FIELDS, IntakeError
from evals.practice_case_fixtures import practice_case_pdfs
from evals.practice_cases import EVENT_TABLE, ClickHousePracticeCaseStore, initialize_practice_case_schema
from evals.test_hydrogen_intake import DOCUMENTS, MODEL, PRACTICE_DEMO, MemoryStore, _expect_error, _local_client, _result

CASE = "/api/intake/practice-cases/" + "2" * 32
INVOICE_ENTRY = ("GJ-2095-0000009", "JEL-00000357")
PAYMENT_ENTRY = ("GJ-2095-0000399", "JEL-00001222")
MEMO = "AP pymt - Ostiton Seals Inc inv IN182263"
SIGNOFF = {"revision": 3, "auditor": "Jordan Auditor", "note": "Checked both original PDFs."}
LEDGER_ROWS = [
    (*INVOICE_ENTRY, "Ostiton Seals Inc inv IN182263"),
    (*PAYMENT_ENTRY, MEMO),
]


class CaseDatabase:
    """Exercise the real ClickHouse adapter against the two known Practice credits."""

    def __init__(self):
        """Start with an empty case table and the two expected ledger lookup results."""
        self.ledger = [[LEDGER_ROWS[0]], [LEDGER_ROWS[1]]]
        self.statements = []
        self.lookups = []
        self.rows = []
        self.missing_table = False
        self.lose_response = False

    def command(self, query):
        """Capture initialization without mutating a live ClickHouse service."""
        self.statements.append(query)

    def query(self, query, parameters, settings=None):
        """Enforce the predicates through which the adapter locates the fixture rows."""
        if ".ledger" in query:
            assert "dataset = 'practice'" in query
            assert "document_number = {reference:String}" in query
            assert "posting_date = {posted_on:Date}" in query
            assert "credit = {amount:Decimal(18, 2)} AND debit = 0" in query
            assert "LIMIT 2" in query
            assert settings == {"max_execution_time": 5}
            self.lookups.append(parameters)
            invoice = parameters["reference"] == "IN182263"
            expected = {
                "source": "Accounts Payable" if invoice else "Cash Disbursements",
                "posted_on": date(2025, 1, 2 if invoice else 7),
                "reference": "IN182263" if invoice else "PAYREF-0318-00069",
                "account": "Source account AP 001 Accounts payable" if invoice else "Source account CASH 001 Cash",
                "amount": Decimal("1273.41"),
            }
            assert parameters == expected
            return SimpleNamespace(result_rows=self.ledger[0 if invoice else 1])
        if self.missing_table:
            raise RuntimeError("private provider detail")
        assert "ORDER BY revision LIMIT 5" in query
        result = sorted(row[1:] for row in self.rows if row[0] == parameters["id"])
        return SimpleNamespace(result_rows=result)

    def insert(self, table, data, *, database, column_names, settings):
        """Commit one event, optionally losing its very first response."""
        if self.missing_table:
            raise RuntimeError("private provider detail")
        assert table == EVENT_TABLE and database == "existing_intake"
        assert column_names == ("case_id", "revision", "command_hash", "payment_memo", "snapshot")
        assert len(data) == 1
        [row] = data
        assert settings == {"async_insert": 0, "insert_deduplicate": 1, "insert_deduplication_token": row[2]}
        self.rows.append(row)
        if self.lose_response:
            self.lose_response = False
            raise RuntimeError("connection reset after commit")


def _fields(keys, values):
    """Build the flat candidate fields expected by the normal Hydrogen verifier."""
    result = []
    for key in keys:
        value, quote = values.get(key, (None, None))
        result.append({"key": key, "value": value, "citation": {"page": 1, "text": quote} if quote else None})
    return result


def _extract(upload):
    """Use hand-transcribed literal excerpts from the generated PDF sources."""
    if upload.document_type == "invoice":
        document = {
            "invoice_number": ("IN182263", "Invoice number: IN182263"),
            "invoice_date": ("2025-01-02", "Invoice date: 2025-01-02"),
            "total_minor": (127341, "Total due: 1,273.41"),
            "currency": ("USD", "Currency: USD"),
        }
        transactions = []
    else:
        document = {"currency": ("USD", "Currency: USD")}
        transactions = [{"fields": _fields(TRANSACTION_FIELDS, {
            "reference": ("PAYREF-0318-00069", "PAYREF-0318-00069"),
            "posted_on": ("2025-01-07", "2025-01-07"),
            "debit_minor": (-127341, "-1,273.41"),
            "description": ("Invoice IN182263", "Invoice IN182263"),
        })}]
    return {
        "model_version": MODEL,
        "fields": _fields(DOCUMENT_FIELDS[upload.document_type], document),
        "transactions": transactions,
    }


def _reader(matches, memo, conclusion="reconciled"):
    """Return a model-shaped reading after checking the narrowly scoped inputs."""
    assert [(m["entry_number"], m["line_id"]) for m in matches] == [INVOICE_ENTRY, PAYMENT_ENTRY]
    assert memo == MEMO
    return {
        "model_version": "gemini-4-neon",
        "conclusion": conclusion,
        "summary": "The invoice reference recurs in the payment memo.",
        "citations": [{"match_id": m["match_id"], "text": m["evidence"][0]["text"]} for m in matches],
    }


def _app(database, *, intake=None, extract=_extract, reader=_reader):
    """Use the real HTTP intake router and case adapter with offline dependencies."""
    return create_app(
        intake or MemoryStore(),
        extract,
        practice_store=ClickHousePracticeCaseStore(database, "existing_intake", "existing_ledger"),
        neon_reader=reader,
    )


def _propose_and_get_command(client):
    """Create a proposal and return the selection a workbench auditor would make."""
    proposal = client.post(CASE)
    assert proposal.status_code == 200, proposal.text
    snapshot = proposal.json()
    command = {"revision": 1, "auditor": "Jordan Auditor", "match_ids": [m["match_id"] for m in snapshot["matches"]]}
    return snapshot, command


def test_case_receipt_replays_old_commands_and_survives_app_restart():
    """Keep the sources and exact Neon result across retries, stale commands and restart."""
    database = CaseDatabase()
    intake = MemoryStore()
    readings = []
    uploads = []

    def extract(upload):
        """Record only the distinct PDF uploads that reached Hydrogen."""
        uploads.append(upload.document_id)
        return _extract(upload)

    def read_neon(matches, memo):
        """Record the time at which confirmed matches reached Neon."""
        readings.append(deepcopy(matches))
        return _reader(matches, memo)

    with _local_client(_app(database, intake=intake, extract=extract, reader=read_neon)) as client:
        _expect_error(client.get(CASE), 404)
        proposal, confirm = _propose_and_get_command(client)
        assert proposal["status"] == "proposed" and proposal["dataset"] == "practice" and proposal["revision"] == 1
        assert proposal["confirmation"] is proposal["reading"] is proposal["signoff"] is None
        invoice, payment = proposal["matches"]
        assert (invoice["entry_number"], invoice["line_id"]) == INVOICE_ENTRY
        assert (payment["entry_number"], payment["line_id"]) == PAYMENT_ENTRY
        for match, (_, filename, source) in zip(proposal["matches"], practice_case_pdfs(), strict=True):
            assert match["filename"] == filename
            assert match["amount_minor"] == 127341 and match["currency"] == "USD"
            assert [citation["label"] for citation in match["evidence"]] == ["Reference", "Posting date", "Amount"]
            assert {citation["page"] for citation in match["evidence"]} == {1}
            download = client.get(f"{DOCUMENTS}/{match['document_id']}/source")
            assert download.content == source and download.headers["Content-Type"] == "application/pdf"

        _expect_error(client.post(CASE + "/read", json={"revision": 1}), 409)
        _expect_error(client.post(CASE + "/confirm", json={**confirm, "match_ids": [invoice["match_id"]] * 2}), 409)
        confirmed = client.post(CASE + "/confirm", json=confirm).json()
        assert confirmed["revision"] == 2 and confirmed["status"] == "confirmed"
        assert confirmed["confirmation"]["auditor"] == "Jordan Auditor"
        assert not readings
        _expect_error(client.post(CASE + "/confirm", json={**confirm, "auditor": "Another Auditor"}), 409)
        read = client.post(CASE + "/read", json={"revision": 2}).json()
        assert read["revision"] == 3 and read["status"] == "read"
        assert read["reading"]["model_version"] == "gemini-4-neon"
        signed = client.post(CASE + "/signoff", json=SIGNOFF).json()
        assert signed["revision"] == 4 and signed["status"] == "signed"
        assert signed["signoff"]["auditor"] == SIGNOFF["auditor"] and signed["signoff"]["note"] == SIGNOFF["note"]
        assert signed["matches"] == proposal["matches"] and signed["reading"] == read["reading"]
        _expect_error(client.post(CASE + "/signoff", json={**SIGNOFF, "note": "Changed note"}), 409)
        assert len(database.lookups) == 2
        assert len(readings) == 1
        assert len(uploads) == 2

    with _local_client(_app(database, intake=intake, extract=extract, reader=read_neon)) as client:
        assert client.get(CASE).json() == signed
        assert client.post(CASE).json() == signed
        assert client.post(CASE + "/read", json={"revision": 2}).json() == signed
        assert client.post(CASE + "/signoff", json=SIGNOFF).json() == signed
        replay = {**confirm, "match_ids": list(reversed(confirm["match_ids"])), "auditor": " Jordan Auditor "}
        assert client.post(CASE + "/confirm", json=replay).json() == signed
        assert len(uploads) == 2 and len(readings) == 1 and len(database.rows) == 4


def test_retry_after_commit_and_concurrent_exact_confirmation():
    """Recover a lost insert response and serialize two competing writes."""
    database = CaseDatabase()
    database.lose_response = True
    with _local_client(_app(database)) as client:
        _expect_error(client.post(CASE), 503)
        proposed, confirm = _propose_and_get_command(client)
        assert proposed["revision"] == 1
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.post, CASE + "/confirm", json=confirm)
            second = pool.submit(client.post, CASE + "/confirm", json=confirm)
            results = [first.result(), second.result()]
        assert [response.status_code for response in results] == [200, 200]
        assert results[0].json() == results[1].json()
        assert len(database.rows) == 2


@pytest.mark.parametrize("replacement", [[], [LEDGER_ROWS[1]] * 2, [(*PAYMENT_ENTRY, "Payout for IN1822630")]])
def test_missing_ambiguous_or_false_memo_link_leaves_no_case(replacement):
    """Require an unambiguous payment credit and the exact invoice token in its memo."""
    database = CaseDatabase()
    database.ledger[1] = replacement
    with _local_client(_app(database)) as client:
        _expect_error(client.post(CASE), 409)
        _expect_error(client.get(CASE), 404)
        assert not database.rows
        assert len(client.get(DOCUMENTS).json()["documents"]) == 2


@pytest.mark.parametrize("bad_value", [127341, -127340])
def test_statement_debit_requires_correct_sign_and_cited_amount(bad_value):
    """An extracted amount must agree with the literal signed PDF payment."""
    database = CaseDatabase()

    def extract(upload):
        """Keep the correct quote with an incorrect extracted number."""
        result = _extract(upload)
        for row in result["transactions"]:
            for field in row["fields"]:
                if field["key"] == "debit_minor":
                    field["value"] = bad_value
        return result

    with _local_client(_app(database, extract=extract)) as client:
        _expect_error(client.post(CASE), 409)
        assert not database.lookups and not database.rows


def test_neon_failure_retry_and_needs_review_cannot_sign():
    """Keep the confirmed revision after a provider error and block a nonreconciled result."""
    database = CaseDatabase()
    attempts = []

    def flaky(matches, memo):
        """Simulate provider overload, ungrounded citations, then a valid review."""
        attempts.append(True)
        if len(attempts) == 1:
            raise IntakeError(503, "Neon is unavailable. Retry the Practice reading.")
        reading = _reader(matches, memo, "needs_review")
        if len(attempts) == 2:
            reading["citations"][0]["text"] = "An uncited conclusion."
        return reading

    with _local_client(_app(database, reader=flaky)) as client:
        _, confirm = _propose_and_get_command(client)
        confirmed = client.post(CASE + "/confirm", json=confirm).json()
        for status in (503, 502):
            _expect_error(client.post(CASE + "/read", json={"revision": 2}), status)
            assert client.get(CASE).json() == confirmed
        read = client.post(CASE + "/read", json={"revision": 2}).json()
        assert read["reading"]["conclusion"] == "needs_review"
        _expect_error(client.post(CASE + "/signoff", json=SIGNOFF), 409)
        assert client.get(CASE).json() == read
        assert len(database.rows) == 3


def test_partial_hydrogen_extraction_can_retry_with_the_same_document_id():
    """Persist only a complete case extraction and reuse the successful invoice on retry."""
    database = CaseDatabase()
    uploads = []

    def extract(upload):
        """Omit a critical payment field on the first attempt to read the statement."""
        uploads.append(upload)
        result = _extract(upload)
        if len(uploads) == 2:
            for field in result["transactions"][0]["fields"]:
                if field["key"] == "debit_minor":
                    field.update(value=None, citation=None)
        return result

    with _local_client(_app(database, extract=extract)) as client:
        _expect_error(client.post(CASE), 409)
        [invoice] = client.get(DOCUMENTS).json()["documents"]
        assert invoice["document_type"] == "invoice"
        proposed, _ = _propose_and_get_command(client)
        assert [upload.document_type for upload in uploads] == ["invoice", "bank_statement", "bank_statement"]
        statement = proposed["matches"][1]
        assert uploads[1].document_id == uploads[2].document_id == statement["document_id"]
        assert len(database.rows) == 1 and len(database.lookups) == 2


def test_guards_case_bounds_and_missing_table_affect_only_case_routes():
    """Use the normal intake guard and keep old demo documents available if case schema is absent."""
    database = CaseDatabase()
    database.missing_table = True

    def extract_old_demo(upload):
        """Return the extraction for the two existing Practice demo PDFs."""
        return _result(PRACTICE_INVOICE if upload.document_type == "invoice" else PRACTICE_STATEMENT)

    with _local_client(_app(database, extract=extract_old_demo)) as client:
        malformed = "/api/intake/practice-cases/" + "A" * 32
        _expect_error(client.get(malformed), 404)
        _expect_error(client.post(CASE, headers={"Origin": "https://example.invalid"}), 403)
        _expect_error(client.get(CASE), 503)
        assert client.get(DOCUMENTS).json() == {"documents": []}
        demo = client.post(PRACTICE_DEMO)
        assert demo.status_code == 200, demo.text
        assert len(demo.json()["documents"]) == 2
        database.missing_table = False
        _expect_error(client.post(CASE + "/read", json={"revision": "1"}), 422)
        _expect_error(client.post(CASE + "/read", json={"revision": True}), 422)
        _expect_error(client.post(CASE + "/read", json={"revision": 1, "dataset": "final"}), 422)
        assert not database.rows


def test_schema_setup_creates_only_the_existing_intake_database_table():
    """Keep case state in one append-only ClickHouse table and reject raw identifiers."""
    database = CaseDatabase()
    initialize_practice_case_schema(database, "existing_intake")
    [statement] = database.statements
    assert "CREATE TABLE IF NOT EXISTS `existing_intake`.intake_practice_case_events" in statement
    assert "ORDER BY (case_id, revision)" in statement
    with pytest.raises(ValueError):
        initialize_practice_case_schema(database, "bad; database")
