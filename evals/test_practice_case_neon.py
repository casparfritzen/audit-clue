"""Exercise the Practice review through the Vertex SDK without network access."""

import json
from types import SimpleNamespace

import httpx
import pytest
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials

from evals import practice_case_neon, repo_vertex
from evals.hydrogen_intake_validation import IntakeError
from pbc_ai.config import GEMINI_FALLBACK_MODEL, GEMINI_PRIMARY_MODEL


@pytest.fixture
def packet():
    """Provide two different confirmed lines and the verified invoice link in the memo."""
    matches = [
        {
            "match_id": "invoice-match", "document_id": "invoice-document", "filename": "invoice.pdf",
            "document_type": "invoice", "entry_number": "GJ-2095-0000009", "line_id": "JEL-00000357",
            "reference": "IN182263", "posted_on": "2025-01-02", "amount_minor": 127341, "currency": "USD",
            "evidence": [{"label": "Amount", "page": 1, "text": "Total USD 1,273.41", "internal": "omit"}],
        },
        {
            "match_id": "statement-match", "document_id": "statement-document", "filename": "statement.pdf",
            "document_type": "bank_statement", "entry_number": "GJ-2095-0000399", "line_id": "JEL-00001222",
            "reference": "PAYREF-0318-00069", "posted_on": "2025-01-07", "amount_minor": 127341, "currency": "USD",
            "evidence": [{"label": "Payment reference", "page": 1, "text": "Reference PAYREF-0318-00069"}],
        },
    ]
    memo = "AP pymt - Ostiton Seals Inc inv IN182263"
    finding = {
        "conclusion": "reconciled",
        "summary": "The USD 1,273.41 payment was posted after the invoice and its ledger memo cites IN182263.",
        "citations": [{"match_id": m["match_id"], "text": m["evidence"][0]["text"]} for m in matches],
    }
    return matches, memo, finding


@pytest.fixture
def vertex(monkeypatch, tmp_path):
    """Inject a local transport while retaining the adapter's repo-identity selector."""
    project_root = tmp_path / "repo"
    requests = []
    delays = []
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(practice_case_neon, "time", SimpleNamespace(sleep=delays.append))

    def install(responses):
        """Serve the supplied provider responses in order and collect every request."""
        pending = iter(responses)

        def respond(request):
            """Record the wire request and return its programmed result."""
            requests.append(request)
            return next(pending)

        def create_client(root):
            """Build the EU Vertex v1 SDK client over a local mock transport."""
            assert root == project_root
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

        monkeypatch.setattr(repo_vertex, "create_repo_vertex_client", create_client)

    return SimpleNamespace(root=project_root, requests=requests, delays=delays, install=install)


def _provider_response(finding, version=GEMINI_PRIMARY_MODEL):
    """Return structured model content with optional provider version metadata."""
    payload = {"candidates": [{"content": {"parts": [{"text": json.dumps(finding)}], "role": "model"}}]}
    if version is not None:
        payload["modelVersion"] = version
    return httpx.Response(200, json=payload)


@pytest.mark.parametrize("conclusion", ["reconciled", "needs_review"])
def test_reads_only_confirmed_case_fields_through_eu_vertex(packet, vertex, conclusion):
    """Preserve either verified verdict and constrain the provider request to the case."""
    matches, memo, finding = packet
    finding["conclusion"] = conclusion
    vertex.install([_provider_response(finding)])

    assert practice_case_neon.read_case_with_neon(matches, memo, project_root=vertex.root) == {
        "model_version": GEMINI_PRIMARY_MODEL, **finding,
    }

    [request] = vertex.requests
    assert request.url.host == "aiplatform.eu.rep.googleapis.com"
    assert request.url.path == (
        "/v1/projects/audit-clue-offline/locations/eu/publishers/google/models/"
        f"{GEMINI_PRIMARY_MODEL}:generateContent"
    )
    body = json.loads(request.content)
    [content] = body["contents"]
    [part] = content["parts"]
    assert set(part) == {"text"}
    prompt_data = json.loads(part["text"])
    assert prompt_data["payment_memo"] == memo
    for actual, expected in zip(prompt_data["matches"], matches, strict=True):
        assert actual == {
            "match_id": expected["match_id"], "document_type": expected["document_type"],
            "entry_number": expected["entry_number"], "line_id": expected["line_id"],
            "reference": expected["reference"], "posted_on": expected["posted_on"],
            "amount_minor": expected["amount_minor"], "currency": expected["currency"],
            "evidence": [{"label": e["label"], "page": e["page"], "text": e["text"]} for e in expected["evidence"]],
        }
    generation = body["generationConfig"]
    assert generation["responseMimeType"] == "application/json"
    schema = generation["responseSchema"]
    assert schema["required"] == ["conclusion", "summary", "citations"]
    assert schema["properties"]["conclusion"]["enum"] == ["reconciled", "needs_review"]
    assert schema["properties"]["citations"]["items"]["required"] == ["match_id", "text"]


