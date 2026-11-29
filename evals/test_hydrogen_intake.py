"""Exercise intake's HTTP contract with synthetic source files and injected dependencies."""

from __future__ import annotations

import json
import re
import shutil
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials

from evals import hydrogen_intake_app, hydrogen_intake_extract
from evals.generate_intake_fixtures import (
    BANK_STATEMENT,
    INVOICE,
    PRACTICE_INVOICE,
    PRACTICE_STATEMENT,
    fixture_pdf,
    generate,
    make_pdf,
)
from evals.hydrogen_intake_app import IntakeService, create_app, install_workbench_intake
from evals.hydrogen_intake_validation import MAX_SOURCE_BYTES, MAX_TRANSACTIONS
from pbc_ai.config import GEMINI_LAST_FALLBACK_MODEL

DOCUMENTS = "/api/intake/documents"
PRACTICE_DEMO = "/api/intake/demo/practice"
PROJECT_ROOT_ENV = "AUDIT_CLUE_INTAKE_PROJECT_ROOT"
DATABASE_ENV = "AUDIT_CLUE_INTAKE_CLICKHOUSE_DATABASE"
MODEL = "gemini-4-hydrogen"
SUMMARY_KEYS = {"document_id", "document_type", "filename", "media_type", "model_version", "created_at", "review"}


class MemoryStore:
    """Keep test data across app recreation while avoiding a live ClickHouse connection."""

    def __init__(self) -> None:
        """Start with no sources, documents, or review events."""
        self.documents = {}
        self.sources = {}
        self.review_events = []

    def get_document(self, document_id: str) -> dict | None:
        """Return a fresh copy of a document and its latest review."""
        return deepcopy(self.documents.get(document_id))

    def list_documents(self) -> list[dict]:
        """Return newest-first document records."""
        return [
            deepcopy({key: document[key] for key in SUMMARY_KEYS})
            for document in reversed(self.documents.values())
        ]

    def get_source(self, document_id: str) -> tuple[bytes, str] | None:
        """Return immutable source bytes with their media type."""
        return self.sources.get(document_id)

    def save_document(self, upload, document: dict) -> None:
        """Store the complete extraction and original bytes under one document ID."""
        assert upload.source_sha256 == sha256(upload.source).hexdigest()
        self.documents[upload.document_id] = deepcopy(document)
        self.sources[upload.document_id] = (upload.source, upload.media_type)

    def append_review(self, document_id: str, review: dict) -> None:
        """Record a new event and update the latest review exposed through the store."""
        self.review_events.append((document_id, deepcopy(review)))
        self.documents[document_id]["review"] = deepcopy(review)


def _result(fixture: dict) -> dict:
    """Return an injected extraction shaped like the model's structured output."""
    return {"model_version": MODEL, "fields": deepcopy(fixture["fields"]),
            "transactions": deepcopy(fixture["transactions"])}


def _local_client(app: FastAPI) -> TestClient:
    """Connect as the loopback Vite proxy with its normal Host header."""
    return TestClient(app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))


def _upload(client: TestClient, source: bytes, *, document_type: str = "invoice",
            filename: str = "invoice.pdf", media_type: str = "application/pdf"):
    """Send the original bytes through the application's upload endpoint."""
    return client.post(DOCUMENTS, params={"document_type": document_type, "filename": filename},
                       headers={"Content-Type": media_type}, content=source)


def _expect_error(response, status: int) -> None:
    """Check that a rejected request provides a readable error without a success payload."""
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, str) and detail.strip()


