"""Contract tests for the FastAPI backend (CONTRACT.md section 4) with zero live network calls.

Overview:
    Leads come from the real tracked Practice ledger (the zero-PBC scan runs once and caches
    `raw_data/practice_leads.json`). Everything that would touch Cortea, Vonage or Gemini is
    isolated: the PBC cache lives in `tmp_path`, credentials are blanked, live Gemini is off,
    a fake `CorteaClient` stands in where a test needs Cortea answers, and an autouse guard
    fails the test on any real outbound HTTP request.

Use cases:
    - `PYTHONPATH=. .venv/bin/python -m pytest backend/test_api.py -q`
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import accuse, config, cortea, leads, ledger, main
from backend.security import sanitize_error_message
from forensics.tests.ch_ledger import requires_clickhouse

APP_ROOT = Path(__file__).resolve().parent.parent


def _practice_entry() -> str:
    """Resolve the known Practice line when the organizer ledger is installed."""
    ledger = APP_ROOT / "raw_data" / "practice" / "ledger.csv.gz"
    if not ledger.exists():
        return "fixture-entry"
    with gzip.open(ledger, "rt", encoding="utf-8-sig") as stream:
        rows = csv.reader(stream)
        header = next(row for row in rows if "Line ID" in row and "Entry number" in row)
        line_index = header.index("Line ID")
        return next(
            (row[header.index("Entry number")] for row in rows
             if len(row) > line_index and row[line_index] == "JEL-00079921"),
            "fixture-entry",
        )


NORTHWOOD_ENTRY = _practice_entry()
DELETED_FIELDS = {"risk_score", "evoi_score", "prosecutor_confidence", "defense_benign_score", "verdict", "bbox", "html_preview", "sandbox_code", "primary_person"}
GOOD_REASONING = (
    "Held change history entry_change_history-33450.csv shows Callum E. Northwood changed the "
    "supplier remittance account to ACCT-785719231206 before invoice IN846823 was paid."
)


# --------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on any real outbound HTTP request (TestClient uses its own in-process transport)."""

    def _blocked(self: Any, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Live network call attempted: {request.method} {request.url.host}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked)


