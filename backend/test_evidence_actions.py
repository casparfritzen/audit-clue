"""Evidence library actions on held documents and released records, with zero live network calls.

Overview:
    Held documents live in a `tmp_path` PBC cache and released records in a `tmp_path` raw
    dataset. The intake service uses in-memory storage and an injected extractor, so New version
    runs the real upload validation and citation checks without Vertex or ClickHouse.

Use cases:
    - `PYTHONPATH=. .venv/bin/python -m pytest backend/test_evidence_actions.py -q`
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import config, evidence_actions, main
from evals.generate_intake_fixtures import INVOICE, fixture_pdf
from evals.hydrogen_intake_app import IntakeService
from evals.hydrogen_intake_validation import MAX_SOURCE_BYTES

ROOT = "/api/datasets/final/evidence"
HELD_PDF = "DOC-PDF-1"
HELD_CSV = "DOC-CSV-1"
HELD_TEXT_ONLY = "DOC-TEXT-1"
RECORD_PATH = "disclosures/all.csv"
RECORD_ID = hashlib.sha256(RECORD_PATH.encode()).hexdigest()[:24]
LEDGER_ID = hashlib.sha256(b"ledger.csv.gz").hexdigest()[:24]


class MemoryIntakeStore:
    """The intake store operations used by `IntakeService.ingest` and the source route."""

    def __init__(self) -> None:
        """Start empty."""
        self.documents: dict[str, dict] = {}
        self.sources: dict[str, tuple[bytes, str]] = {}

    def get_document(self, document_id: str) -> dict | None:
        """Return a copy of one stored document."""
        return deepcopy(self.documents.get(document_id))

    def get_source(self, document_id: str) -> tuple[bytes, str] | None:
        """Return the stored bytes and media type."""
        return self.sources.get(document_id)

    def save_document(self, upload: Any, document: dict) -> None:
        """Keep the extraction and original bytes."""
        self.documents[upload.document_id] = deepcopy(document)
        self.sources[upload.document_id] = (upload.source, upload.media_type)


class MemoryEvents:
    """Append-only event list standing in for the ClickHouse `evidence_events` table."""

    def __init__(self, *, ready: bool = True) -> None:
        """Start empty; `ready=False` mimics a hosted database without the table."""
        self.rows: list[dict] = []
        self.is_ready = ready

    def ready(self) -> None:
        """Raise like a missing table."""
        if not self.is_ready:
            raise RuntimeError("missing table")

    def list_events(self, dataset: str) -> list[dict]:
        """Rows of one dataset in insertion order."""
        return [deepcopy(row) for row in self.rows if row["dataset"] == dataset]

    def append_event(self, event: dict) -> None:
        """Store one row."""
        self.rows.append(deepcopy(event))


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on any real outbound HTTP request."""

    def _blocked(self: Any, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Live network call attempted: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)


@pytest.fixture()
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Final PBC cache with three held documents and a Final release on disk."""
    cache = tmp_path / "pbc_cache"
    documents = cache / "final" / "documents"
    documents.mkdir(parents=True)
    held = {
        HELD_PDF: ({"filename": "invoice.pdf", "content_type": "application/pdf", "transaction_id": "GJ-1"}, fixture_pdf("invoice")),
        HELD_CSV: ({"filename": "history.csv", "content_type": "text/csv", "transaction_id": "GJ-2"},
                   b"Record,Change history\nVendor,V-1\n\nField,Before,After\nIBAN,DE1,DE2\nName,A,B\n"),
        HELD_TEXT_ONLY: ({"filename": "memo.html", "content_type": "text/html", "extracted_text": "Approved by C. Northwood"}, None),
    }
    for doc_id, (meta, data) in held.items():
        (documents / f"{doc_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        if data is not None:
            (documents / f"{doc_id}.bin").write_bytes(data)
    raw = tmp_path / "raw"
    records = raw / "final" / "records" / "disclosures"
    records.mkdir(parents=True)
    (records / "all.csv").write_text("employee_id,disclosed_on\nE-1,2025-01-02\nE-2,2025-02-03\n", encoding="utf-8")
    with gzip.open(raw / "final" / "ledger.csv.gz", "wt", encoding="utf-8") as ledger_file:
        ledger_file.write("Entry number,Amount\nGJ-1,10\nGJ-2,20\nGJ-3,30\n")
    monkeypatch.setattr(config, "PBC_CACHE_ROOT", cache)
    monkeypatch.setattr(config, "RAW_DATA_DIR", raw)
    evidence_actions._release_index.clear()
    yield tmp_path
    evidence_actions._release_index.clear()


@pytest.fixture()
def events() -> MemoryEvents:
    """Fresh event storage."""
    return MemoryEvents()


@pytest.fixture()
def intake(events: MemoryEvents) -> Iterator[IntakeService]:
    """The real intake service with in-memory storage and an injected Hydrogen result."""
    calls: list[str] = []

    def extract(upload: Any) -> dict:
        """Return the fixture's model output for the invoice PDF."""
        calls.append(upload.document_id)
        return {"model_version": "gemini-4-hydrogen", "fields": deepcopy(INVOICE["fields"]),
                "transactions": deepcopy(INVOICE["transactions"])}

    service = IntakeService(MemoryIntakeStore(), extract, events=events)
    service.extract_calls = calls  # type: ignore[attr-defined]
    # MonkeyPatch.undo deletes Starlette State attributes, so restore the installed factory by hand.
    installed = main.app.state.intake_service
    main.app.state.intake_service = lambda: service
    yield service
    main.app.state.intake_service = installed


