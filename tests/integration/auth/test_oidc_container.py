"""Verify the code flow against a digest-pinned disposable OIDC provider."""

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from time import monotonic, sleep

import httpx
import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.auth.oidc_provider import CALLBACK_PATH
from markweave.config import Settings
from markweave.http.routers.oidc import BASE_PATH
from tests.integration.auth.test_oidc import APP, settings

IMAGE = (
    "ghcr.io/navikt/mock-oauth2-server:7.0.2"
    "@sha256:0eb04c3e570673052083184f3e2de7f3cf20db32a4495fbfa20ecb657288db18"
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_docker,
    pytest.mark.light_coverage,
]


@pytest.fixture
def issuer() -> Iterator[str]:
    configuration = {
        "interactiveLogin": False,
        "tokenCallbacks": [
            {
                "issuerId": "default",
                "requestMappings": [
                    {
                        "requestParam": "code",
                        "match": "*",
                        "claims": {"aud": "markweave", "groups": ["admins"]},
                    }
                ],
            }
        ],
    }
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "--detach",
            "--rm",
            "--publish",
            "127.0.0.1::8080",
            "--env",
            "JSON_CONFIG=" + json.dumps(configuration),
            IMAGE,
        ],
        text=True,
        timeout=120,
    ).strip()
    try:
        binding = subprocess.check_output(
            ["docker", "port", container, "8080/tcp"], text=True, timeout=15
        ).strip()
        address = f"http://{binding}/default"
        deadline = monotonic() + 30
        while monotonic() < deadline:
            try:
                response = httpx.get(
                    address + "/.well-known/openid-configuration", timeout=1
                )
                if response.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            sleep(0.25)
        else:
            pytest.fail("The mock OIDC provider did not become ready")
        yield address
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=True, timeout=15)


def test_pinned_provider_completes_browser_code_flow(
    tmp_path: Path, issuer: str
) -> None:
    config = settings_for_provider(tmp_path, issuer)
    with TestClient(create_app(config), base_url=APP) as client:
        start = client.get(BASE_PATH + "/login", follow_redirects=False)
        assert start.status_code == 303
        assert start.headers["location"].startswith(issuer + "/authorize?")
        grant = httpx.get(start.headers["location"], timeout=5, follow_redirects=False)
        assert grant.is_redirect
        authorization = grant.headers["location"]
        assert authorization.startswith(APP + CALLBACK_PATH + "?")
        response = client.get(authorization, follow_redirects=False)
        assert response.headers["location"] == "/convert"
        assert client.get("/api/v1/session").json()["role"] == "admin"
        assert (
            client.get(authorization, follow_redirects=False).headers["location"]
            == "/login?sso=failed"
        )


def settings_for_provider(path: Path, issuer: str) -> Settings:
    config = settings(path, insecure_evaluation_mode=True)
    return type(config).model_validate({**config.model_dump(), "oidc_issuer": issuer})
