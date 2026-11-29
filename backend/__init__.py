"""Aikido-hardened FastAPI Workbench backend for Audit Clue."""

from __future__ import annotations

from typing import Any

__all__ = ["create_app", "get_app"]


def create_app() -> Any:
    """Lazily import and return the FastAPI application instance."""
    from backend.main import app

    return app


def get_app() -> Any:
    """Return the singleton FastAPI application instance."""
    return create_app()
