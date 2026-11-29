"""Run the Final driver against the loopback rehearsal API."""

import os
from dataclasses import replace
from urllib.parse import urlsplit

from dotenv import load_dotenv

from pbc_ai import final_run

ORIGIN = "http://127.0.0.1:8741"


def rehearsal_origin() -> str:
    """Resolve the loopback rehearsal origin, validating any port override stays on 127.0.0.1."""
    raw_port = os.environ.get("AUDIT_CLUE_REHEARSAL_PORT", "").strip()
    if not raw_port:
        return ORIGIN
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ValueError("AUDIT_CLUE_REHEARSAL_PORT must be an integer port.") from exc
    if not (1024 <= port <= 65535):
        raise ValueError("AUDIT_CLUE_REHEARSAL_PORT must be between 1024 and 65535.")
    return f"http://127.0.0.1:{port}"


def rehearsal_token() -> str:
    """Resolve the placeholder or loopback-registered bearer token for rehearsal calls."""
    return os.environ.get("AUDIT_CLUE_REHEARSAL_TOKEN", "").strip() or "rehearsal"


class RehearsalClient(final_run.CorteaClient):
    """Use a placeholder bearer and keep all Cortea requests on loopback."""

    def __init__(self, **kwargs):
        """Initialize the ordinary client with rehearsal-only credentials."""
        super().__init__(**kwargs, token=rehearsal_token(), load_env=False)

    def _build_url(self, path):
        """Reject any absolute API URL outside the configured loopback rehearsal origin."""
        url = super()._build_url(path)
        parsed = urlsplit(url)
        expected = urlsplit(rehearsal_origin())
        if (parsed.scheme, parsed.netloc) != (expected.scheme, expected.netloc):
            raise ValueError("The rehearsal client accepts only the loopback rehearsal API.")
        return url


def main():
    """Supply the API origin missing from the Final driver's CLI and env config."""
    load_config = final_run.load_final_config
    origin = rehearsal_origin()

    def rehearsal_config(**kwargs):
        """Require Final dataset semantics and isolate the live API origin."""
        if kwargs["dataset"] != "final" or kwargs["local_case_dir"] is not None:
            raise ValueError("Use --dataset final without --local-case.")
        return replace(load_config(**kwargs), base_url=origin)

    env_path = os.environ.get("AUDIT_CLUE_ENV_PATH")
    if env_path:
        load_dotenv(env_path, override=False)
    final_run._maybe_load_dotenv()
    os.environ["ALLOW_MAIN_CASE_PBC"] = "true"
    final_run.load_final_config = rehearsal_config
    final_run.CorteaClient = RehearsalClient
    return final_run.main()


if __name__ == "__main__":
    raise SystemExit(main())