def test_normal_workbench_keeps_separate_limits_for_json_and_intake_upload(monkeypatch):
    """The normal app serves intake without widening the existing write limit."""
    from backend import main

    def no_background_probe():
        """Keep the test offline while starting the actual application lifespan."""

    monkeypatch.setattr(main, "_warm_leads", no_background_probe)
    monkeypatch.setattr(main.ledger, "probe_clickhouse", no_background_probe)
    monkeypatch.delenv(PROJECT_ROOT_ENV, raising=False)
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    with _local_client(main.app) as client:
        assert client.get("/api/health").status_code == 200
        _expect_error(client.get(DOCUMENTS), 503)

        def open_test_intake(_resources):
            """Provide storage without contacting any Google or ClickHouse service."""
            return IntakeService(MemoryStore(), lambda _: _result(INVOICE))

        monkeypatch.setattr(hydrogen_intake_app, "_configured_intake", open_test_intake)
        legacy_oversize = b"x" * (main.config.MAX_REQUEST_BODY_BYTES + 1)
        _expect_error(client.post("/api/datasets/practice/accuse/confirm", content=legacy_oversize), 413)
        _expect_error(client.post(PRACTICE_DEMO, content=legacy_oversize), 413)
        _expect_error(_upload(client, legacy_oversize), 415)

        oversized = b"x" * (MAX_SOURCE_BYTES + 1)
        _expect_error(_upload(client, oversized), 413)
        streamed = client.post(
            DOCUMENTS,
            params={"document_type": "invoice", "filename": "invoice.pdf"},
            headers={"Content-Type": "application/pdf"},
            content=iter((oversized[:MAX_SOURCE_BYTES], oversized[-1:])),
        )
        _expect_error(streamed, 413)


def test_practice_demo_retries_partial_write_and_reuses_manual_upload(tmp_path: Path):
    """A partial batch has no success receipt and its stored invoice keeps auditor decisions."""
    generate(tmp_path, practice=True)
    expected = json.loads((tmp_path / "expected.json").read_text(encoding="utf-8"))
    fixtures = {"invoice": PRACTICE_INVOICE, "bank_statement": PRACTICE_STATEMENT}
    calls = []

    def extract(upload):
        """Check exact CLI fixture bytes at the real extraction boundary."""
        assert upload.source == (tmp_path / upload.filename).read_bytes()
        calls.append(upload.document_type)
        return _result(fixtures[upload.document_type])

    class PartialStore(MemoryStore):
        """Simulate one unconfirmed statement insert."""

        failed = False

        def save_document(self, upload, document):
            """Drop the first statement write while accepting invoice writes."""
            if upload.document_type == "bank_statement" and not self.failed:
                self.failed = True
                return
            super().save_document(upload, document)

    store = PartialStore()
    app = FastAPI()
    install_workbench_intake(app, service=IntakeService(store, extract))
    with _local_client(app) as client:
        _expect_error(client.post(PRACTICE_DEMO, headers={"Origin": "http://127.0.0.1:5173"}), 503)
        [invoice] = client.get(DOCUMENTS).json()["documents"]
        assert invoice["document_type"] == "invoice"
        assert calls == ["invoice", "bank_statement"]
        invoice_url = f"{DOCUMENTS}/{invoice['document_id']}"

        response = client.post(f"{invoice_url}/reviews", json={
            "decision": "approved",
            "reviewer": "Practice auditor",
            "note": "Checked the invoice total against the source.",
            "expected_review_id": None,
        })
        assert response.status_code == 200, response.text
        saved_review = response.json()["review"]

        completed = client.post(PRACTICE_DEMO)
        assert completed.status_code == 200, completed.text
        assert set(completed.json()) == {"documents"}
        invoice, statement = completed.json()["documents"]
        assert invoice["document_type"] == "invoice"
        assert invoice["review"] == saved_review
        assert statement["document_type"] == "bank_statement"
        assert statement["review"] is None
        assert calls == ["invoice", "bank_statement", "bank_statement"]
        assert client.post(PRACTICE_DEMO).json() == completed.json()

        for summary in (invoice, statement):
            assert set(summary) == SUMMARY_KEYS
            document_url = f"{DOCUMENTS}/{summary['document_id']}"
            document = client.get(document_url).json()
            fixture = expected[summary["filename"]]
            assert {key: document[key] for key in fixture} == fixture
            source = (tmp_path / summary["filename"]).read_bytes()
            assert client.get(f"{document_url}/source").content == source
            duplicate = _upload(client, source, document_type=summary["document_type"], filename=summary["filename"])
            assert duplicate.status_code == 200
            assert duplicate.json() == document

    assert len(store.review_events) == 1
    assert calls == ["invoice", "bank_statement", "bank_statement"]


