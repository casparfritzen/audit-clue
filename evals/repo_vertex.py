"""Use the repository's isolated gcloud login or its pinned Cloud Run identity for Vertex."""

from __future__ import annotations

import configparser
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from dotenv import dotenv_values

if TYPE_CHECKING:
    from google import genai

REPO_GOOGLE_PROJECT_ROOT_ENV = "AUDIT_CLUE_INTAKE_PROJECT_ROOT"
VERTEX_RUNTIME_PROJECT_ENV = "AUDIT_CLUE_VERTEX_RUNTIME_PROJECT"
VERTEX_RUNTIME_ACCOUNT_ENV = "AUDIT_CLUE_VERTEX_RUNTIME_ACCOUNT"
_METADATA_URL = "http://169.254.169.254/computeMetadata/v1/"


def configured_project_root() -> Path | None:
    """Return the explicit repo root shared by the workbench model clients."""
    value = os.environ.get(REPO_GOOGLE_PROJECT_ROOT_ENV, "").strip()
    return Path(value) if value else None


def _runtime_identity() -> tuple[str, str] | None:
    """Return the explicit project and workload identity only in Cloud Run."""
    project = os.environ.get(VERTEX_RUNTIME_PROJECT_ENV, "").strip()
    account = os.environ.get(VERTEX_RUNTIME_ACCOUNT_ENV, "").strip()
    if os.environ.get("K_SERVICE") and project and account:
        return project, account
    return None


def repo_vertex_configured() -> bool:
    """Report whether a local or Cloud Run project is explicitly selected."""
    return configured_project_root() is not None or _runtime_identity() is not None


def _repo_path(project_root: Path, relative_path: str) -> Path:
    """Resolve a known location and reject paths outside the supplied root."""
    try:
        path = (project_root / relative_path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise RuntimeError(f"Missing or invalid repo Vertex path: {relative_path}.") from None
    if not path.is_relative_to(project_root):
        raise RuntimeError(f"Repo Vertex path escapes the project root: {relative_path}.")
    return path


def _verified_identity(env_path: Path, config_path: Path) -> tuple[str, str]:
    """Match the two file-sourced identity fields before gcloud can read credentials."""
    config = configparser.ConfigParser(interpolation=None)
    try:
        expected = dotenv_values(env_path, interpolate=False)
        with config_path.open(encoding="utf-8") as config_file:
            config.read_file(config_file)
    except (OSError, UnicodeError, configparser.Error):
        raise RuntimeError("Could not read the repo Vertex identity configuration.") from None

    project = expected.get("GCP_PROJECT_ID") or ""
    account = expected.get("GCP_HACKATHON_EMAIL") or ""
    if not (
        re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+%-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", account)
    ):
        raise RuntimeError("Repo .env needs a valid GCP_PROJECT_ID and GCP_HACKATHON_EMAIL.")
    if config.get("core", "project", fallback="") != project:
        raise RuntimeError("Repo gcloud default project does not match GCP_PROJECT_ID.")
    if config.get("core", "account", fallback="") != account:
        raise RuntimeError("Repo gcloud default account does not match GCP_HACKATHON_EMAIL.")
    credential_overrides = (
        "access_token_file",
        "credential_file_override",
        "impersonate_service_account",
    )
    if any(config.get("auth", option, fallback="") for option in credential_overrides):
        raise RuntimeError("Repo gcloud default configuration overrides the selected credentials.")
    return project, account


def _access_token(gcloud: Path, cloud_config: Path, project: str, account: str) -> str:
    """Read the short-lived token from stdout with a restricted child environment."""
    try:
        result = subprocess.run(
            [
                str(gcloud),
                "--quiet",
                "--configuration=default",
                f"--account={account}",
                f"--project={project}",
                "auth",
                "print-access-token",
            ],
            env={
                "PATH": os.environ.get("PATH", os.defpath),
                "CLOUDSDK_CONFIG": str(cloud_config),
                "CLOUDSDK_PYTHON": sys.executable,
                "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
                "CLOUDSDK_CORE_DISABLE_PROMPTS": "true",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise RuntimeError("Repo gcloud could not issue an access token.") from None
    token = result.stdout.strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        raise RuntimeError("Repo gcloud returned an invalid access token.")
    return token


def create_repo_vertex_client(project_root: Path) -> genai.Client:
    """Build an EU Vertex v1 client for a short run with the repo's temporary token."""
    try:
        root = project_root.resolve(strict=True)
    except (OSError, RuntimeError):
        raise RuntimeError("Could not resolve the repo Vertex project root.") from None
    env_path = _repo_path(root, ".env")
    cloud_config = _repo_path(root, ".gcloud")
    config_path = _repo_path(root, ".gcloud/configurations/config_default")
    gcloud = _repo_path(root, ".gcloud-sdk/bin/gcloud")
    if not (env_path.is_file() and cloud_config.is_dir() and config_path.is_file()):
        raise RuntimeError("Repo Vertex identity configuration has an invalid file type.")
    if not gcloud.is_file() or not os.access(gcloud, os.X_OK):
        raise RuntimeError("Repo gcloud is not an executable file.")

    project, account = _verified_identity(env_path, config_path)
    token = _access_token(gcloud, cloud_config, project, account)
    return _vertex_client(project, token)


def _vertex_client(project: str, token: str) -> genai.Client:
    """Create the same EU Vertex v1 client for either verified identity."""
    from google import genai
    from google.genai import types
    from google.genai.client import DebugConfig
    from google.oauth2.credentials import Credentials

    return genai.Client(
        vertexai=True,
        project=project,
        location="eu",
        credentials=Credentials(token=token),
        debug_config=DebugConfig(client_mode=None),
        http_options=types.HttpOptions(
            api_version="v1", base_url="https://aiplatform.eu.rep.googleapis.com/"
        ),
    )


def _runtime_token(project: str, account: str) -> str:
    """Check project and service account at the Cloud Run metadata endpoint before requesting a token."""
    with httpx.Client(base_url=_METADATA_URL, timeout=3.0, trust_env=False) as metadata:
        def read(path: str) -> httpx.Response:
            """Require a response from the Google workload metadata service."""
            response = metadata.get(path, headers={"Metadata-Flavor": "Google"})
            response.raise_for_status()
            if response.headers.get("Metadata-Flavor") != "Google":
                raise RuntimeError("Cloud Run metadata could not be verified.")
            return response

        if read("project/project-id").text.strip() != project:
            raise RuntimeError("Cloud Run project does not match the configured Vertex project.")
        if read("instance/service-accounts/default/email").text.strip() != account:
            raise RuntimeError("Cloud Run service account does not match the configured Vertex account.")
        token = read("instance/service-accounts/default/token").json().get("access_token")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            raise RuntimeError("Cloud Run returned an invalid access token.")
        return token


def create_workbench_vertex_client(project_root: Path | None = None) -> genai.Client:
    """Select the explicit local project or the verified Cloud Run workload identity."""
    identity = _runtime_identity()
    if identity is not None:
        project, account = identity
        return _vertex_client(project, _runtime_token(project, account))

    root = project_root if project_root is not None else configured_project_root()
    if root is None:
        raise RuntimeError("Set AUDIT_CLUE_INTAKE_PROJECT_ROOT for local Gemini requests.")
    return create_repo_vertex_client(root)
