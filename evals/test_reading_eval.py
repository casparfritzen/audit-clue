"""Verify the reader's legacy cache and EU Vertex requests without network calls."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials

from evals import reading_eval, repo_vertex

NEON = "gemini-4-neon"
DOC_TEXT = "Invoice BBH-42 was paid on 2026-11-28."
LEAD = {"lead_id": "synthetic-lead", "typologies": ["payment"]}


@pytest.fixture
def cached_packet(monkeypatch, tmp_path):
    """Write a cache entry using the original S3 filename and payload."""
    cache_dir = tmp_path / "readings"
    cache_dir.mkdir()
    cache_path = cache_dir / "gemini-4-neon_9157be2f52744de3891bb17a.json"
    cache_path.write_text(
        json.dumps({"payload": {"summary": "Legacy summary"}, "used_model": NEON, "latency_s": 4}),
        encoding="utf-8",
    )
    monkeypatch.setattr(reading_eval, "EVAL_CACHE_DIR", cache_dir)
    monkeypatch.setattr(reading_eval, "GENAI_AUDIT_LOG", tmp_path / "audit.jsonl")
    docs = reading_eval._prepare_documents(
        [{"document_id": "DOC-SYNTH", "filename": "invoice.txt", "mime_type": "text/plain", "raw_text": DOC_TEXT}]
    )
    return docs, cache_path


def test_cache_replays_without_project_and_force_requires_explicit_root(monkeypatch, cached_packet):
    """Replay an existing reading, then reject an API key alone on a forced run."""
    docs, cache_path = cached_packet
    monkeypatch.delenv("AUDIT_CLUE_INTAKE_PROJECT_ROOT", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "unused-test-value")

    payload, model, latency, cached = reading_eval.run_gemini_reading(model=NEON, lead=LEAD, docs=docs)

    assert payload.summary == "Legacy summary"
    assert (model, latency, cached) == (NEON, 4.0, True)
    with pytest.raises(RuntimeError, match="AUDIT_CLUE_INTAKE_PROJECT_ROOT"):
        reading_eval.run_gemini_reading(model=NEON, lead=LEAD, docs=docs, no_cache=True)
    assert json.loads(cache_path.read_text())["payload"]["summary"] == "Legacy summary"


def test_forced_reading_retries_and_falls_back_in_one_repo_vertex_client(monkeypatch, cached_packet, tmp_path):
    """Exercise the SDK's EU v1 JSON request and provider model metadata."""
    docs, cache_path = cached_packet
    project_root = tmp_path / "repo"
    provider_version = "gemini-4-hydrogen-test"
    monkeypatch.setenv("AUDIT_CLUE_INTAKE_PROJECT_ROOT", str(project_root))
    roots: list[Path] = []
    requests: list[httpx.Request] = []
    delays: list[float] = []

    def respond(request):
        """Report Neon overloads and return a structured Hydrogen response."""
        requests.append(request)
        if f"/{NEON}:" in request.url.path:
            return httpx.Response(503, json={"error": {"code": 503, "status": "UNAVAILABLE"}})
        payload = {
            "summary": "Live summary",
            "quotes": [{"document_id": "DOC-SYNTH", "text": DOC_TEXT, "supports": "scheme"}],
        }
        return httpx.Response(
            200,
            json={
                "modelVersion": provider_version,
                "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}], "role": "model"}}],
            },
        )

    def create_client(root):
        """Create a Vertex SDK client whose transport handles every request locally."""
        roots.append(root)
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
    monkeypatch.setattr(reading_eval, "time", SimpleNamespace(sleep=delays.append, perf_counter=time.perf_counter))

    payload, model, _latency, cached = reading_eval.run_gemini_reading(
        model=NEON, lead=LEAD, docs=docs, no_cache=True
    )

    assert roots == [project_root]
    assert delays == [1.5, 3.0]
    assert [request.url.path.split("/")[-1] for request in requests] == [
        f"{NEON}:generateContent",
        f"{NEON}:generateContent",
        f"{NEON}:generateContent",
        f"{reading_eval.FALLBACK_MODEL}:generateContent",
    ]
    for request in requests:
        assert request.url.host == "aiplatform.eu.rep.googleapis.com"
        assert request.url.path.startswith("/v1/projects/audit-clue-offline/locations/eu/")
        generation = json.loads(request.content)["generationConfig"]
        assert generation["responseMimeType"] == "application/json"
        properties = generation["responseSchema"]["properties"]
        assert properties["named_actor_name"]["nullable"] is True
        assert properties["quotes"]["items"]["properties"]["supports"]["enum"] == ["actor", "scheme", "innocent"]
    assert payload.quotes[0].text == DOC_TEXT
    assert (model, cached) == (provider_version, False)
    assert json.loads(cache_path.read_text())["used_model"] == provider_version
    assert json.loads(reading_eval.GENAI_AUDIT_LOG.read_text())["provider_model_version"] == provider_version


@pytest.mark.parametrize("metadata_project", ["audit-clue-repo-test", "other-google-project"])
def test_cloud_vertex_uses_pinned_metadata_identity(monkeypatch, metadata_project):
    """A project mismatch blocks token requests and ambient credentials play no part."""
    project = "audit-clue-repo-test"
    account = "workbench@audit-clue-repo-test.iam.gserviceaccount.com"
    monkeypatch.setenv("K_SERVICE", "audit-clue-workbench")
    monkeypatch.setenv(repo_vertex.VERTEX_RUNTIME_PROJECT_ENV, project)
    monkeypatch.setenv(repo_vertex.VERTEX_RUNTIME_ACCOUNT_ENV, account)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/not-used")
    requests = []
    fake_token = "synthetic-token"
    responses = {
        "/computeMetadata/v1/project/project-id": {"text": metadata_project},
        "/computeMetadata/v1/instance/service-accounts/default/email": {"text": account},
        "/computeMetadata/v1/instance/service-accounts/default/token": {"json": {"access_token": fake_token}},
    }

    def metadata_response(request):
        """Serve pinned projected identity and credentials through the actual metadata path."""
        requests.append(request.url.path)
        assert request.url.host == "169.254.169.254"
        assert request.headers["Metadata-Flavor"] == "Google"
        return httpx.Response(200, headers={"Metadata-Flavor": "Google"}, **responses[request.url.path])

    def metadata_client(**kwargs):
        """Intercept only the metadata client with no runtime network."""
        assert not kwargs["trust_env"]
        return httpx.Client(transport=httpx.MockTransport(metadata_response), **kwargs)

    monkeypatch.setattr(repo_vertex, "httpx", SimpleNamespace(Client=metadata_client))
    monkeypatch.setattr(repo_vertex, "_vertex_client", lambda identifier, token: (identifier, token))
    if metadata_project == project:
        assert repo_vertex.create_workbench_vertex_client() == (project, fake_token)
        assert requests == list(responses)
    else:
        with pytest.raises(RuntimeError, match="project does not match"):
            repo_vertex.create_workbench_vertex_client()
        assert requests == ["/computeMetadata/v1/project/project-id"]