@pytest.fixture()
def client(stored: Path) -> TestClient:
    """In-process client without the lifespan warm-up."""
    return TestClient(main.app)


def _upload(client: TestClient, subject: str, data: bytes, *, filename: str = "invoice-v2.pdf",
            media_type: str = "application/pdf", document_type: str = "invoice", **headers: str) -> httpx.Response:
    """Send a replacement through the New version route."""
    return client.post(f"{ROOT}/{subject}/versions", params={"document_type": document_type, "filename": filename},
                       headers={"Content-Type": media_type, **headers}, content=data)


def test_reextract_held_pdf_and_csv_records_history(client: TestClient, intake: IntakeService, events: MemoryEvents, stored: Path) -> None:
    """Re-extract parses the cached bytes again, re-renders PDF pages and appends an event."""
    pdf = client.post(f"{ROOT}/held/{HELD_PDF}/re-extract", json={})
    assert pdf.status_code == 200, pdf.text
    event = pdf.json()["event"]
    assert event["action"] == "re_extracted" and event["subject"] == {"kind": "held", "id": HELD_PDF}
    assert event["parser"] == "pypdf text layer · pdfium raster" and event["model"] is None
    labels = {field["label"]: field["value"] for field in event["fields"]}
    assert labels["Pages"] == "2" and labels["Rendered pages"] in {"0", "2"} and labels["Text layer"].endswith("characters")
    assert event["source_sha256"] == hashlib.sha256(fixture_pdf("invoice")).hexdigest()

    table = client.post(f"{ROOT}/held/{HELD_CSV}/re-extract", json={}).json()["event"]
    assert table["parser"] == "CSV reader"
    assert {"label": "Columns", "value": "Field, Before, After"} in table["fields"]
    assert {"label": "Rows", "value": "2"} in table["fields"]
    assert {"label": "Record", "value": "Change history"} in table["fields"]

    history = client.get(f"{ROOT}/history").json()["events"]
    assert [item["event_id"] for item in history] == [event["event_id"], table["event_id"]]
    assert client.get("/api/datasets/practice/evidence/history").json() == {"events": []}
    assert intake.extract_calls == []  # type: ignore[attr-defined]


def test_reextract_released_record_and_streamed_ledger(client: TestClient, intake: IntakeService) -> None:
    """Released records resolve by manifest ID only; the gzip ledger is streamed."""
    record = client.post(f"{ROOT}/released/{RECORD_ID}/re-extract", json={}).json()["event"]
    assert record["parser"] == "CSV reader"
    assert {"label": "Rows", "value": "2"} in record["fields"]
    ledger_event = client.post(f"{ROOT}/released/{LEDGER_ID}/re-extract", json={}).json()["event"]
    assert ledger_event["parser"] == "CSV reader (gzip stream)"
    assert {"label": "Rows", "value": "3"} in ledger_event["fields"]
    assert client.post(f"{ROOT}/released/{'0' * 24}/re-extract", json={}).status_code == 404
    assert client.post(f"{ROOT}/released/..%2Fsecrets/re-extract", json={}).status_code in {400, 404}
    assert client.post(f"{ROOT}/released/{RECORD_PATH}/re-extract", json={}).status_code == 404
    assert client.post(f"{ROOT}/other/{RECORD_ID}/re-extract", json={}).status_code == 404


def test_reextract_reports_missing_bytes_and_unready_history(client: TestClient, intake: IntakeService, events: MemoryEvents) -> None:
    """No fake success: missing bytes are 404 and an uninitialized event table is 503."""
    missing = client.post(f"{ROOT}/held/{HELD_TEXT_ONLY}/re-extract", json={})
    assert missing.status_code == 404 and missing.json()["error"] == "document_bytes_missing"
    events.is_ready = False
    unready = client.post(f"{ROOT}/held/{HELD_CSV}/re-extract", json={})
    assert unready.status_code == 503 and unready.json()["error"] == "evidence_history_unavailable"
    assert events.rows == []


