"""Exercise exact-model Gemini requests and receipts without credentials or network access."""

from types import SimpleNamespace

import pytest

from evals import reading_eval as reader


@pytest.fixture
def read(tmp_path, monkeypatch):
    """Build a minimal reader input with memoized responses isolated in tmp_path."""
    monkeypatch.setattr(reader, "EVAL_CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(reader, "GENAI_AUDIT_LOG", tmp_path / "genai.jsonl")

    def fail_dotenv():
        """Fail if an injected-client run consults ambient credentials."""
        pytest.fail("Ambient credential lookup.")

    monkeypatch.setattr(reader, "_load_dotenv_if_needed", fail_dotenv)

    def run(generate_content, **options):
        """Call the real reader with an injected fake Gemini client."""
        return reader.run_gemini_reading(
            model=reader.NEON_MODEL,
            lead={"lead_id": "example"},
            docs=[{"document_id": "source", "extracted_text": "Held evidence."}],
            genai_client=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)),
            **options,
        )

    return run


def test_exact_read_ignores_fallback_cache_and_sets_low_thinking(read, tmp_path):
    """Require a fresh attested Neon response despite an existing cached fallback."""
    requests = []

    def generate_content(*, model, config, **_):
        """Simulate a normal fallback, followed by an exact Neon response."""
        requests.append((model, config.thinking_config))
        if len(requests) == 1:
            raise RuntimeError("unsupported model")
        return SimpleNamespace(model_version=model, text='{"summary":"Evidence reviewed."}')

    assert read(generate_content)[1] == reader.FALLBACK_MODEL
    before = {p: p.read_bytes() for p in tmp_path.glob("**/*") if p.is_file()}
    payload, model, _, cached = read(generate_content, exact_model=True)
    after = {p: p.read_bytes() for p in tmp_path.glob("**/*") if p.is_file()}

    assert before == after
    assert payload.summary == "Evidence reviewed."
    assert model == reader.NEON_MODEL
    assert not cached
    assert [model for model, _ in requests] == [reader.NEON_MODEL, reader.FALLBACK_MODEL, reader.NEON_MODEL]
    assert requests[-1][1].thinking_level == "LOW"
    assert requests[-1][1].thinking_budget is None


@pytest.mark.parametrize(("fields", "message"), [
    ({}, "did not return"),
    ({"model_version": reader.FALLBACK_MODEL}, "differs"),
    ({"model_version": "models/" + reader.NEON_MODEL}, "differs"),
])
def test_exact_read_requires_exact_provider_model_version(read, fields, message):
    """Missing attestations and aliases fail without a fallback or retry."""
    models = []

    def generate_content(*, model, **_):
        """Report the test's provider attestation independently of the request."""
        models.append(model)
        return SimpleNamespace(**fields, text='{"summary":"Evidence reviewed."}')

    with pytest.raises(reader.ExactModelReadingError, match=message):
        read(generate_content, exact_model=True)
    assert models == [reader.NEON_MODEL]


def test_exact_read_retries_only_requested_model_and_redacts_provider_errors(read, monkeypatch, tmp_path):
    """Transient failures stay on Neon and stop after the configured retry count."""
    models = []
    delays = []

    def generate_content(*, model, **_):
        """Simulate a provider failure whose message contains private material."""
        models.append(model)
        raise RuntimeError("503 private provider detail")

    monkeypatch.setattr(reader.time, "sleep", delays.append)
    with pytest.raises(reader.ExactModelReadingError, match="Gemini remained unavailable") as raised:
        read(generate_content, exact_model=True)
    assert "private provider detail" not in str(raised.value)
    assert models == [reader.NEON_MODEL] * reader.GEMINI_MAX_RETRIES
    assert delays == [reader.GEMINI_BACKOFF_BASE_SECONDS * (2 ** n) for n in range(reader.GEMINI_MAX_RETRIES - 1)]
    assert not list(tmp_path.iterdir())


def test_exact_read_invalid_payload_cannot_trigger_retry_or_leak(read):
    """A malformed reading may contain provider or evidence text and stays private."""
    models = []

    def generate_content(*, model, **_):
        """Return invalid JSON with text that resembles a transient error."""
        models.append(model)
        return SimpleNamespace(model_version=model, text="503 private reading detail")

    with pytest.raises(reader.ExactModelReadingError, match="valid reading payload") as raised:
        read(generate_content, exact_model=True)
    assert "private reading detail" not in str(raised.value)
    assert models == [reader.NEON_MODEL]