@pytest.mark.parametrize("missing", [PROJECT_ROOT_ENV, DATABASE_ENV])
def test_disabled_workbench_intake_is_scoped_and_requires_loopback(monkeypatch, missing):
    """Intake requires both opt-ins and guards even its disabled routes from remote access."""
    monkeypatch.setenv(PROJECT_ROOT_ENV, "/unused")
    monkeypatch.setenv(DATABASE_ENV, "audit_intake_test")
    monkeypatch.delenv(missing)
    app = FastAPI()

    @app.get("/api/health")
    def health():
        """Keep the workbench health route reachable."""
        return {"status": "healthy"}

    @app.get("/api/fail")
    def fail():
        """Show that original error handling remains installed."""
        raise HTTPException(404, "missing")

    @app.exception_handler(HTTPException)
    async def core_error(_request, error):
        """Use a distinct normal API error contract."""
        return JSONResponse({"error": error.detail}, status_code=error.status_code)

    install_workbench_intake(app)
    with _local_client(app) as client:
        _expect_error(client.get(DOCUMENTS), 503)
        _expect_error(client.post(PRACTICE_DEMO), 503)
        _expect_error(client.get(DOCUMENTS, headers={"Host": "external.example"}), 403)
        _expect_error(client.post(PRACTICE_DEMO, headers={"Origin": "https://external.example"}), 403)
        _expect_error(client.post(PRACTICE_DEMO, headers={"Sec-Fetch-Mode": "cors"}), 403)
        assert client.get("/api/health").json() == {"status": "healthy"}
        assert client.get("/api/fail").json() == {"error": "missing"}

    with TestClient(app, base_url="http://localhost:8000", client=("192.0.2.10", 50000)) as client:
        _expect_error(client.get(DOCUMENTS), 403)
        _expect_error(client.post(PRACTICE_DEMO, headers={"Origin": "http://127.0.0.1:5173"}), 403)
        assert client.get("/api/health").json() == {"status": "healthy"}


def test_configured_workbench_intake_opens_named_database_lazily_and_closes(monkeypatch, tmp_path):
    """A failed ClickHouse schema open releases its client and a retry can initialize intake."""
    (tmp_path / ".env").touch()
    (tmp_path / ".gcloud").mkdir()
    (tmp_path / ".gcloud-sdk").mkdir()
    monkeypatch.setenv(PROJECT_ROOT_ENV, str(tmp_path))
    monkeypatch.setenv(DATABASE_ENV, "invalid;name")
    clients = []

    class FakeClient:
        """Record the statements issued by the real ClickHouse store."""

        def __init__(self, fail: bool):
            """Track the configuration and closure of one connection."""
            self.fail = fail
            self.statements = []
            self.closed = False

        def command(self, statement: str):
            """Record schema setup and fail the first attempt."""
            self.statements.append(statement)
            if self.fail:
                raise RuntimeError("private provider error")

        def query(self, statement: str):
            """Return an empty document queue."""
            self.statements.append(statement)
            return SimpleNamespace(result_rows=[])

        def close(self):
            """Release this connection."""
            self.closed = True

    def connect(project_root: Path) -> FakeClient:
        """Open a test client with the configured repository location."""
        assert project_root == tmp_path.resolve()
        client = FakeClient(fail=not clients)
        clients.append(client)
        return client

    monkeypatch.setattr(hydrogen_intake_app, "_clickhouse_client", connect)
    app = FastAPI()
    install_workbench_intake(app)
    with _local_client(app) as client:
        assert clients == []
        _expect_error(client.get(DOCUMENTS), 503)
        assert clients == []
        monkeypatch.setenv(DATABASE_ENV, "audit_intake_test")
        failed = client.get(DOCUMENTS)
        _expect_error(failed, 503)
        assert "private provider error" not in failed.text
        assert clients[0].closed
        assert client.get(DOCUMENTS).json() == {"documents": []}
        assert client.get(DOCUMENTS).json() == {"documents": []}
        assert len(clients) == 2
        assert not clients[1].closed
        assert all("`audit_intake_test`" in statement for statement in clients[1].statements)

    assert all(client.closed for client in clients)


