"""Strictly mocked pytest suite for pbc_ai (zero live API calls)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from pbc_ai import (
    CorteaClient,
    CorteaError,
    CorteaSafetyLockError,
    GeminiCallLimitError,
    GeminiEvidenceVerifier,
    VonageGuard,
    extract_document_text,
)


def _build_pdf_bytes(text: str) -> bytes:
    """Create a valid in-memory PDF containing extractable text without external fonts."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font_dict)
    resources = page.get("/Resources") or DictionaryObject()
    fonts = DictionaryObject({NameObject("/F1"): font_ref})
    resources[NameObject("/Font")] = fonts
    page[NameObject("/Resources")] = resources

    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream_lines = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(escaped.splitlines()):
        if idx > 0:
            stream_lines.append("0 -16 Td")
        stream_lines.append(f"({line}) Tj")
    stream_lines.append("ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(stream_lines).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------------
# 1. CorteaClient tests: caching, idempotency, 422 split, retries, safety locks
# ---------------------------------------------------------------------------


def test_pbc_disk_cache_prevents_duplicate_charges(tmp_path: Path) -> None:
    pbc_calls: list[dict[str, Any]] = []
    doc_bytes = b"Invoice INV-7731\nRequested by: Zara K. Pemwood\nAmount: $2524.28\n"
    doc_sha = hashlib.sha256(doc_bytes).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/practice/pbc":
            payload = json.loads(request.content.decode("utf-8"))
            pbc_calls.append({"payload": payload, "headers": dict(request.headers)})
            tx_id = payload["transaction_ids"][0]
            return httpx.Response(
                200,
                json={
                    "request_id": f"req-{len(pbc_calls)}",
                    "dataset": "practice",
                    "dataset_version": "v1",
                    "status": "ready",
                    "resolved_scope": {"sources": [], "transaction_ids": [tx_id]},
                    "documents": [
                        {
                            "document_id": f"doc-{tx_id}",
                            "filename": f"{tx_id}.txt",
                            "content_type": "text/plain",
                            "bytes": len(doc_bytes),
                            "sha256": doc_sha,
                            "download_path": f"/api/practice/documents/doc-{tx_id}",
                        }
                    ],
                    "unavailable": [],
                    "usage": {
                        "requests": len(pbc_calls),
                        "unique_transaction_ids": len(pbc_calls),
                        "source_requests": 0,
                        "bytes_downloaded": 0,
                        "transaction_units": len(pbc_calls),
                        "question_documents": 0,
                        "metered_units": len(pbc_calls),
                    },
                    "metered": {"transaction_units": 1, "question_documents": 0},
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(handler)
    with CorteaClient(
        "practice",
        token="secret-token-never-logged",
        cache_root=tmp_path,
        client=httpx.Client(transport=transport),
        load_env=False,
    ) as client:
        assert "secret-token-never-logged" not in repr(client)

        first = client.request_pbc(["GJ-2025-0008743"])
        assert first["from_cache"] is False
        assert first["metered_units_spent"] == 1
        assert first["fetched_transaction_ids"] == ["GJ-2025-0008743"]
        assert len(pbc_calls) == 1

        # Second call on same client: zero HTTP requests!
        second = client.request_pbc(["GJ-2025-0008743"])
        assert second["from_cache"] is True
        assert second["metered_units_spent"] == 0
        assert second["cached_transaction_ids"] == ["GJ-2025-0008743"]
        assert len(pbc_calls) == 1

    # Fresh client instance pointing at the same disk cache also makes zero calls,
    # even with demo_mode=True.
    failing_transport = httpx.MockTransport(
        lambda req: (_ for _ in ()).throw(AssertionError(f"Should not hit network: {req.url}"))
    )
    with CorteaClient(
        "practice",
        token="secret-token-never-logged",
        cache_root=tmp_path,
        demo_mode=True,
        client=httpx.Client(transport=failing_transport),
        load_env=False,
    ) as fresh_client:
        cached_only = fresh_client.request_pbc(["GJ-2025-0008743"])
        assert cached_only["from_cache"] is True
        assert cached_only["metered_units_spent"] == 0
        assert cached_only["documents"][0]["document_id"] == "doc-GJ-2025-0008743"

    # Partial cache hit fetches ONLY uncached IDs.
    with CorteaClient(
        "practice",
        token="secret-token-never-logged",
        cache_root=tmp_path,
        client=httpx.Client(transport=transport),
        load_env=False,
    ) as client2:
        mixed = client2.request_pbc(["GJ-2025-0008743", "GJ-2025-0009640"])
        assert mixed["from_cache"] is False
        assert mixed["cached_transaction_ids"] == ["GJ-2025-0008743"]
        assert mixed["fetched_transaction_ids"] == ["GJ-2025-0009640"]
        assert mixed["metered_units_spent"] == 1
        assert len(pbc_calls) == 2


def test_get_document_caches_bytes_validates_sha_and_extracts_pdf(tmp_path: Path) -> None:
    pdf_bytes = _build_pdf_bytes("Invoice INV-9001\nApprover: Zara K. Pemwood\nTotal: $4200.00")
    pdf_sha = hashlib.sha256(pdf_bytes).hexdigest()
    downloads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloads
        if request.method == "GET" and request.url.path == "/api/practice/documents/d-pdf-1":
            downloads += 1
            return httpx.Response(
                200,
                content=pdf_bytes,
                headers={
                    "Content-Type": "application/pdf",
                    "Content-Disposition": 'attachment; filename="invoice_9001.pdf"',
                    "X-Content-SHA256": pdf_sha,
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with CorteaClient(
        "practice",
        token="tok",
        cache_root=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        load_env=False,
    ) as client:
        doc = client.get_document("d-pdf-1")
        assert doc["from_cache"] is False
        assert doc["filename"] == "invoice_9001.pdf"
        assert doc["sha256"] == pdf_sha
        assert "Zara K. Pemwood" in doc["extracted_text"]
        assert downloads == 1

        cached_doc = client.get_document("d-pdf-1")
        assert cached_doc["from_cache"] is True
        assert cached_doc["sha256"] == pdf_sha
        assert downloads == 1


def test_idempotency_key_and_422_too_broad_split_recovery(tmp_path: Path, caplog) -> None:
    """Retry a rejected batch directly as singles with their own stable keys."""
    key_a = CorteaClient.make_idempotency_key("practice", ["GJ-2", "GJ-1"])
    key_b = CorteaClient.make_idempotency_key("practice", ["GJ-1", "GJ-2", "GJ-1"])
    assert key_a == key_b
    assert 1 <= len(key_a) <= 128

    attempts: list[tuple[list[str], str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        ids = payload["transaction_ids"]
        idem_key = request.headers["Idempotency-Key"]
        attempts.append((ids, idem_key))

        if len(ids) > 1:
            return httpx.Response(
                422,
                json={
                    "code": "CLARIFICATION_REQUIRED",
                    "reason": "too_broad",
                    "message": "More than 50 documents: send fewer IDs.",
                    "retryable": False,
                    "request_id": "too-broad-req",
                },
            )

        tx_id = ids[0]
        return httpx.Response(
            200,
            json={
                "request_id": f"ok-{tx_id}",
                "dataset": "practice",
                "dataset_version": "v1",
                "status": "ready",
                "resolved_scope": {"sources": [], "transaction_ids": [tx_id]},
                "documents": [
                    {
                        "document_id": f"doc-{tx_id}",
                        "filename": f"{tx_id}.pdf",
                        "content_type": "application/pdf",
                        "bytes": 100,
                        "sha256": "a" * 64,
                        "download_path": f"/api/practice/documents/doc-{tx_id}",
                    }
                ],
                "unavailable": [],
                "usage": {
                    "requests": 1,
                    "unique_transaction_ids": 1,
                    "source_requests": 0,
                    "bytes_downloaded": 0,
                    "transaction_units": 1,
                    "question_documents": 0,
                    "metered_units": 1,
                },
                "metered": {"transaction_units": 1, "question_documents": 0},
            },
        )

    with CorteaClient(
        "practice",
        token="tok",
        cache_root=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        load_env=False,
        line_ids={"test-line-1"},
    ) as client:
        with pytest.raises(ValueError, match="Line ID"):
            client.request_pbc(["test-line-1"])

        res = client.request_pbc(["GJ-4", "GJ-2", "GJ-3", "GJ-1"], chunk_size=4)
        assert len(res["documents"]) == 4
        assert res["metered_units_spent"] == 4
        assert [ids for ids, _ in attempts] == [
            ["GJ-1", "GJ-2", "GJ-3", "GJ-4"], ["GJ-1"], ["GJ-2"], ["GJ-3"], ["GJ-4"],
        ]
        assert "422 too_broad for 4 entries; retrying individually" in caplog.text
        assert [(d["document_id"], d["transaction_ids"]) for d in res["documents"]] == [
            (f"doc-GJ-{n}", [f"GJ-{n}"]) for n in range(1, 5)
        ]
        for ids, sent_key in attempts:
            assert sent_key == CorteaClient.make_idempotency_key("practice", ids)

        # All 4 entries were cached individually (not the 422s).
        replay = client.request_pbc(["GJ-1", "GJ-2", "GJ-3", "GJ-4"])
        assert replay["from_cache"] is True
        assert replay["metered_units_spent"] == 0
        assert len(attempts) == 5


@pytest.mark.parametrize("chunk_size", [None, 3])
@pytest.mark.parametrize("rejected_charge", [None, 1])
def test_single_entry_too_broad_skips_and_continues(tmp_path, caplog, chunk_size, rejected_charge):
    """A rejected singleton stays uncached and only explicit charges are recorded."""
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/practice/pbc"
        ids = json.loads(request.content)["transaction_ids"]
        attempts.append(ids)
        if ids == ["GJ-2"] or len(ids) > 1:
            payload = {"code": "CLARIFICATION_REQUIRED", "reason": "too_broad"}
            if rejected_charge is not None:
                payload["metered"] = {"transaction_units": rejected_charge}
            return httpx.Response(422, json=payload)
        return httpx.Response(200, json={
            "documents": [{"document_id": f"doc-{ids[0]}"}],
            "metered": {"transaction_units": 1},
        })

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        with CorteaClient("practice", token="fixture", cache_root=tmp_path, client=transport, load_env=False) as client:
            result = client.request_pbc(["GJ-1", "GJ-2", "GJ-3"], chunk_size=chunk_size)
            assert client.get_cached_entry("GJ-2") is None

    singles = [["GJ-1"], ["GJ-2"], ["GJ-3"]]
    assert attempts == ([["GJ-1", "GJ-2", "GJ-3"]] + singles if chunk_size else singles)
    assert result["fetched_transaction_ids"] == ["GJ-1", "GJ-3"]
    assert [doc["transaction_ids"] for doc in result["documents"]] == [["GJ-1"], ["GJ-3"]]
    assert result["unavailable"] == [{"reference": "GJ-2", "status": "unavailable", "reason": "too_broad"}]
    assert result["metered_units_spent"] == 2 + (rejected_charge or 0) * (2 if chunk_size else 1)
    assert "422 too_broad for entry GJ-2; skipping" in caplog.text


def test_429_and_503_retry_backoff_and_accusation_endpoints(tmp_path: Path) -> None:
    sleeps: list[float] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.method == "GET" and request.url.path == "/api/final/usage":
            if calls == 1:
                return httpx.Response(
                    429,
                    headers={"Retry-After": "2"},
                    json={"code": "RATE_LIMIT", "message": "Slow down", "retryable": True},
                )
            if calls == 2:
                return httpx.Response(
                    503,
                    json={"code": "UNAVAILABLE", "message": "Storage busy", "retryable": True},
                )
            return httpx.Response(
                200,
                json={
                    "requests": 3,
                    "unique_transaction_ids": 3,
                    "source_requests": 0,
                    "bytes_downloaded": 512,
                    "transaction_units": 3,
                    "question_documents": 0,
                    "metered_units": 3,
                },
            )
        if request.method == "POST" and request.url.path == "/api/final/accuse":
            return httpx.Response(
                200,
                json={"recorded": True, "correct": None, "remaining": 199, "message": "Recorded", "accusation_id": "acc-1"},
            )
        if request.method == "GET" and request.url.path == "/api/final/accuse":
            return httpx.Response(200, json={"limit": 200, "accusations": [{"accusation_id": "acc-1"}]})
        if request.method == "DELETE" and request.url.path == "/api/final/accuse/acc-1":
            return httpx.Response(200, json={"withdrawn": True})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with CorteaClient(
        "final",
        token="tok",
        cache_root=tmp_path,
        allow_submit_accusation=True,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep_fn=sleeps.append,
        load_env=False,
    ) as client:
        usage = client.get_usage()
        assert usage["metered_units"] == 3
        assert sleeps == [2.0, 1.0]

        accused = client.submit_accusation(
            {
                "name": "Zara K. Pemwood",
                "employee_id": "100123",
                "transaction_ids": ["GJ-2025-0008743"],
                "document_ids": ["d-001"],
                "reasoning": "Self-approved fast-pay invoice and signed delivery note for undisclosed supplier.",
            },
            confirm_submit=True,
        )
        assert accused["accusation_id"] == "acc-1"
        assert client.list_accusations() == [{"accusation_id": "acc-1"}]
        assert client.withdraw_accusation("acc-1") == {"withdrawn": True}


def test_hard_safety_locks_main_case_demo_mode_and_accuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "false")
    monkeypatch.setenv("ALLOW_SUBMIT_ACCUSATION", "false")
    fail_transport = httpx.MockTransport(
        lambda req: (_ for _ in ()).throw(AssertionError(f"Blocked call leaked to HTTP: {req.url}"))
    )

    # Final PBC blocked when ALLOW_MAIN_CASE_PBC=false, even with confirm_live=True
    with CorteaClient(
        "final",
        token="tok",
        cache_root=tmp_path,
        client=httpx.Client(transport=fail_transport),
        load_env=False,
    ) as final_locked:
        with pytest.raises(CorteaSafetyLockError):
            final_locked.request_pbc(["GJ-2025-1"], confirm_live=True)

    # Final PBC blocked when ALLOW_MAIN_CASE_PBC=true but confirm_live=False
    monkeypatch.setenv("ALLOW_MAIN_CASE_PBC", "true")
    with CorteaClient(
        "final",
        token="tok",
        cache_root=tmp_path,
        client=httpx.Client(transport=fail_transport),
        load_env=False,
    ) as final_unconfirmed:
        with pytest.raises(CorteaSafetyLockError):
            final_unconfirmed.request_pbc(["GJ-2025-1"], confirm_live=False)

        # Final accusation blocked when ALLOW_SUBMIT_ACCUSATION=false
        with pytest.raises(CorteaSafetyLockError):
            final_unconfirmed.submit_accusation(
                {
                    "name": "Zara K. Pemwood",
                    "transaction_ids": ["GJ-2025-1"],
                    "document_ids": ["d-1"],
                    "reasoning": "x" * 60,
                },
                confirm_submit=True,
            )

    # Demo mode blocks uncached practice PBC and practice accusation
    with CorteaClient(
        "practice",
        token="tok",
        cache_root=tmp_path,
        demo_mode=True,
        client=httpx.Client(transport=fail_transport),
        load_env=False,
    ) as demo_client:
        with pytest.raises(CorteaSafetyLockError):
            demo_client.request_pbc(["GJ-2025-1"])
        with pytest.raises(CorteaSafetyLockError):
            demo_client.submit_accusation(
                {
                    "name": "Zara K. Pemwood",
                    "transaction_ids": ["GJ-2025-1"],
                    "document_ids": ["d-1"],
                    "reasoning": "x" * 60,
                },
                confirm_submit=True,
            )

    # Final PBC succeeds only when ALLOW_MAIN_CASE_PBC=true AND confirm_live=True AND demo_mode=False
    charged = 0
    def final_handler(req):
        nonlocal charged
        if req.url.path.endswith("/usage"):
            return httpx.Response(200, json={"metered_units": charged})
        assert req.method == "POST" and req.url.path.endswith("/pbc")
        charged += 1
        return httpx.Response(
            200,
            json={
                "request_id": "final-req-1",
                "dataset": "final",
                "dataset_version": "v1",
                "status": "ready",
                "resolved_scope": {"sources": [], "transaction_ids": ["GJ-2025-1"]},
                "documents": [],
                "unavailable": [],
                "usage": {
                    "requests": 1,
                    "unique_transaction_ids": 1,
                    "source_requests": 0,
                    "bytes_downloaded": 0,
                    "transaction_units": 1,
                    "question_documents": 0,
                    "metered_units": 1,
                },
                "metered": {"transaction_units": 1, "question_documents": 0},
            },
        )

    ok_transport = httpx.MockTransport(final_handler)
    with CorteaClient(
        "final",
        token="tok",
        cache_root=tmp_path,
        demo_mode=False,
        client=httpx.Client(transport=ok_transport),
        load_env=False,
    ) as final_live:
        res = final_live.request_pbc(["GJ-2025-1"], confirm_live=True)
        assert res["metered_units_spent"] == 1
        with pytest.raises(ValueError, match="final"):
            CorteaClient("practice", token="tok", cache_root=tmp_path, load_env=False).withdraw_accusation("x")


def test_rate_limiter_sha_mismatch_no_evidence_and_download_file(tmp_path: Path) -> None:
    clock = _FakeClock()
    sleeps: list[float] = []

    def sleep_and_advance(delay: float) -> None:
        sleeps.append(delay)
        clock.advance(delay)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/practice/usage":
            return httpx.Response(
                200,
                json={
                    "requests": 0,
                    "unique_transaction_ids": 0,
                    "source_requests": 0,
                    "bytes_downloaded": 0,
                    "transaction_units": 0,
                    "question_documents": 0,
                    "metered_units": 0,
                },
            )
        if request.url.path == "/api/practice/documents/bad-sha":
            return httpx.Response(
                200,
                content=b"actual-bytes",
                headers={"X-Content-SHA256": "0" * 64, "Content-Type": "text/plain"},
            )
        if request.url.path == "/api/practice/downloads/records.zip":
            assert request.headers.get("Range") == "bytes=0-3"
            return httpx.Response(206, content=b"PK\x03\x04")
        if request.url.path == "/api/practice/pbc":
            return httpx.Response(
                422,
                json={
                    "code": "CLARIFICATION_REQUIRED",
                    "reason": "no_evidence",
                    "message": "No documents held.",
                    "retryable": False,
                    "request_id": "no-ev-1",
                },
            )
        raise AssertionError(f"Unexpected: {request.method} {request.url}")

    with CorteaClient(
        "practice",
        token="tok",
        cache_root=tmp_path,
        max_requests_per_minute=2,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock_fn=clock,
        sleep_fn=sleep_and_advance,
        load_env=False,
    ) as client:
        client.get_usage()
        client.get_usage()
        client.get_usage()  # 3rd call inside 60s window triggers rate-limiter sleep
        assert sleeps == [60.0]

        with pytest.raises(CorteaError, match="SHA-256 mismatch"):
            client.get_document("bad-sha")

        dest = tmp_path / "records.zip"
        chunk = client.download_file("records.zip", dest_path=dest, byte_range="bytes=0-3")
        assert chunk == b"PK\x03\x04"
        assert dest.read_bytes() == b"PK\x03\x04"

        no_ev = client.request_pbc(["GJ-2025-NOEV"])
        assert no_ev["documents"] == []
        assert no_ev["metered_units_spent"] == 0
        # Cached as no_evidence so replay does not hit network
        no_ev_replay = client.request_pbc(["GJ-2025-NOEV"])
        assert no_ev_replay["from_cache"] is True


# ---------------------------------------------------------------------------
# 2. GeminiEvidenceVerifier tests: cap, 503 fallback, cache, Prosecutor/Defense
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, parsed: Any) -> None:
        self.parsed = parsed
        self.text = None


class _FakeModels:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[str] = []

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.calls.append(model)
        return self._handler(model, contents, config)


class _FakeGenAIClient:
    def __init__(self, handler: Any) -> None:
        self.models = _FakeModels(handler)


def _sample_lead(
    *,
    lead_id: str = "lead-001",
    person_name: str = "Zara K. Pemwood",
    person_id: str = "p-00142",
    employee_id: str = "100123",
    person_title: str = "Plant Manager",
    entity_name: str = "Dorway Bearings LLC",
    entity_id: str = "supplier-00042",
    ap_warning: str = "",
    related_people: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "lead_id": lead_id,
        "title": "Undisclosed Supplier + Fast-Pay Override",
        "primary_person": {
            "person_id": person_id,
            "employee_id": employee_id,
            "name": person_name,
            "title": person_title,
            "department": "Operations",
        },
        "related_people": related_people or [],
        "entity_name": entity_name,
        "entity_id": entity_id,
        "typologies": ["fast_pay_terms_violation", "split_threshold_14d"],
        "risk_score": 94.5,
        "exposure_amount": 48250.0,
        "signals": [{"code": "FAST_PAY", "severity": "high", "summary": "Paid in 5 days"}],
        "ap_clerk_trap_warning": ap_warning,
    }


def _strong_fraud_gemini_payload(
    *,
    doc_id: str = "DOC-001",
    culprit: str = "Zara K. Pemwood",
    emp_id: str = "100123",
    prosecutor_conf: float = 0.96,
    defense_score: float = 0.08,
) -> dict[str, Any]:
    return {
        "document_analyses": [
            {
                "document_id": doc_id,
                "extracted_claims": {
                    "requester": culprit,
                    "approver": culprit,
                    "receiver": culprit,
                    "beneficial_owner": culprit,
                    "amount": 2524.28,
                    "iban": "DE89370400440532013000",
                },
                "highlights": [
                    {
                        "label": "Self-signed delivery",
                        "quote": f"Signed: {culprit}",
                        "bbox": [410, 120, 465, 680],
                    }
                ],
            }
        ],
        "verdict": {
            "prosecutor_confidence": prosecutor_conf,
            "defense_benign_score": defense_score,
            "recommended_action": "accuse",
            "culprit_name": culprit,
            "culprit_employee_id": emp_id,
            "prosecutor_summary": "Self-approved PO, invoice, and delivery receipt for undisclosed entity.",
            "defense_counterargument": "No innocent explanation supported by records.",
            "ap_clerk_cleared": True,
            "cited_document_ids": [doc_id],
            "cited_record_paths": ["company/authority-matrix.csv"],
        },
    }


def test_gemini_call_cap_503_fallback_and_sha256_cache(tmp_path: Path) -> None:
    def handler(model: str, contents: Any, config: Any) -> Any:
        assert config.thinking_config.thinking_budget == 0
        if model == "gemini-3.1-pro":
            raise genai_errors.APIError(503, {"error": {"message": "Model overloaded", "status": "UNAVAILABLE"}})
        return _FakeResponse(_strong_fraud_gemini_payload())

    fake_genai = _FakeGenAIClient(handler)
    verifier = GeminiEvidenceVerifier(
        api_key="fake-gemini-key",
        primary_model="gemini-3.1-pro",
        max_calls=2,
        cache_dir=tmp_path,
        genai_client=fake_genai,
        load_env=False,
    )
    assert "fake-gemini-key" not in repr(verifier)

    lead = _sample_lead()
    docs = [
        {
            "document_id": "DOC-001",
            "transaction_id": "GJ-2025-0008743",
            "filename": "invoice_1.html",
            "mime_type": "text/html",
            "extracted_text": "<html><body>Signed: Zara K. Pemwood<br>Amount: $2524.28</body></html>",
        }
    ]

    # 1st verify uses 2 calls (custom primary 503 -> Hydrogen 200)
    res1 = verifier.verify_lead(lead, docs, disclosures=[])
    assert res1["mode"] == "live"
    assert res1["from_cache"] is False
    assert res1["model"] == "gemini-4-hydrogen"
    assert res1["verdict"]["recommended_action"] == "accuse"
    assert res1["documents"][0]["highlights"][0]["bbox"] == [410, 120, 465, 680]
    assert fake_genai.models.calls == ["gemini-3.1-pro", "gemini-4-hydrogen"]
    assert verifier.get_call_count() == 2
    assert verifier.get_remaining_calls() == 0

    # Same lead + docs served from SHA-256 disk cache even at 0 remaining budget!
    fresh_verifier = GeminiEvidenceVerifier(
        api_key="fake-gemini-key",
        primary_model="gemini-3.1-pro",
        max_calls=2,
        cache_dir=tmp_path,
        genai_client=fake_genai,
        load_env=False,
    )
    res_cached = fresh_verifier.verify_lead(lead, docs, disclosures=[])
    assert res_cached["from_cache"] is True
    assert len(fake_genai.models.calls) == 2  # unchanged

    # New distinct input exceeds MAX_GEMINI_CALLS=2 and raises GeminiCallLimitError
    with pytest.raises(GeminiCallLimitError):
        fresh_verifier.verify_lead(_sample_lead(lead_id="lead-999"), docs, disclosures=[])


def test_prosecutor_defense_gate_blocks_disclosed_weak_and_ap_clerk_accusations(tmp_path: Path) -> None:
    # 1) Even if Gemini suggests "accuse" with defense_benign_score=0.08, a match in
    #    disclosures/all.csv MUST force clear_innocent and defense_benign_score >= 0.25.
    fake_genai_disclosed = _FakeGenAIClient(
        lambda m, c, cfg: _FakeResponse(_strong_fraud_gemini_payload(doc_id="DOC-DISC", defense_score=0.05))
    )
    verifier_disc = GeminiEvidenceVerifier(
        api_key="fake-key",
        primary_model="gemini-4-carbon",
        cache_dir=tmp_path / "disc",
        genai_client=fake_genai_disclosed,
        load_env=False,
    )
    disclosed_res = verifier_disc.verify_lead(
        _sample_lead(person_name="Lena R. Northwell", person_id="p-00134", entity_name="Galmark Freight Ltd", entity_id="supplier-00180"),
        [{"document_id": "DOC-DISC", "filename": "inv.txt", "mime_type": "text/plain", "text": "Approved by: Lena R. Northwell"}],
        disclosures=[
            {
                "Filed on": "2024-06-08",
                "Employee": "Lena R. Northwell (p-00134)",
                "Supplier": "Galmark Freight Ltd",
                "Supplier ID": "supplier-00180",
                "Nature": "ownership, family or signing interest in supplier",
            }
        ],
    )
    assert disclosed_res["recommended_action"] == "clear_innocent"
    assert disclosed_res["defense_benign_score"] >= 0.25
    assert "disclosures/all.csv" in disclosed_res["cited_record_paths"]

    # 2) Any defense_benign_score >= 0.25 MUST block accuse and set clear_innocent.
    fake_genai_weak = _FakeGenAIClient(
        lambda m, c, cfg: _FakeResponse(_strong_fraud_gemini_payload(doc_id="DOC-WEAK", defense_score=0.30))
    )
    verifier_weak = GeminiEvidenceVerifier(
        api_key="fake-key",
        cache_dir=tmp_path / "weak",
        genai_client=fake_genai_weak,
        load_env=False,
    )
    weak_res = verifier_weak.verify_lead(
        _sample_lead(lead_id="lead-weak"),
        [{"document_id": "DOC-WEAK", "filename": "inv.txt", "mime_type": "text/plain", "text": "Invoice DOC-WEAK"}],
        disclosures=[],
    )
    assert weak_res["recommended_action"] == "clear_innocent"
    assert weak_res["defense_benign_score"] == 0.3

    # 3) AP clerk trap: blaming the routine AP clerk without documentary tie clears the clerk
    #    and reassigns/clears rather than accusing the AP clerk.
    fake_genai_clerk = _FakeGenAIClient(
        lambda m, c, cfg: _FakeResponse(
            {
                "document_analyses": [
                    {
                        "document_id": "DOC-CLERK",
                        "extracted_claims": {"requester": None, "approver": None, "amount": 500.0},
                        "highlights": [],
                    }
                ],
                "verdict": {
                    "prosecutor_confidence": 0.85,
                    "defense_benign_score": 0.10,
                    "recommended_action": "accuse",
                    "culprit_name": "Tariq S. Cromton",
                    "culprit_employee_id": "100999",
                    "prosecutor_summary": "Entered AP line.",
                    "defense_counterargument": "",
                    "ap_clerk_cleared": False,
                    "cited_document_ids": ["DOC-CLERK"],
                    "cited_record_paths": [],
                },
            }
        )
    )
    verifier_clerk = GeminiEvidenceVerifier(
        api_key="fake-key",
        cache_dir=tmp_path / "clerk",
        genai_client=fake_genai_clerk,
        load_env=False,
    )
    clerk_res = verifier_clerk.verify_lead(
        _sample_lead(
            lead_id="lead-clerk",
            person_name="Tariq S. Cromton",
            person_title="Accounts payable specialist",
            ap_warning="Preparer Tariq S. Cromton entered routine AP lines; verify requester/approver before accusing.",
            related_people=[{"person_id": "p-00011", "name": "Tariq S. Cromton", "role": "ap_clerk_trap_warning", "note": "Posted AP line only"}],
        ),
        [{"document_id": "DOC-CLERK", "filename": "entry.txt", "mime_type": "text/plain", "text": "Routine AP batch posting."}],
        disclosures=[],
    )
    assert clerk_res["ap_clerk_cleared"] is True
    assert clerk_res["culprit_name"] is None
    assert clerk_res["recommended_action"] == "clear_innocent"

    # 4) AP clerk trap WITH another name in document claims must clear the clerk
    #    and NEVER transfer blame automatically to the first other name found.
    fake_genai_reassign = _FakeGenAIClient(
        lambda m, c, cfg: _FakeResponse(
            {
                "document_analyses": [
                    {
                        "document_id": "DOC-REASSIGN",
                        "extracted_claims": {"requester": "Zara K. Pemwood", "approver": "Zara K. Pemwood", "amount": 4500.0},
                        "highlights": [],
                    }
                ],
                "verdict": {
                    "prosecutor_confidence": 0.91,
                    "defense_benign_score": 0.05,
                    "recommended_action": "accuse",
                    "culprit_name": "Tariq S. Cromton",
                    "culprit_employee_id": "100999",
                    "prosecutor_summary": "Entered AP line.",
                    "defense_counterargument": "",
                    "ap_clerk_cleared": False,
                    "cited_document_ids": ["DOC-REASSIGN"],
                    "cited_record_paths": [],
                },
            }
        )
    )
    verifier_reassign = GeminiEvidenceVerifier(
        api_key="fake-key",
        cache_dir=tmp_path / "reassign",
        genai_client=fake_genai_reassign,
        load_env=False,
    )
    reassign_res = verifier_reassign.verify_lead(
        _sample_lead(
            lead_id="lead-reassign",
            person_name="Tariq S. Cromton",
            person_title="Accounts payable specialist",
            ap_warning="Preparer Tariq S. Cromton entered routine AP lines; verify requester/approver before accusing.",
            related_people=[{"person_id": "p-00011", "name": "Tariq S. Cromton", "role": "ap_clerk_trap_warning", "note": "Posted AP line only"}],
        ),
        [{"document_id": "DOC-REASSIGN", "filename": "entry.txt", "mime_type": "text/plain", "text": "Approved by: Zara K. Pemwood"}],
        disclosures=[],
    )
    assert reassign_res["ap_clerk_cleared"] is True
    assert reassign_res["culprit_name"] is None
    assert reassign_res["recommended_action"] == "clear_innocent"
    assert "not transferred" in reassign_res["defense_counterargument"].lower()

    # 5) Unrelated customer disclosure must NOT clear an undisclosed shell supplier
    fake_genai_unrelated = _FakeGenAIClient(
        lambda m, c, cfg: _FakeResponse(
            _strong_fraud_gemini_payload(doc_id="DOC-UNREL", culprit="Yuki Y. Blackford", defense_score=0.05)
        )
    )
    verifier_unrelated = GeminiEvidenceVerifier(
        api_key="fake-key",
        cache_dir=tmp_path / "unrel",
        genai_client=fake_genai_unrelated,
        load_env=False,
    )
    unrel_res = verifier_unrelated.verify_lead(
        _sample_lead(
            lead_id="lead-unrel",
            person_name="Yuki Y. Blackford",
            person_id="p-00194",
            entity_name="Shell Bearings LLC",
            entity_id="supplier-00999",
        ),
        [{"document_id": "DOC-UNREL", "filename": "inv.txt", "mime_type": "text/plain", "text": "Signed: Yuki Y. Blackford"}],
        disclosures=[
            {
                "Filed on": "2021-03-26",
                "Employee": "Yuki Y. Blackford (p-00194)",
                "Supplier": "-",
                "Supplier ID": "-",
                "Nature": "relative employed at a customer",
            }
        ],
    )
    assert unrel_res["recommended_action"] == "accuse"


def test_gemini_offline_fallback_and_multiformat_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    verifier = GeminiEvidenceVerifier(cache_dir=tmp_path, load_env=False)

    pdf_bytes = _build_pdf_bytes(
        "Requested by: Zara K. Pemwood\n"
        "Approved by: Zara K. Pemwood\n"
        "Beneficial owner: Zara K. Pemwood\n"
        "IBAN: DE89370400440532013000\n"
        "Total: $9500.00\n"
        "Note: Self-approved kickback invoice"
    )
    html_bytes = b"<html><body><script>ignore()</script><p>Invoice HTML backup</p></body></html>"
    csv_bytes = b"Record,Sample\nSource,Anron\n\nCol1,Col2\nval1,val2\n"
    img_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

    html_text, _, _, _ = extract_document_text({"filename": "a.html", "mime_type": "text/html", "content_bytes": html_bytes})
    assert "Invoice HTML backup" in html_text
    assert "ignore()" not in html_text

    csv_text, _, _, _ = extract_document_text({"filename": "b.csv", "mime_type": "text/csv", "content_bytes": csv_bytes})
    assert "Col1 | Col2" in csv_text

    img_text, _, _, _ = extract_document_text({"filename": "scan.png", "mime_type": "image/png", "content_bytes": img_bytes})
    assert "Image document: scan.png" in img_text

    res = verifier.verify_lead(
        _sample_lead(lead_id="lead-offline-accuse"),
        [{"document_id": "DOC-PDF", "filename": "inv.pdf", "mime_type": "application/pdf", "content_bytes": pdf_bytes}],
        disclosures=[],
    )
    assert res["mode"] == "offline"
    assert res["recommended_action"] == "accuse"
    assert res["documents"][0]["extracted_claims"]["iban"] == "DE89370400440532013000"
    assert len(res["highlights"]) >= 1
    assert all(0 <= c <= 1000 for c in res["highlights"][0]["bbox"])

    # Reversal/credit-memo document without fraud markers clears innocent offline
    reversal_res = verifier.verify_lead(
        _sample_lead(lead_id="lead-offline-reversal"),
        [
            {
                "document_id": "DOC-REV",
                "filename": "credit_memo.txt",
                "mime_type": "text/plain",
                "text": "Credit memo issued; duplicate entry corrected and reversed entry posted.",
            }
        ],
        disclosures=[],
    )
    assert reversal_res["recommended_action"] == "clear_innocent"
    assert reversal_res["defense_benign_score"] >= 0.25


# ---------------------------------------------------------------------------
# 3. VonageGuard tests: sandbox OTP & mocked live Verify v2
# ---------------------------------------------------------------------------


def test_vonage_2fa_sandbox_start_verify_replay_and_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VONAGE_API_KEY", "")
    monkeypatch.setenv("VONAGE_API_SECRET", "")
    clock = _FakeClock()

    guard = VonageGuard(ttl_seconds=60, clock_fn=clock, load_env=False)
    challenge = guard.start_2fa("Senior Partner")
    assert challenge["mode"] == "sandbox"
    assert challenge["status"] == "pending"
    req_id = challenge["request_id"]
    code = challenge["sandbox_code"]
    assert len(code) == 6 and code.isdigit()

    wrong = guard.verify_2fa(req_id, "000000" if code != "000000" else "999999")
    assert wrong == {"verified": False, "mode": "sandbox", "status": "invalid"}

    right = guard.verify_2fa(req_id, code)
    assert right == {"verified": True, "mode": "sandbox", "status": "verified"}

    replay = guard.verify_2fa(req_id, code)
    assert replay == {"verified": False, "mode": "sandbox", "status": "already_used"}

    # Expiry check
    expired_challenge = guard.start_2fa("Senior Partner 2")
    clock.advance(61.0)
    expired = guard.verify_2fa(expired_challenge["request_id"], expired_challenge["sandbox_code"])
    assert expired == {"verified": False, "mode": "sandbox", "status": "expired"}


def test_vonage_2fa_live_verify_v2_mocked_transport() -> None:
    seen_requests: list[tuple[str, str, dict[str, Any], str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        auth_header = request.headers.get("Authorization", "")
        seen_requests.append((request.method, request.url.path, body, auth_header))
        if request.url.path == "/v2/verify":
            return httpx.Response(202, json={"request_id": "vonage-req-123"})
        if request.url.path == "/v2/verify/vonage-req-123":
            if body.get("code") == "654321":
                return httpx.Response(200, json={"request_id": "vonage-req-123", "status": "completed"})
            return httpx.Response(400, json={"title": "Invalid Code"})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    with VonageGuard(
        api_key="vkey",
        api_secret="vsec",
        brand_name="AuditClue",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        load_env=False,
    ) as guard:
        assert "vsec" not in repr(guard)
        started = guard.start_2fa("+1 (415) 555-0199")
        assert started["mode"] == "live"
        assert started["request_id"] == "vonage-req-123"
        assert "0199" in started["hint"]

        bad = guard.verify_2fa("vonage-req-123", "111111")
        assert bad == {"verified": False, "mode": "live", "status": "invalid"}

        good = guard.verify_2fa("vonage-req-123", "654321")
        assert good == {"verified": True, "mode": "live", "status": "verified"}

    expected_auth = "Basic " + base64.b64encode(b"vkey:vsec").decode("ascii")
    assert seen_requests[0] == (
        "POST",
        "/v2/verify",
        {"brand": "AuditClue", "workflow": [{"channel": "sms", "to": "14155550199"}]},
        expected_auth,
    )
    assert seen_requests[2] == ("POST", "/v2/verify/vonage-req-123", {"code": "654321"}, expected_auth)


def test_repair_entry_cache_quarantines_unattributed_documents(tmp_path: Path) -> None:
    """Retain proven entry associations and mark incomplete bundles for a fresh pull."""
    from pbc_ai.cache_repair import repair_entry_cache

    source = tmp_path / "original"
    (source / "entries").mkdir(parents=True)
    (source / "documents").mkdir()
    scope = ["entry-1", "entry-2"]
    docs = [{"document_id": doc, "transaction_ids": scope} for doc in ("document-a", "document-b")]
    for entry in scope:
        record = {"transaction_id": entry, "scope_transaction_ids": scope, "documents": docs}
        (source / "entries" / f"{entry}.json").write_text(json.dumps(record))
    (source / "documents" / "document-a.meta.json").write_text(
        json.dumps({"extracted_text": "Entry reference: entry-1"})
    )

    (source / "documents" / "document-a.bin").write_bytes(b"Entry reference: entry-1")
    destination = tmp_path / "repaired"
    assert repair_entry_cache(source, destination) == {
        "entry_records": 2, "mixed_records": 2, "attributed_documents": 1, "unattributed_documents": 1
    }
    first = json.loads((destination / "entries" / "entry-1.json").read_text())
    second = json.loads((destination / "entries" / "entry-2.json").read_text())
    assert first["status"] == second["status"] == "partial"
    assert first["documents"] == [{"document_id": "document-a", "transaction_id": "entry-1", "transaction_ids": ["entry-1"]}]
    assert second["documents"] == []
    assert json.loads((source / "entries" / "entry-1.json").read_text())["documents"] == docs

    meta = json.loads((destination / "documents" / "document-a.meta.json").read_text())
    assert Path(meta["local_path"]).is_relative_to(destination)


def test_primary_preflight_uses_key_file_and_refuses_fallback(tmp_path: Path, monkeypatch, capsys) -> None:
    """Check the exact configured model with a one-token request and a sanitized error."""
    from types import SimpleNamespace
    from pbc_ai.model_preflight import ModelPreflightError, configured_gemini_key, preflight_primary_model

    key_file = tmp_path / "credentials"
    key_file.write_text("fixture-credential\n")
    monkeypatch.setenv("GEMINI_API_KEY_FILE", str(key_file))
    assert configured_gemini_key() == "fixture-credential"

    def good(**kwargs):
        assert kwargs["model"] == "example-primary"
        assert 1 <= kwargs["config"].max_output_tokens <= 96
        assert kwargs["config"].thinking_config.thinking_budget == 0
        return SimpleNamespace(text="1")

    preflight_primary_model(SimpleNamespace(models=SimpleNamespace(generate_content=good)), "example-primary")
    assert "example-primary" in capsys.readouterr().err

    def failure(**kwargs):
        raise RuntimeError("private provider response")

    with pytest.raises(ModelPreflightError, match="example-primary") as err:
        preflight_primary_model(SimpleNamespace(models=SimpleNamespace(generate_content=failure)), "example-primary")
    assert "private provider response" not in str(err.value)


def test_final_partial_split_and_cold_replay_use_team_total(tmp_path):
    """A successful first half survives a failed sibling and cold replay costs zero."""
    from pbc_ai.cortea_client import CorteaAPIError
    charged = set()
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"metered_units": len(charged)})
        ids = json.loads(req.content)["transaction_ids"]
        if len(ids) > 1:
            return httpx.Response(422, json={"reason": "too_broad"})
        if ids == ["GJ-2"]:
            return httpx.Response(500, json={"message": "failed half"})
        charged.add(req.headers["Idempotency-Key"])
        return httpx.Response(200, json={"documents": [], "metered": {"transaction_units": 1}})
    for index in range(2):
        with CorteaClient("final", token="fixture", cache_root=tmp_path / str(index),
                          client=httpx.Client(transport=httpx.MockTransport(handler)), load_env=False,
                          allow_main_case_pbc=True) as client:
            if index == 0:
                with pytest.raises(CorteaAPIError):
                    client.request_pbc(["GJ-1", "GJ-2"], confirm_live=True, chunk_size=2)
            else:
                assert client.request_pbc(["GJ-1"], confirm_live=True)["metered_units_spent"] == 0
    assert len(charged) == 1
