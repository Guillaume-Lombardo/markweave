"""Helpers for tests that inspect the application behind an HTTP client."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


def fastapi_app(client: TestClient) -> FastAPI:
    """Return the concrete application from Starlette's generic ASGI client."""
    app = client.app
    assert isinstance(app, FastAPI)
    return app