def test_invoice_source_and_review_survive_app_recreation():
    """A review is append-only, retrievable with the original bytes, and retry-safe."""
    store = MemoryStore()
    calls = []

    def extract(upload):
        """Use the fixture facts while capturing exactly which uploads reach inference."""
        calls.append(upload)
        return _result(INVOICE)

    source = fixture_pdf("invoice")
    with _local_client(create_app(store, extract)) as client:
        response = _upload(client, source)
        assert response.status_code == 201, response.text
        document = response.json()
        assert set(document) == SUMMARY_KEYS | {"page_count", "fields", "transactions"}
        assert re.fullmatch(r"[0-9a-f]+", document["document_id"])
        assert document["filename"] == "invoice.pdf"
        assert document["document_type"] == "invoice"
        assert document["media_type"] == "application/pdf"
        assert document["page_count"] == 2
        assert document["model_version"] == MODEL
        assert document["review"] is None
        assert document["transactions"] == []
        fields = {field["key"]: field for field in document["fields"]}
        assert set(fields) == {field["key"] for field in INVOICE["fields"]}
        assert fields["total_minor"] == {
            "key": "total_minor", "value": 148140,
            "citation": {"page": 2, "text": "Total due: EUR 1481.40", "verification": "text_match"},
        }
        document_url = f"{DOCUMENTS}/{document['document_id']}"
        review_url = f"{document_url}/reviews"
        review_request = {"decision": "needs_evidence", "reviewer": "Fixture auditor",
                          "note": "Check the accounting totals.", "expected_review_id": None}
        first = client.post(review_url, json=review_request)
        assert first.status_code == 200, first.text
        first_review = first.json()["review"]
        assert set(first_review) == {"review_id", "decision", "reviewer", "note", "reviewed_at"}
        assert re.fullmatch(r"[0-9a-f]+", first_review["review_id"])
        assert first_review["decision"] == "needs_evidence"
        assert client.post(review_url, json=review_request).json() == first.json()
        _expect_error(client.post(review_url, json={**review_request, "note": "Different note."}), 409)
        approval = {**review_request, "decision": "approved", "note": "Checked page 2.",
                    "expected_review_id": first_review["review_id"]}
        last = client.post(review_url, json=approval)
        assert last.status_code == 200, last.text
        approved_document = last.json()
        assert approved_document["review"]["review_id"] != first_review["review_id"]
        assert approved_document["review"]["decision"] == "approved"
        assert approved_document["review"]["reviewer"] == "Fixture auditor"
        assert approved_document["review"]["note"] == "Checked page 2."
        _expect_error(client.post(review_url, json=review_request), 409)

    with _local_client(create_app(store, extract)) as restarted:
        duplicate = _upload(restarted, source)
        assert duplicate.status_code == 200, duplicate.text
        assert duplicate.json() == approved_document
        assert restarted.get(document_url).json() == approved_document
        assert restarted.get(DOCUMENTS).json() == {
            "documents": [{key: approved_document[key] for key in SUMMARY_KEYS}],
        }
        original = restarted.get(f"{document_url}/source")
        assert original.status_code == 200
        assert original.headers["Content-Type"] == "application/pdf"
        assert original.content == source

    assert len(calls) == 1
    assert [review["decision"] for _, review in store.review_events] == ["needs_evidence", "approved"]


def test_pdf_rejects_unlocated_citations():
    """Wrong-page, missing, and out-of-range evidence cannot become displayed facts."""
    extraction = _result(INVOICE)
    fields = {field["key"]: field for field in extraction["fields"]}
    fields["total_minor"]["citation"]["page"] = 1
    fields["tax_minor"]["citation"]["text"] = "Tax: EUR 999.99"
    fields["supplier_name"]["citation"]["page"] = 3
    fields["due_date"]["citation"] = None
    fields["due_date"]["value"] = None

    with _local_client(create_app(MemoryStore(), lambda _: extraction)) as client:
        response = _upload(client, fixture_pdf("invoice"))

    assert response.status_code == 201, response.text
    fields = {field["key"]: field for field in response.json()["fields"]}
    for key in ("total_minor", "tax_minor", "supplier_name", "due_date"):
        assert fields[key] == {"key": key, "value": None, "citation": None}
    assert fields["invoice_number"]["citation"]["verification"] == "text_match"


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="Poppler is needed to render the PNG fixture")
def test_raster_statement_citations_stay_in_visual_review(tmp_path: Path):
    """Raster facts and transactions carry one-based visual citations with no text attestation."""
    generate(tmp_path)
    expected = json.loads((tmp_path / "expected.json").read_text(encoding="utf-8"))["bank-statement.png"]
    source = (tmp_path / "bank-statement.png").read_bytes()
    with _local_client(create_app(MemoryStore(), lambda _: _result(BANK_STATEMENT))) as client:
        response = _upload(client, source, document_type="bank_statement", filename="bank-statement.png",
                           media_type="image/png")
        assert response.status_code == 201, response.text
        document = response.json()
        assert {key: document[key] for key in expected} == expected
        assert len(document["transactions"]) == 2
        original = client.get(f"{DOCUMENTS}/{document['document_id']}/source")
        assert original.status_code == 200
        assert original.headers["Content-Type"] == "image/png"
        assert original.content == source