@pytest.fixture()
def cache_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated PBC cache, blank credentials, live Gemini off, fresh singletons."""
    root = tmp_path / "pbc_cache"
    root.mkdir()
    monkeypatch.setattr(config, "PBC_CACHE_ROOT", root)
    for name in ("CORTEA_API_TOKEN", "VONAGE_API_KEY", "VONAGE_API_SECRET", "VONAGE_TO_NUMBER"):
        monkeypatch.setenv(name, "")
    for name in ("OPERATOR_PASSPHRASE", "ALLOW_MAIN_CASE_PBC", "ALLOW_SUBMIT_ACCUSATION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("READING_LIVE_GEMINI", "false")
    cortea.reset()
    accuse.reset()
    yield root
    cortea.reset()
    accuse.reset()


@pytest.fixture()
def client(cache_root: Path) -> TestClient:
    """In-process client without the lifespan warm-up thread."""
    return TestClient(main.app)


def _lead_with_entry(client: TestClient, entry: str) -> dict[str, Any]:
    """`LeadDetail` of the lead whose entries include `entry`."""
    bundle = leads.get_bundle("practice")
    record = next(r for r in bundle.by_id.values() if entry in r.entries)
    return client.get(f"/api/datasets/practice/leads/{record.lead_id}").json()


def seed_entry(root: Path, dataset: str, entry: str, docs: list[tuple[str, str, str, bytes]], status: str = "ready") -> None:
    """Write cache files exactly as `CorteaClient` does for one pulled Entry number."""
    entries_dir = root / dataset / "entries"
    documents_dir = root / dataset / "documents"
    entries_dir.mkdir(parents=True, exist_ok=True)
    documents_dir.mkdir(parents=True, exist_ok=True)
    doc_rows = []
    for doc_id, filename, content_type, data in docs:
        meta = {
            "document_id": doc_id,
            "filename": filename,
            "content_type": content_type,
            "mime_type": content_type,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "transaction_id": entry,
            "transaction_ids": [entry],
        }
        (documents_dir / f"{doc_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (documents_dir / f"{doc_id}.bin").write_bytes(data)
        doc_rows.append({**meta, "transaction_id": entry})
    record = {
        "dataset": dataset,
        "transaction_id": entry,
        "status": status,
        "scope_transaction_ids": [entry],
        "documents": doc_rows,
        "unavailable": [],
    }
    (entries_dir / f"{entry}.json").write_text(json.dumps(record), encoding="utf-8")


CHANGE_HISTORY_CSV = (
    "Document,Entry change history\n"
    f"Entry number,{NORTHWOOD_ENTRY}\n"
    "\n"
    "Changed at,Changed by,Record,Field,Old value,New value\n"
    "2025-10-20 16:42,Callum E. Northwood (p-00019),Supplier Vexford Security LLC,Remittance account,ACCT-330918847720,ACCT-785719231206\n"
).encode()
CORRESPONDENCE_HTML = (
    b"<html><head><style>body{color:red}</style><script>alert('x')</script></head><body>"
    b"<svg onload=\"alert(1)\"><text>svgtext</text></svg>"
    b"<p onclick=\"steal()\">Please process the reissued invoice IN846823 today.</p>"
    b"<table><tr><th>From</th><td>Callum E. Northwood (p-00019)</td></tr></table>"
    b"<iframe src=\"javascript:alert(1)\">frame</iframe></body></html>"
)


class FakeCortea:
    """Stand-in `CorteaClient`: records calls, writes cache files like the real client."""

    def __init__(self, root: Path, dataset: str = "practice") -> None:
        """Bind to the isolated cache."""
        self.root = root
        self.dataset = dataset
        self.calls: list[tuple[str, Any]] = []
        self.pbc_error: Exception | None = None
        self.submit_answers: list[Any] = []
        self.claims: list[dict[str, Any]] = []

    def get_usage(self) -> dict[str, Any]:
        """Live meter."""
        self.calls.append(("usage", None))
        return {"metered_units": 7, "transaction_units": 7, "requests": 5}

    def list_accusations(self) -> list[dict[str, Any]]:
        """Standing claims."""
        self.calls.append(("accusations", None))
        return list(self.claims)

    def request_pbc(self, transaction_ids: list[str], confirm_live: bool = False) -> dict[str, Any]:
        """Metered pull: one CSV for the entry, 1 unit."""
        self.calls.append(("pbc", list(transaction_ids)))
        if self.pbc_error is not None:
            raise self.pbc_error
        entry = transaction_ids[0]
        seed_entry(self.root, self.dataset, entry, [(f"DOC-{entry}", "entry_change_history.csv", "text/csv", CHANGE_HISTORY_CSV)])
        return {"documents": [{"document_id": f"DOC-{entry}"}], "unavailable": [], "usage": {"metered_units": 8}, "metered_units_spent": 1}

    def get_document(self, document_id: str) -> dict[str, Any]:
        """Bytes already cached by `request_pbc`."""
        self.calls.append(("document", document_id))
        return {}

    def submit_accusation(self, payload: dict[str, Any], confirm_submit: bool = False) -> dict[str, Any]:
        """Return queued answers; an Exception instance is raised."""
        self.calls.append(("accuse", payload["employee_id"]))
        answer = self.submit_answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self) -> None:
        """Nothing to close."""


@pytest.fixture()
def fake_cortea(cache_root: Path, monkeypatch: pytest.MonkeyPatch) -> FakeCortea:
    """Fake Cortea with a (non-real) token configured."""
    fake = FakeCortea(cache_root)
    monkeypatch.setattr(cortea, "get_client", lambda dataset: fake)
    monkeypatch.setenv("CORTEA_API_TOKEN", "test-token-not-real")
    return fake


# ------------------------------------------------------------------ 4.1 + hardening


def test_health_shape_locks_cors_headers_and_docs_off(client: TestClient) -> None:
    res = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"engine", "gemini", "cortea", "locks", "datasets"}
    assert body["engine"]["name"] == "clickhouse" and body["engine"]["location"] == "unknown"
    assert body["locks"] == {"final_pbc": True, "final_accuse": True}
    assert body["cortea"] == {"token_expires_at": None}
    assert body["datasets"] == ["practice"]
    assert res.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in res.headers["content-security-policy"]
    evil = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in evil.headers
    assert client.get("/api/docs").status_code == 404
    assert client.get("/api/openapi.json").status_code == 404


def test_locks_follow_env(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    assert client.get("/api/health").json()["locks"] == {"final_pbc": False, "final_accuse": True}


def test_token_expiry_reads_exp_only(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import base64

    payload = base64.urlsafe_b64encode(json.dumps({"exp": 1_800_000_000}).encode()).decode().rstrip("=")
    monkeypatch.setenv("CORTEA_API_TOKEN", f"aaaa.{payload}.bbbb")
    body = client.get("/api/health").json()
    assert body["cortea"]["token_expires_at"].startswith("2027-01-15")
    assert payload not in json.dumps(body)


def test_deleted_endpoints_are_gone(client: TestClient) -> None:
    assert client.get("/api/datasets/practice/graph").status_code in (404, 405)
    assert client.post("/api/datasets/practice/copilot", json={"question": "x"}).status_code in (404, 405)
    assert client.post("/api/datasets/practice/demo-mode", json={"enabled": True}).status_code in (404, 405)


def test_invalid_dataset_and_path_traversal_rejected(client: TestClient) -> None:
    assert client.get("/api/datasets/unknown/overview").status_code == 400
    assert client.get("/api/datasets/practice/leads/..secret").status_code == 400
    assert client.get("/api/datasets/practice/pbc/documents/..%5C.env").status_code == 400
    assert client.get("/api/datasets/practice/pbc/documents/bad$id").status_code == 400
    assert client.get("/api/datasets/practice/pbc/documents/..%2F..%2F.env").status_code in (400, 404)
    assert client.get("/api/datasets/practice/pbc/documents/..%2F..%2F.env/image/1").status_code in (400, 404)
    assert client.get("/api/datasets/practice/entries/GJ'%20OR%201=1").status_code == 400


def test_request_body_limit(client: TestClient) -> None:
    url = "/api/datasets/practice/pbc/request"
    large = b"{" + b" " * (config.MAX_REQUEST_BODY_BYTES + 10) + b"}"
    assert client.post(url, content=large).status_code == 413
    assert client.post(url, content=iter((large[:600_000], large[600_000:]))).status_code == 413


def test_error_messages_are_redacted() -> None:
    raw = "Bearer abc.def-123 api_key=AIza" + "x" * 30 + " at /Users/someone/secret/.env"
    cleaned = sanitize_error_message(raw)
    assert "abc.def" not in cleaned and "AIza" not in cleaned and "/Users/" not in cleaned


# -------------------------------------------------------------- 4.2 - 4.5 reads


@requires_clickhouse
def test_overview_without_cortea_is_null_not_invented(client: TestClient) -> None:
    body = client.get("/api/datasets/practice/overview").json()
    assert body["dataset"] == "practice"
    assert body["ledger_rows"] == 107_930 and body["unique_entries"] == 45_165
    assert body["usage"] is None and body["usage_fetched_at"] is None
    assert body["claims"] is None and body["claims_fetched_at"] is None
    assert client.get("/api/datasets/final/overview").json()["error"] == "dataset_not_loaded"


@requires_clickhouse
def test_overview_with_cortea_uses_live_meter(client: TestClient, fake_cortea: FakeCortea) -> None:
    fake_cortea.claims = [{"accusation_id": "a1", "name": "X Y", "employee_id": "1", "transaction_ids": ["GJ-1"], "correct": None, "inserted_at": "2026-11-28T10:00:00Z"}]
    body = client.get("/api/datasets/practice/overview").json()
    assert body["usage"]["metered_units"] == 7 and body["usage_fetched_at"]
    assert body["claims"][0]["status"] == "recorded" and body["claims"][0]["submitted_at"] == "2026-11-28T10:00:00Z"


@requires_clickhouse
def test_leads_non_empty_stable_ids_and_no_deleted_fields(client: TestClient) -> None:
    res = client.get("/api/datasets/practice/leads")
    assert res.status_code == 200
    body = res.json()
    assert len(body["leads"]) > 10 and len(body["lookalikes"]) > 0
    ids = [lead["lead_id"] for lead in body["leads"] + body["lookalikes"]]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"L-[0-9a-f]{8}", i) for i in ids)
    assert not DELETED_FIELDS.intersection(re.findall(r'"([a-z_]+)":', res.text))
    first = body["leads"][0]
    assert first["named_actor"] is None and first["state"] == "no_docs"
    assert all(a["ledger_role"] in {"preparer", "approver"} for a in first["ledger_actors"])
    assert {lead["state"] for lead in body["lookalikes"]} == {"lookalike"}
    leads.reset()
    assert [lead["lead_id"] for lead in client.get("/api/datasets/practice/leads").json()["leads"]] == [i for i in ids[: len(body["leads"])]]
    assert client.get("/api/datasets/final/leads").status_code == 404


@requires_clickhouse
def test_lead_detail_and_entry_lookup(client: TestClient) -> None:
    detail = _lead_with_entry(client, NORTHWOOD_ENTRY)
    assert len(detail["entries"]) == detail["entry_count"]
    row = next(e for e in detail["entries"] if e["entry_number"] == NORTHWOOD_ENTRY)
    assert row["pull"] == "not_pulled" and row["preparer"] == "Mei P. Hartson" and row["amount"] == pytest.approx(31014.83)
    assert detail["documents"] == [] and detail["reading"] is None and detail["claims"] == []
    assert client.get("/api/datasets/practice/leads/L-00000000").json()["error"] == "lead_not_found"

    entry = client.get(f"/api/datasets/practice/entries/{NORTHWOOD_ENTRY}").json()
    assert len(entry["columns"]) == 18 and len(entry["rows"]) == 2
    assert {r["Line ID"] for r in entry["rows"]} == {"JEL-00079921", "JEL-00079922"}
    assert client.get("/api/datasets/practice/entries/GJ-2099-0000001").json()["error"] == "entry_not_found"
    assert client.get("/api/datasets/practice/entries/JEL-00079921").status_code == 422


@pytest.mark.parametrize(("failure", "warning"), [
    ("unconfigured", "CLICKHOUSE_HOST is not configured"),
    ("empty", "dataset is empty in ClickHouse"),
    ("timeout", "ClickHouse failed (TimeoutError, connect timeout 15s)"),
])
@requires_clickhouse
def test_clickhouse_fallback_is_logged(client, monkeypatch, caplog, failure, warning) -> None:
    """Cold connect gets 15 seconds and every drill-down fallback identifies its cause."""
    from evals import clickhouse_ingest
    from forensics.sql_engine import get_ledger_connection

    # Open the case-database session first; the mock below stands in for the shared-table client only.
    get_ledger_connection("practice")
    monkeypatch.setattr(ledger, "_ch_client", None)
    connect = Mock()
    monkeypatch.setattr(clickhouse_ingest, "get_clickhouse_client", connect)
    if failure == "unconfigured":
        monkeypatch.delenv("CLICKHOUSE_HOST", raising=False)
    else:
        monkeypatch.setenv("CLICKHOUSE_HOST", "localhost")
        if failure == "timeout":
            connect.side_effect = TimeoutError
        else:
            connect.return_value.query.return_value = SimpleNamespace(result_rows=[(0,)])

    response = client.get(f"/api/datasets/practice/entries/{NORTHWOOD_ENTRY}")
    assert response.status_code == 200
    assert len(response.json()["rows"]) == 2
    if failure == "unconfigured":
        connect.assert_not_called()
    else:
        connect.assert_called_once_with(connect_timeout=15, send_receive_timeout=config.CLICKHOUSE_QUERY_TIMEOUT_S)
    assert f"Case database fallback for practice ledger: {warning}" in caplog.text


# ------------------------------------------------------------------------ 4.6 PBC


@requires_clickhouse
def test_pbc_rejects_foreign_entry_and_deleted_fields(client: TestClient) -> None:
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    url = "/api/datasets/practice/pbc/request"
    assert client.post(url, json={"lead_id": lead["lead_id"], "transaction_id": "GJ-2095-0000001"}).json()["error"] == "entry_not_in_lead"
    extra = client.post(url, json={"lead_id": lead["lead_id"], "transaction_id": NORTHWOOD_ENTRY, "confirm_live": True})
    assert extra.status_code == 422 and extra.json()["errors"][0]["field"] == "confirm_live"


@requires_clickhouse
def test_pbc_without_token_is_pre_dispatch(client: TestClient) -> None:
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    res = client.post("/api/datasets/practice/pbc/request", json={"lead_id": lead["lead_id"], "transaction_id": NORTHWOOD_ENTRY})
    assert res.status_code == 503 and res.json()["error"] == "pre_dispatch_error"


@requires_clickhouse
def test_pbc_cache_hit_replays_free(client: TestClient, cache_root: Path) -> None:
    seed_entry(cache_root, "practice", NORTHWOOD_ENTRY, [("DOC-CH-1", "entry_change_history-33450.csv", "text/csv", CHANGE_HISTORY_CSV)])
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    body = client.post("/api/datasets/practice/pbc/request", json={"lead_id": lead["lead_id"], "transaction_id": NORTHWOOD_ENTRY}).json()
    assert body["outcome"] == "cached" and body["units_charged"] == 0
    assert [d["document_id"] for d in body["documents"]] == ["DOC-CH-1"]
    assert body["documents"][0]["sha256"] == hashlib.sha256(CHANGE_HISTORY_CSV).hexdigest()
    assert body["usage"] is None
    held_row = next(e for e in body["lead"]["entries"] if e["entry_number"] == NORTHWOOD_ENTRY)
    assert held_row["pull"] == "held" and held_row["document_ids"] == ["DOC-CH-1"]
    assert body["lead"]["state"] == "docs_held" and body["lead"]["held_entry_count"] == 1


@requires_clickhouse
def test_pbc_live_pull_uses_cortea_units(client: TestClient, fake_cortea: FakeCortea) -> None:
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    body = client.post("/api/datasets/practice/pbc/request", json={"lead_id": lead["lead_id"], "transaction_id": NORTHWOOD_ENTRY}).json()
    assert body["outcome"] == "fetched" and body["units_charged"] == 1
    assert body["usage"]["metered_units"] == 8
    assert ("pbc", [NORTHWOOD_ENTRY]) in fake_cortea.calls
    again = client.post("/api/datasets/practice/pbc/request", json={"lead_id": lead["lead_id"], "transaction_id": NORTHWOOD_ENTRY}).json()
    assert again["outcome"] == "cached" and again["units_charged"] == 0
    assert sum(1 for c in fake_cortea.calls if c[0] == "pbc") == 1


@requires_clickhouse
def test_pbc_transport_loss_is_delivery_unknown(client: TestClient, fake_cortea: FakeCortea) -> None:
    from pbc_ai.cortea_client import CorteaAPIError, CorteaError

    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    url = "/api/datasets/practice/pbc/request"
    body = {"lead_id": lead["lead_id"], "transaction_id": NORTHWOOD_ENTRY}
    fake_cortea.pbc_error = CorteaError("Cortea transport error on POST /api/practice/pbc: ReadTimeout")
    assert client.post(url, json=body).json()["error"] == "delivery_unknown"
    fake_jwt = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "abcdefghijklmnop"])  # built at runtime: not a real token
    fake_cortea.pbc_error = CorteaAPIError(429, f"slow down Bearer {fake_jwt}")
    rejected = client.post(url, json=body)
    assert rejected.status_code == 502 and "eyJhbGci" not in rejected.text


def test_final_live_pull_locked_but_cache_replays(cache_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend import pbc

    record = leads.LeadRecord("L-0000abcd", "lead", "t", [], {"id": None, "name": None, "kind": "none"}, 0.0, None, ["GJ-1", "GJ-2"], [], [])
    monkeypatch.setattr(leads, "find_lead", lambda ds, lid: (None, record))
    monkeypatch.setattr(leads, "lead_detail", lambda ds, lid: {"stub": True})

    def _no_client(dataset: str) -> Any:
        raise AssertionError("Cortea must not be contacted")

    monkeypatch.setattr(cortea, "get_client", _no_client)
    with pytest.raises(Exception) as locked:
        pbc.request_pbc("final", "L-0000abcd", "GJ-2")
    assert getattr(locked.value, "code", None) == "locked"
    seed_entry(cache_root, "final", "GJ-1", [("DOC-F1", "a.csv", "text/csv", CHANGE_HISTORY_CSV)])
    replay = pbc.request_pbc("final", "L-0000abcd", "GJ-1")
    assert replay["outcome"] == "cached" and replay["units_charged"] == 0


# ------------------------------------------------------------------ 4.7 documents


def test_csv_and_html_views_are_inert(client: TestClient, cache_root: Path) -> None:
    seed_entry(
        cache_root,
        "practice",
        NORTHWOOD_ENTRY,
        [("DOC-CSV", "change.csv", "text/csv", CHANGE_HISTORY_CSV), ("DOC-HTML", "mail.html", "text/html", CORRESPONDENCE_HTML)],
    )
    table = client.get("/api/datasets/practice/pbc/documents/DOC-CSV").json()
    assert table["entry_number"] == NORTHWOOD_ENTRY and table["view"]["kind"] == "table"
    assert table["view"]["meta"] == [["Document", "Entry change history"], ["Entry number", NORTHWOOD_ENTRY]]
    assert table["view"]["columns"][1] == "Changed by" and table["view"]["truncated"] is False
    assert table["view"]["rows"][0][1] == "Callum E. Northwood (p-00019)"

    text = client.get("/api/datasets/practice/pbc/documents/DOC-HTML")
    view = text.json()["view"]
    assert view["kind"] == "text"
    assert {"type": "row", "cells": ["From", "Callum E. Northwood (p-00019)"]} in view["blocks"]
    assert any("IN846823" in b.get("text", "") for b in view["blocks"])
    for banned in ("alert", "steal", "svgtext", "color:red", "<", "javascript", "frame"):
        assert banned not in json.dumps(view["blocks"])


def test_image_and_pdf_views_with_locked_headers(client: TestClient, cache_root: Path) -> None:
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 64
    pdf = (APP_ROOT / "raw_data/practice/records/board_resolution/BR-2025-02.pdf").read_bytes()
    fake = b"<html><script>alert(1)</script></html>"
    seed_entry(
        cache_root,
        "practice",
        NORTHWOOD_ENTRY,
        [("DOC-JPG", "scan.jpg", "image/jpeg", jpeg), ("DOC-PDF", "notice.pdf", "application/pdf", pdf), ("DOC-FAKE", "x.jpg", "image/jpeg", fake)],
    )
    img = client.get("/api/datasets/practice/pbc/documents/DOC-JPG").json()["view"]
    assert img == {"kind": "image", "pages": ["/api/datasets/practice/pbc/documents/DOC-JPG/image/1"], "text": None}
    raw = client.get(img["pages"][0])
    assert raw.status_code == 200 and raw.content == jpeg and raw.headers["content-type"] == "image/jpeg"
    assert raw.headers["x-content-type-options"] == "nosniff"
    assert raw.headers["content-security-policy"] == "default-src 'none'"
    assert raw.headers["cache-control"] == "private, no-store"
    assert client.get("/api/datasets/practice/pbc/documents/DOC-JPG/image/2").status_code == 404
    assert client.get("/api/datasets/practice/pbc/documents/DOC-JPG/image/x").status_code == 422

    pdf_view = client.get("/api/datasets/practice/pbc/documents/DOC-PDF").json()["view"]
    assert pdf_view["kind"] == "image" and len(pdf_view["pages"]) == 1 and "Board resolution" in (pdf_view["text"] or "")
    page = client.get(pdf_view["pages"][0])
    assert page.status_code == 200 and page.content.startswith(b"\x89PNG") and page.headers["content-type"] == "image/png"

    fake_view = client.get("/api/datasets/practice/pbc/documents/DOC-FAKE").json()["view"]
    assert fake_view["kind"] == "text" and "alert" not in json.dumps(fake_view)
    assert client.get("/api/datasets/practice/pbc/documents/DOC-FAKE/image/1").status_code == 404
    assert client.get("/api/datasets/practice/pbc/documents/DOC-NOPE").json()["error"] == "document_not_found"


# --------------------------------------------------------------------- 4.8 reading


@requires_clickhouse
def test_reading_needs_documents_and_never_guesses(client: TestClient, cache_root: Path) -> None:
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    url = f"/api/datasets/practice/leads/{lead['lead_id']}/reading"
    assert client.post(url, json={}).json()["error"] == "no_documents_held"
    seed_entry(cache_root, "practice", NORTHWOOD_ENTRY, [("DOC-CSV", "change.csv", "text/csv", CHANGE_HISTORY_CSV)])
    res = client.post(url, json={})
    assert res.status_code == 503 and res.json()["error"] == "reading_unavailable"
    assert client.post(url, json={"force": True, "extra": 1}).status_code == 422


@requires_clickhouse
def test_reading_from_model_cache_runs_nine_checks(client: TestClient, cache_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evals import reading_eval as rx

    monkeypatch.setattr(rx, "EVAL_CACHE_DIR", tmp_path / "eval_cache")
    monkeypatch.setattr(rx, "GENAI_AUDIT_LOG", tmp_path / "genai.jsonl")
    seed_entry(
        cache_root,
        "practice",
        NORTHWOOD_ENTRY,
        [("DOC-CSV", "entry_change_history-33450.csv", "text/csv", CHANGE_HISTORY_CSV), ("DOC-HTML", "entry_correspondence-33450.html", "text/html", CORRESPONDENCE_HTML)],
    )
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    docs = rx._prepare_documents(
        [
            {"document_id": d, "filename": f, "mime_type": m, "local_path": str(cache_root / "practice/documents" / f"{d}.bin")}
            for d, f, m in (("DOC-CSV", "entry_change_history-33450.csv", "text/csv"), ("DOC-HTML", "entry_correspondence-33450.html", "text/html"))
        ]
    )
    key_src = json.dumps(
        {"doc_hashes": sorted(d["sha256"] for d in docs), "typologies": sorted(lead["typologies"]), "prompt_version": rx.PROMPT_VERSION, "model": config.READING_MODEL},
        sort_keys=True,
    )
    cache_file = rx.EVAL_CACHE_DIR / f"{config.READING_MODEL}_{hashlib.sha256(key_src.encode()).hexdigest()[:24]}.json"
    cache_file.parent.mkdir(parents=True)
    payload = {
        "named_actor_name": "Callum E. Northwood",
        "named_actor_employee_id": "685615",
        "named_actor_person_id": "p-00019",
        "actor_active_role": "change-history actor",
        "is_innocent_or_policy_permitted": False,
        "summary": "Northwood changed the remittance account.",
        "quotes": [
            {"document_id": "DOC-CSV", "text": "Callum E. Northwood (p-00019)", "supports": "actor"},
            {"document_id": "DOC-HTML", "text": "this sentence is not in the file", "supports": "scheme"},
        ],
    }
    cache_file.write_text(json.dumps({"used_model": config.READING_MODEL, "latency_s": 0.1, "payload": payload}), encoding="utf-8")

    url = f"/api/datasets/practice/leads/{lead['lead_id']}/reading"
    res = client.post(url, json={})
    assert res.status_code == 200, res.text
    reading = res.json()
    assert reading["cached"] is True and reading["model"] == config.READING_MODEL
    assert reading["named_actor"]["employee_id"] == "685615"
    assert [q["verified"] for q in reading["quotes"]] == ["text_match", "not_found"]
    checks = {c["code"]: c for c in reading["checks"]}
    assert len(checks) == 9 and checks["DOCS_HELD"]["status"] == "pass"
    assert checks["ALREADY_CLAIMED"]["status"] == "unknown"
    assert checks["ACTOR_IN_DIRECTORY"]["status"] == "pass"
    assert NORTHWOOD_ENTRY in reading["draft_reasoning"] and "DOC-CSV" in reading["draft_reasoning"]

    detail = client.get(f"/api/datasets/practice/leads/{lead['lead_id']}").json()
    assert detail["reading"]["named_actor"]["employee_id"] == "685615"
    active = checks["ACTOR_IN_DOCUMENTS"]["status"] == "pass"
    assert detail["state"] == ("actor_named" if active else "docs_held")
    assert (detail["named_actor"] is not None) == active

    replay = client.post(url, json={}).json()
    assert replay["cached"] is True and replay["read_at"] == reading["read_at"]
    assert client.post(url, json={"force": True}).json()["error"] == "reading_unavailable"


# ------------------------------------------------------------------ 4.9 sign-off


def _draft(**overrides: Any) -> dict[str, Any]:
    """A valid Practice draft citing the seeded Northwood document."""
    base = {
        "name": "Callum E. Northwood",
        "employee_id": "685615",
        "transaction_ids": [NORTHWOOD_ENTRY],
        "document_ids": ["DOC-CSV"],
        "reasoning": GOOD_REASONING,
    }
    return {**base, **overrides}


def test_start_2fa_factor_one_and_locks(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "/api/datasets/practice/accuse/start-2fa"
    unconfigured = client.post(url, json={"operator_passphrase": "x", "drafts": [_draft()]})
    assert unconfigured.status_code == 401 and unconfigured.json()["error"] == "bad_passphrase"
    monkeypatch.setenv("OPERATOR_PASSPHRASE", "correct horse")
    assert client.post(url, json={"operator_passphrase": "wrong", "drafts": [_draft()]}).json()["error"] == "bad_passphrase"
    final = client.post("/api/datasets/final/accuse/start-2fa", json={"operator_passphrase": "correct horse", "drafts": [_draft()]})
    assert final.status_code == 403 and final.json()["error"] == "accusation_locked"
    phone = client.post(url, json={"operator_passphrase": "correct horse", "drafts": [_draft()], "phone": "+491234"})
    assert phone.status_code == 422 and "correct horse" not in phone.text
    assert client.post(url, json={"operator_passphrase": "correct horse", "drafts": [_draft()] * 11}).status_code == 422


@requires_clickhouse
def test_start_2fa_validates_every_draft(client: TestClient, cache_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPERATOR_PASSPHRASE", "pp")
    seed_entry(cache_root, "practice", NORTHWOOD_ENTRY, [("DOC-CSV", "c.csv", "text/csv", CHANGE_HISTORY_CSV)])
    drafts = [
        _draft(),
        _draft(name="Wrong Name"),
        _draft(employee_id="000000", transaction_ids=["GJ-2099-0000001"], document_ids=["DOC-NOT-HELD"]),
        _draft(),
    ]
    res = client.post("/api/datasets/practice/accuse/start-2fa", json={"operator_passphrase": "pp", "drafts": drafts})
    assert res.status_code == 422
    errors = {(e["index"], e["field"]) for e in res.json()["errors"]}
    assert (1, "name") in errors
    assert {(2, "employee_id"), (2, "transaction_ids"), (2, "document_ids")} <= errors
    assert (3, "employee_id") in errors  # same person twice
    assert not any(e[0] == 0 for e in errors)
    short = client.post("/api/datasets/practice/accuse/start-2fa", json={"operator_passphrase": "pp", "drafts": [_draft(reasoning="too short")]})
    assert short.status_code == 422 and short.json()["errors"][0] == {"index": 0, "field": "reasoning", "message": short.json()["errors"][0]["message"]}


def _start(client: TestClient, capsys: pytest.CaptureFixture[str], drafts: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Start a sandbox sign-off; return the response and the OTP read from server stderr."""
    capsys.readouterr()
    res = client.post("/api/datasets/practice/accuse/start-2fa", json={"operator_passphrase": "pp", "drafts": drafts})
    assert res.status_code == 200, res.text
    code = re.search(r"code (\d{6})", capsys.readouterr().err).group(1)
    assert code not in res.text
    return res.json(), code


