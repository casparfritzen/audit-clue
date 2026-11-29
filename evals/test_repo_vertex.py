"""Exercise repository-scoped Vertex authentication without live credentials."""

import json
import os
import sys
from pathlib import Path

import google.auth
from google import genai
import httpx
import pytest

from evals import repo_vertex


PROJECT = "event-project-123"
ACCOUNT = "event-user@example.invalid"
TOKEN = "fixture-access-token"
CONFIG = ".gcloud/configurations/config_default"
GCLOUD = ".gcloud-sdk/bin/gcloud"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Install an isolated gcloud configuration and an executable CLI double."""
    root = tmp_path / "repo"
    config_path = root / CONFIG
    config_path.parent.mkdir(parents=True)
    config_path.write_text(f"[core]\nproject = {PROJECT}\naccount = {ACCOUNT}\n")
    (root / ".gcloud/active_config").write_text("personal\n")
    config_path.with_name("config_personal").write_text(
        "[core]\nproject = personal-project\naccount = personal@example.invalid\n"
    )
    (root / ".env").write_text(
        f'GCP_PROJECT_ID="{PROJECT}"\nGCP_HACKATHON_EMAIL={ACCOUNT}\n'
    )
    cli = root / GCLOUD
    cli.parent.mkdir(parents=True)
    cli.write_text(
        '#!/bin/sh\nexec "$CLOUDSDK_PYTHON" - "$@" <<\'PY\'\n'
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "config = Path(os.environ['CLOUDSDK_CONFIG'])\n"
        "(config / 'invocation.json').write_text(json.dumps({\n"
        "    'args': sys.argv[1:], 'keys': sorted(os.environ),\n"
        "    'flags': {key: value for key, value in os.environ.items()\n"
        "              if key in {'CLOUDSDK_CONFIG', 'CLOUDSDK_PYTHON', 'PATH',\n"
        "                         'CLOUDSDK_CORE_DISABLE_FILE_LOGGING',\n"
        "                         'CLOUDSDK_CORE_DISABLE_PROMPTS'}},\n"
        "}))\n"
        f"print({TOKEN!r})\n"
        "PY\n"
    )
    cli.chmod(0o700)
    return root


def test_uses_verified_repo_configuration_and_vertex_v1(repo, monkeypatch):
    """Verify the subprocess boundary and the SDK's outgoing OAuth request."""
    monkeypatch.setenv("GCP_PROJECT_ID", "personal-project")
    monkeypatch.setenv("GCP_HACKATHON_EMAIL", "personal@example.invalid")
    monkeypatch.setenv("CLOUDSDK_CONFIG", "/personal/gcloud")
    monkeypatch.setenv("CLOUDSDK_CORE_ACCOUNT", "personal@example.invalid")
    monkeypatch.setenv("CLOUDSDK_AUTH_ACCESS_TOKEN", "ambient-token")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/personal/adc")
    monkeypatch.setenv("GOOGLE_API_KEY", "ambient-key")
    monkeypatch.setenv("GEMINI_API_KEY", "ambient-key")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "personal-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    monkeypatch.setenv("GOOGLE_VERTEX_BASE_URL", "https://untrusted.example.invalid/")
    monkeypatch.setenv("GOOGLE_GENAI_API_VERSION", "v1beta1")
    monkeypatch.setenv("GOOGLE_GENAI_CLIENT_MODE", "replay")

    def reject_adc(*args, **kwargs):
        """Prove the SDK can send the request without consulting ADC."""
        pytest.fail("Vertex client tried to use ADC")

    def handle_request(request: httpx.Request) -> httpx.Response:
        """Return a canned model response after checking the request."""
        assert request.url.host == "aiplatform.eu.rep.googleapis.com"
        assert request.url.path == (
            f"/v1/projects/{PROJECT}/locations/eu/publishers/google/models/"
            "fixture-model:generateContent"
        )
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert "x-goog-api-key" not in request.headers
        assert not request.url.query
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "fixture response"}]}}]},
        )

    client_class = genai.Client

    def use_mock_transport(**kwargs):
        """Attach a local HTTP transport while preserving the supplied options."""
        kwargs["http_options"].client_args = {"transport": httpx.MockTransport(handle_request)}
        return client_class(**kwargs)

    monkeypatch.setattr(google.auth, "default", reject_adc)
    monkeypatch.setattr(genai, "Client", use_mock_transport)
    with repo_vertex.create_repo_vertex_client(repo) as client:
        result = client.models.generate_content(model="fixture-model", contents="fixture input")
        assert result.text == "fixture response"

    invocation = json.loads((repo / ".gcloud/invocation.json").read_text())
    assert invocation["args"] == [
        "--quiet",
        "--configuration=default",
        f"--account={ACCOUNT}",
        f"--project={PROJECT}",
        "auth",
        "print-access-token",
    ]
    assert invocation["flags"] == {
        "CLOUDSDK_CONFIG": str(repo / ".gcloud"),
        "CLOUDSDK_PYTHON": sys.executable,
        "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
        "CLOUDSDK_CORE_DISABLE_PROMPTS": "true",
        "PATH": os.environ["PATH"],
    }
    assert set(invocation["keys"]) <= set(invocation["flags"]) | {
        "PWD", "LC_CTYPE", "SHLVL", "__CF_USER_TEXT_ENCODING"
    }