@pytest.mark.parametrize(("fixture_name", "media_type", "status"), [
    ("invoice", "text/plain", 415),
    ("wrong_signature", "application/pdf", 415),
    ("truncated_pdf", "application/pdf", 415),
    ("unreadable_pdf", "application/pdf", 422),
    ("too_many_pages", "application/pdf", 422),
    ("too_large", "application/pdf", 413),
])
def test_invalid_upload_is_rejected_before_extraction(fixture_name: str, media_type: str, status: int):
    """Size, MIME, file structure and page limits are enforced ahead of any inference."""
    source = {
        "invoice": lambda: fixture_pdf("invoice"),
        "wrong_signature": lambda: b"Ordinary text, declared to be a PDF.",
        "truncated_pdf": lambda: b"%PDF-1.4\n",
        "unreadable_pdf": lambda: b"%PDF-1.4\n%%EOF\n",
        "too_many_pages": lambda: make_pdf([["Synthetic page"]] * 21),
        "too_large": lambda: b"%PDF-1.4\n".ljust(8 * 1024 * 1024 + 1),
    }[fixture_name]()
    calls = []

    def extract(upload):
        """Record accidental inference so the test detects misplaced validation."""
        calls.append(upload)
        return _result(INVOICE)

    with _local_client(create_app(MemoryStore(), extract)) as client:
        _expect_error(_upload(client, source, media_type=media_type), status)
        assert client.get(DOCUMENTS).json() == {"documents": []}
    assert calls == []


def test_retries_after_extraction_failure_can_still_save_a_document():
    """Timeouts and malformed extractions leave no receipt or dedup record."""
    valid = _result(INVOICE)
    malformed = {**valid, "fields": valid["fields"][:-1]}
    wrong_model = {**valid, "model_version": "unrecognized-model"}
    responses = iter([None, malformed, wrong_model, valid])

    def extract(_):
        """Return two invalid payloads after a simulated outage, then succeed."""
        response = next(responses)
        if response is None:
            raise RuntimeError("synthetic inference failure")
        return response

    source = fixture_pdf("invoice")
    with _local_client(create_app(MemoryStore(), extract)) as client:
        failed = _upload(client, source)
        _expect_error(failed, 503)
        assert "synthetic inference failure" not in failed.text
        assert client.get(DOCUMENTS).json() == {"documents": []}
        _expect_error(_upload(client, source), 502)
        assert client.get(DOCUMENTS).json() == {"documents": []}
        _expect_error(_upload(client, source), 502)
        assert client.get(DOCUMENTS).json() == {"documents": []}
        saved = _upload(client, source)
        assert saved.status_code == 201, saved.text
        assert [item["document_id"] for item in client.get(DOCUMENTS).json()["documents"]] == [
            saved.json()["document_id"],
        ]


