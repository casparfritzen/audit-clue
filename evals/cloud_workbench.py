"""Serve the production workbench and its existing API from one Cloud Run service."""

import os
import re
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from starlette.staticfiles import StaticFiles

_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
_HOST_ENV = "AUDIT_CLUE_SHARED_HOSTS"
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_RUN_ORIGIN = re.compile(rf"https://((?:{_DNS_LABEL}\.)+run\.app)", re.ASCII)


def _shared_hosts() -> tuple[str, ...]:
    """Require explicitly configured HTTPS Cloud Run origins and return their hosts."""
    if not os.environ.get("K_SERVICE", "").strip():
        raise RuntimeError("The hosted workbench requires the Cloud Run K_SERVICE environment.")
    hosts = []
    for origin in os.environ.get(_HOST_ENV, "").split(","):
        match = _RUN_ORIGIN.fullmatch(origin.strip().lower())
        if match is None or len(match[1]) > 253:
            raise RuntimeError(f"{_HOST_ENV} must list comma-separated HTTPS Cloud Run origins.")
        hosts.append(match[1])
    return tuple(dict.fromkeys(hosts))


def create_app() -> FastAPI:
    """Mount the finished frontend after the normal workbench's API routes."""
    hosts = _shared_hosts()
    if not (_DIST / "index.html").is_file():
        raise RuntimeError("Build the production frontend before starting the hosted workbench.")

    from backend.main import app

    app.state.intake_shared_hosts = hosts
    app.mount("/", StaticFiles(directory=_DIST, html=True), name="workbench")
    return app


def main() -> None:
    """Listen on the container port with one worker and no forwarded-header trust."""
    port = int(os.environ.get("PORT", "8080"))
    if not 1 <= port <= 65535:
        raise RuntimeError("PORT must be between 1 and 65535.")
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=port,
        workers=1,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