@pytest.mark.parametrize(
    ("project", "account", "expected_error"),
    [
        ("personal-project", ACCOUNT, "default project does not match"),
        (PROJECT, "personal@example.invalid", "default account does not match"),
    ],
)
def test_refuses_mismatched_default_before_invoking_cli(repo, project, account, expected_error):
    """A personal project or account stops authentication before gcloud runs."""
    (repo / CONFIG).write_text(f"[core]\nproject = {project}\naccount = {account}\n")
    with pytest.raises(RuntimeError, match=expected_error):
        repo_vertex.create_repo_vertex_client(repo)
    assert not (repo / ".gcloud/invocation.json").exists()


def test_does_not_interpolate_expected_identity_from_environment(repo, monkeypatch):
    """Expected identity must be supplied as literal root .env values."""
    monkeypatch.setenv("PERSONAL_ACCOUNT", ACCOUNT)
    (repo / ".env").write_text(
        f"GCP_PROJECT_ID={PROJECT}\nGCP_HACKATHON_EMAIL=${{PERSONAL_ACCOUNT}}\n"
    )
    with pytest.raises(RuntimeError, match="needs a valid GCP_PROJECT_ID"):
        repo_vertex.create_repo_vertex_client(repo)
    assert not (repo / ".gcloud/invocation.json").exists()


def test_refuses_configuration_credential_override(repo):
    """A matching core account cannot hide another credential source."""
    with (repo / CONFIG).open("a") as config:
        config.write("[auth]\ncredential_file_override = /personal/credentials.json\n")
    with pytest.raises(RuntimeError, match="overrides the selected credentials"):
        repo_vertex.create_repo_vertex_client(repo)
    assert not (repo / ".gcloud/invocation.json").exists()


@pytest.mark.parametrize("relative_path", [".env", CONFIG, GCLOUD])
def test_refuses_paths_outside_repo(repo, relative_path):
    """Reject an escaping file symlink before a token can be requested."""
    source = repo / relative_path
    target = repo.parent / "outside"
    source.rename(target)
    source.symlink_to(target)
    with pytest.raises(RuntimeError, match="path escapes the project root"):
        repo_vertex.create_repo_vertex_client(repo)
    assert not (repo / ".gcloud/invocation.json").exists()


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("printf 'sensitive-cli-error\n' >&2\nexit 1\n", "could not issue an access token"),
        ("exit 0\n", "returned an invalid access token"),
        ("printf 'two lines\nunexpected\n'\n", "returned an invalid access token"),
    ],
)
def test_token_errors_do_not_expose_output(repo, script, message, capsys):
    """Reject missing or malformed tokens and suppress command diagnostics."""
    (repo / GCLOUD).write_text("#!/bin/sh\n" + script)
    with pytest.raises(RuntimeError, match=message) as error:
        repo_vertex.create_repo_vertex_client(repo)
    assert "sensitive-cli-error" not in str(error.value)
    assert capsys.readouterr() == ("", "")