def test_cross_origin_write_is_refused(client: TestClient, intake: IntakeService) -> None:
    """A browser on another site cannot trigger actions."""
    response = client.post(f"{ROOT}/held/{HELD_CSV}/re-extract", json={}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    local = client.post(f"{ROOT}/held/{HELD_CSV}/re-extract", json={}, headers={"Origin": "http://localhost:5173"})
    assert local.status_code == 200


def test_new_version_runs_intake_and_links_original(client: TestClient, intake: IntakeService, events: MemoryEvents, stored: Path) -> None:
    """A replacement is extracted by intake, stored, linked, and downloadable; the original is untouched."""
    original = (stored / "pbc_cache/final/documents" / f"{HELD_PDF}.bin").read_bytes()
    source = fixture_pdf("invoice")
    response = _upload(client, f"held/{HELD_PDF}", source)
    assert response.status_code == 201, response.text
    event = response.json()["event"]
    assert event["action"] == "new_version" and event["parser"] == "Hydrogen intake"
    assert event["model"] == "gemini-4-hydrogen"
    version = event["version"]
    assert version["filename"] == "invoice-v2.pdf" and version["document_type"] == "invoice"
    assert any(field["label"] == "invoice_number" for field in event["fields"])
    assert intake.store.get_document(version["document_id"]) is not None
    assert (stored / "pbc_cache/final/documents" / f"{HELD_PDF}.bin").read_bytes() == original

    download = client.get(f"{ROOT}/versions/{version['document_id']}/source")
    assert download.status_code == 200 and download.content == source
    assert download.headers["content-disposition"] == 'attachment; filename="invoice-v2.pdf"'
    assert download.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"{ROOT}/versions/{'a' * 64}/source").status_code == 404
    assert client.get(f"/api/datasets/practice/evidence/versions/{version['document_id']}/source").status_code == 404

    released = _upload(client, f"released/{RECORD_ID}", source)
    assert released.status_code == 201
    assert [row["action"] for row in events.rows] == ["new_version", "new_version"]
    assert intake.extract_calls == [version["document_id"]]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("kwargs", "status"),
    [
        ({"filename": "../escape.pdf"}, 400),
        ({"filename": "invoice.exe", "media_type": "application/x-msdownload"}, 415),
        ({"filename": "invoice.png"}, 415),
        ({"document_type": "contract"}, 400),
    ],
)
def test_new_version_rejects_bad_metadata(client: TestClient, intake: IntakeService, events: MemoryEvents,
                                          kwargs: dict[str, str], status: int) -> None:
    """Filename, type and extension are validated before any bytes are read or extracted."""
    response = _upload(client, f"held/{HELD_PDF}", fixture_pdf("invoice"), **kwargs)
    assert response.status_code == status, response.text
    assert events.rows == []


def test_new_version_size_and_subject_limits(client: TestClient, intake: IntakeService, events: MemoryEvents) -> None:
    """Oversize bodies, spoofed bytes and unknown originals are refused without an event."""
    oversized = _upload(client, f"held/{HELD_PDF}", b"%PDF-" + b"x" * MAX_SOURCE_BYTES)
    assert oversized.status_code == 413
    spoofed = _upload(client, f"held/{HELD_PDF}", b"MZ not a pdf")
    assert spoofed.status_code in {400, 415, 422}
    unknown = _upload(client, "held/DOC-NOPE", fixture_pdf("invoice"))
    assert unknown.status_code == 404
    assert events.rows == []


def test_held_download_serves_original_or_labelled_text(client: TestClient) -> None:
    """Download needs no intake: original bytes first, else the stored extracted text, labelled."""
    original = client.get(f"{ROOT}/held/{HELD_PDF}/download")
    assert original.status_code == 200
    assert original.headers["x-evidence-representation"] == "original"
    assert original.headers["content-type"] == "application/octet-stream"
    assert original.headers["content-disposition"] == 'attachment; filename="invoice.pdf"'
    assert original.content == fixture_pdf("invoice")
    text = client.get(f"{ROOT}/held/{HELD_TEXT_ONLY}/download")
    assert text.headers["x-evidence-representation"] == "extracted-text"
    assert text.headers["content-disposition"] == 'attachment; filename="memo.extracted.txt"'
    assert text.text == "Approved by C. Northwood"
    assert client.get(f"{ROOT}/held/DOC-NOPE/download").status_code == 404
    assert client.get(f"{ROOT}/held/..%2F..%2Fx/download").status_code in {400, 404}