@pytest.mark.parametrize(
    ("provider_statuses", "provider_model", "valid_fields", "status", "models", "delays"),
    [
        pytest.param([200], MODEL, True, 201, [MODEL], [], id="hydrogen"),
        pytest.param(
            [429, 503, 200], GEMINI_LAST_FALLBACK_MODEL, True, 201,
            [MODEL, MODEL, GEMINI_LAST_FALLBACK_MODEL], [1.5], id="flash-fallback",
        ),
        pytest.param(
            [503, 503, 503], None, True, 503,
            [MODEL, MODEL, GEMINI_LAST_FALLBACK_MODEL], [1.5], id="overload-exhausted",
        ),
        pytest.param([503, 403], None, True, 503, [MODEL, MODEL], [1.5], id="authorization-error"),
        pytest.param([None], None, True, 503, [MODEL], [], id="transport-timeout"),
        pytest.param([200], GEMINI_LAST_FALLBACK_MODEL, True, 502, [MODEL], [], id="wrong-on-primary"),
        pytest.param(
            [503, 503, 200], MODEL, True, 502,
            [MODEL, MODEL, GEMINI_LAST_FALLBACK_MODEL], [1.5], id="wrong-on-fallback",
        ),
        pytest.param([200], MODEL, False, 502, [MODEL], [], id="invalid-json"),
    ],
)
def test_visual_upload_uses_bounded_vertex_fallback(
    monkeypatch, provider_statuses, provider_model, valid_fields, status, models, delays,
):
    """Exercise the SDK's exact-model EU requests, fallback and persisted result through HTTP."""
    provider_fields = [
        {
            "row": 0,
            "key": field["key"],
            "value": str(field["value"]) if field["value"] is not None else None,
            "page": field["citation"]["page"] if field["citation"] else None,
            "source": field["citation"]["text"] if field["citation"] else None,
        }
        for field in INVOICE["fields"]
    ]
    statuses = iter(provider_statuses)
    requests = []
    recorded_delays = []

    def respond(request: httpx.Request) -> httpx.Response:
        """Record one Vertex request and provide the next synthetic response."""
        requests.append(request)
        code = next(statuses)
        if code is None:
            raise httpx.ReadTimeout("Synthetic response timeout", request=request)
        if code != 200:
            return httpx.Response(code, json={"error": {"code": code}})
        payload = {"fields": provider_fields} if valid_fields else {"fields": []}
        return httpx.Response(200, json={
            "modelVersion": provider_model,
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}], "role": "model"}}],
        })

    def create_client(_project_root: Path | None) -> genai.Client:
        """Use the standard EU Vertex request shape with a transport that never goes online."""
        return genai.Client(
            vertexai=True,
            project="audit-clue-offline",
            location="eu",
            credentials=Credentials(token="mock"),
            http_options=types.HttpOptions(
                api_version="v1",
                base_url="https://aiplatform.eu.rep.googleapis.com/",
                client_args={"transport": httpx.MockTransport(respond)},
            ),
        )

    monkeypatch.setattr(hydrogen_intake_extract, "create_workbench_vertex_client", create_client)
    monkeypatch.setattr(hydrogen_intake_extract, "time", SimpleNamespace(sleep=recorded_delays.append))
    extractor = hydrogen_intake_extract.HydrogenExtractor(None)
    with _local_client(create_app(MemoryStore(), extractor)) as client:
        uploaded = _upload(client, fixture_pdf("invoice"))
        if status == 201:
            assert uploaded.status_code == status, uploaded.text
            document = uploaded.json()
            assert document["model_version"] == provider_model
            assert document["fields"] == [
                {**field, "citation": {**field["citation"], "verification": "text_match"}}
                for field in INVOICE["fields"]
            ]
            assert client.get(f"{DOCUMENTS}/{document['document_id']}").json() == document
            assert _upload(client, fixture_pdf("invoice")).status_code == 200
        else:
            _expect_error(uploaded, status)
            assert client.get(DOCUMENTS).json() == {"documents": []}

    assert recorded_delays == delays
    assert len(requests) == len(models)
    for request, model in zip(requests, models, strict=True):
        assert request.url.host == "aiplatform.eu.rep.googleapis.com"
        assert request.url.path == f"/v1/projects/audit-clue-offline/locations/eu/publishers/google/models/{model}:generateContent"
        assert request.headers["X-Server-Timeout"] == "30"
        config = json.loads(request.content)["generationConfig"]
        assert config["responseMimeType"] == "application/json"
        expected_thinking = (
            types.ThinkingConfig(thinking_level="LOW") if model == MODEL
            else types.ThinkingConfig(thinking_budget=0)
        )
        assert types.ThinkingConfig.model_validate(config["thinkingConfig"]) == expected_thinking


@pytest.mark.parametrize(
    ("count", "status"),
    [(MAX_TRANSACTIONS, 422), (MAX_TRANSACTIONS + 1, 502)],
)
def test_capped_statement_extraction_is_not_saved(count: int, status: int):
    """A statement that may have been cut off cannot create a receipt."""
    extraction = _result(BANK_STATEMENT)
    extraction["transactions"] = [extraction["transactions"][0]] * count
    with _local_client(create_app(MemoryStore(), lambda _: extraction)) as client:
        response = _upload(client, fixture_pdf("bank_statement"), document_type="bank_statement",
                           filename="bank-statement.pdf")
        _expect_error(response, status)
        if count == MAX_TRANSACTIONS:
            assert "Split this bank statement" in response.json()["detail"]
        assert client.get(DOCUMENTS).json() == {"documents": []}