@requires_clickhouse
def test_sandbox_2fa_never_returns_code_and_submits_nothing_without_token(
    client: TestClient, cache_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPERATOR_PASSPHRASE", "pp")
    seed_entry(cache_root, "practice", NORTHWOOD_ENTRY, [("DOC-CSV", "c.csv", "text/csv", CHANGE_HISTORY_CSV)])
    started, code = _start(client, capsys, [_draft()])
    assert started["channel"] == "sandbox" and started["drafts"][0]["employee_id"] == "685615"
    assert not DELETED_FIELDS.intersection(started)
    url = "/api/datasets/practice/accuse/confirm"
    wrong = client.post(url, json={"request_id": started["request_id"], "code": "000001" if code != "000001" else "000002"}).json()
    assert wrong["verified"] is False and wrong["receipts"][0]["outcome"] == "not_sent"
    ok = client.post(url, json={"request_id": started["request_id"], "code": code}).json()
    assert ok["verified"] is True and ok["receipts"][0]["outcome"] == "not_sent"
    assert client.post(url, json={"request_id": started["request_id"], "code": code}).json()["error"] == "unknown_request"
    assert client.post(url, json={"request_id": "req_nope", "code": "123456"}).status_code == 404


@requires_clickhouse
def test_confirm_submits_frozen_batch_and_halts_on_unknown_delivery(
    client: TestClient, cache_root: Path, fake_cortea: FakeCortea, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from pbc_ai.cortea_client import CorteaAPIError, CorteaError

    monkeypatch.setenv("OPERATOR_PASSPHRASE", "pp")
    seed_entry(cache_root, "practice", NORTHWOOD_ENTRY, [("DOC-CSV", "c.csv", "text/csv", CHANGE_HISTORY_CSV)])
    drafts = [
        _draft(),
        _draft(name="Mei P. Hartson", employee_id="612422"),
        _draft(name="Kofi D. Mercombe", employee_id="269308"),
        _draft(name="Morgan T. Fairbrook", employee_id="686884"),
    ]
    fake_cortea.submit_answers = [
        {"recorded": True, "correct": True, "entries_matched": 1, "entries_cited": 1, "accusation_id": "acc-1", "message": "Correct. 1 of 1."},
        CorteaAPIError(422, "document not granted"),
        CorteaError("Cortea transport error on POST /api/practice/accuse: ReadTimeout"),
    ]
    started, code = _start(client, capsys, drafts)
    body = client.post("/api/datasets/practice/accuse/confirm", json={"request_id": started["request_id"], "code": code}).json()
    outcomes = [r["outcome"] for r in body["receipts"]]
    assert outcomes == ["correct", "rejected", "delivery_unknown", "not_sent"]
    assert body["receipts"][0]["accusation_id"] == "acc-1" and body["receipts"][0]["entries_matched"] == 1
    assert [c[1] for c in fake_cortea.calls if c[0] == "accuse"] == ["685615", "612422", "269308"]


@requires_clickhouse
def test_accusations_live_or_honest_503(client: TestClient, cache_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    res = client.get("/api/datasets/practice/accusations")
    assert res.status_code == 503 and res.json()["error"] == "cortea_unavailable"
    fake = FakeCortea(cache_root)
    fake.claims = [{"accusation_id": "a1", "name": "Callum E. Northwood", "employee_id": "685615", "transaction_ids": [NORTHWOOD_ENTRY], "correct": True, "inserted_at": "t"}]
    monkeypatch.setattr(cortea, "get_client", lambda dataset: fake)
    monkeypatch.setenv("CORTEA_API_TOKEN", "test-token-not-real")
    body = client.get("/api/datasets/practice/accusations").json()
    assert body["claims"][0]["status"] == "correct" and body["fetched_at"]
    lead = _lead_with_entry(client, NORTHWOOD_ENTRY)
    assert lead["state"] == "accused" and lead["claims"][0]["accusation_id"] == "a1"


def test_copilot_module_is_deleted() -> None:
    assert not (APP_ROOT / "backend" / "copilot.py").exists()