@pytest.mark.parametrize("version", [None, GEMINI_FALLBACK_MODEL, f"{GEMINI_PRIMARY_MODEL}-different"])
def test_requires_exact_provider_model(packet, vertex, version):
    """Reject valid-looking readings if the provider does not confirm exact Neon."""
    matches, memo, finding = packet
    vertex.install([_provider_response(finding, version)])

    with pytest.raises(IntakeError, match="expected Neon model") as rejected:
        practice_case_neon.read_case_with_neon(matches, memo, project_root=vertex.root)

    assert rejected.value.status == 502
    assert len(vertex.requests) == 1


@pytest.mark.parametrize("issue", ["wrong-match", "modified", "missing-match", "wrong-source"])
def test_requires_verbatim_quotes_from_both_matches(packet, vertex, issue):
    """Reject fabricated, misattributed, altered, or incomplete coverage."""
    matches, memo, finding = packet
    first, second = finding["citations"]
    if issue == "wrong-match":
        second["match_id"] = "different-match"
    elif issue == "modified":
        second["text"] = second["text"].lower()
    elif issue == "missing-match":
        finding["citations"][1] = first
    else:
        second["text"] = first["text"]
    vertex.install([_provider_response(finding)])

    with pytest.raises(IntakeError, match="verified quotes for both matches") as rejected:
        practice_case_neon.read_case_with_neon(matches, memo, project_root=vertex.root)

    assert rejected.value.status == 502


def test_rejects_invalid_review_shape(packet, vertex):
    """Reject missing summary content before treating the response as a review."""
    matches, memo, finding = packet
    finding["summary"] = " "
    vertex.install([_provider_response(finding)])

    with pytest.raises(IntakeError, match="invalid review") as rejected:
        practice_case_neon.read_case_with_neon(matches, memo, project_root=vertex.root)

    assert rejected.value.status == 502


@pytest.mark.parametrize("recover", [True, False])
def test_backoff_retries_only_exact_neon(packet, vertex, recover):
    """After two throttled requests, produce an exact Neon result or a safe retry message."""
    matches, memo, finding = packet

    def overloaded(code):
        """Provide an API failure with a private provider message."""
        return httpx.Response(code, json={"error": {"code": code, "message": "provider-private-detail"}})

    last_response = _provider_response(finding) if recover else overloaded(503)
    vertex.install([overloaded(429), overloaded(503), last_response])

    if recover:
        result = practice_case_neon.read_case_with_neon(matches, memo, project_root=vertex.root)
        assert result["conclusion"] == "reconciled"
    else:
        with pytest.raises(IntakeError, match="Neon is unavailable. Retry the Practice reading.") as rejected:
            practice_case_neon.read_case_with_neon(matches, memo, project_root=vertex.root)
        assert rejected.value.status == 503
        assert "provider-private-detail" not in str(rejected.value)

    assert vertex.delays == [1.5, 3.0]
    assert [request.url.path.split("/")[-1] for request in vertex.requests] == [f"{GEMINI_PRIMARY_MODEL}:generateContent"] * 3
