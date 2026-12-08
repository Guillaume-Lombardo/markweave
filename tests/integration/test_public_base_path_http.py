"""A real Uvicorn boundary serves Markweave below a public path prefix."""

from __future__ import annotations

from http.cookies import SimpleCookie
from pathlib import Path

import httpx
import pytest

from markweave.config import Settings
from tests.integration.auth.test_http_session import running_server
from tests.settings import template_settings

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]

PASSWORD = "admin-" + "password"
PREFIX = "/markweave"


def _settings(tmp_path: Path, base_path: str = PREFIX) -> Settings:
    return Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password=PASSWORD,
        storage_profile="standalone",
        standalone_data_directory=tmp_path,
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
        public_base_path=base_path,
    )


def _cookies(response: httpx.Response) -> dict[str, dict[str, str]]:
    parsed: dict[str, dict[str, str]] = {}
    for header in response.headers.get_list("set-cookie"):
        cookie = SimpleCookie()
        cookie.load(header)
        for name, morsel in cookie.items():
            parsed[name] = {"value": morsel.value, "path": morsel["path"]}
    return parsed


@pytest.mark.parametrize("login_path", [f"{PREFIX}/api/v1/login", "/api/v1/login"])
def test_prefixed_session_cookies_stay_below_the_prefix_in_both_proxy_modes(
    tmp_path: Path, login_path: str
) -> None:
    with (
        running_server(_settings(tmp_path)) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        login = client.post(
            login_path,
            headers={"Origin": origin},
            json={"username": "admin", "password": PASSWORD},
        )
        cookies = _cookies(login)
        session = cookies["md_converter_session"]["value"]
        session_headers = {"Cookie": f"md_converter_session={session}"}
        forwarded = client.get(f"{PREFIX}/api/v1/session", headers=session_headers)
        stripped = client.get("/api/v1/session", headers=session_headers)
        logout = client.post(
            f"{PREFIX}/api/v1/logout",
            headers={**session_headers, "X-CSRF-Token": login.json()["csrf_token"]},
        )

    assert login.status_code == 200
    assert set(cookies) == {"md_converter_session", "__Secure-md_converter_csrf"}
    assert {cookie["path"] for cookie in cookies.values()} == {PREFIX}
    assert "__Host-md_converter_csrf" not in login.headers.get("set-cookie", "")
    assert forwarded.status_code == stripped.status_code == 200
    assert logout.status_code == 204
    assert {cookie["path"] for cookie in _cookies(logout).values()} == {PREFIX}


def test_prefixed_login_still_rejects_a_foreign_origin(tmp_path: Path) -> None:
    with (
        running_server(_settings(tmp_path)) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        foreign = client.post(
            f"{PREFIX}/api/v1/login",
            headers={"Origin": "https://attacker.example"},
            json={"username": "admin", "password": PASSWORD},
        )
        prefixed_origin = client.post(
            f"{PREFIX}/api/v1/login",
            headers={"Origin": f"{origin}{PREFIX}"},
            json={"username": "admin", "password": PASSWORD},
        )

    assert foreign.status_code == prefixed_origin.status_code == 403
    assert "set-cookie" not in foreign.headers


def test_prefixed_openapi_docs_and_health_use_the_public_path(tmp_path: Path) -> None:
    with (
        running_server(_settings(tmp_path)) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        schema = client.get(f"{PREFIX}/openapi.json")
        stripped_schema = client.get("/openapi.json")
        docs = client.get(f"{PREFIX}/docs")
        live = client.get(f"{PREFIX}/health/live")
        probe = client.get("/health/live")
        outside = client.get("/other/api/v1/session")

    assert schema.status_code == stripped_schema.status_code == 200
    assert schema.json()["servers"] == [{"url": PREFIX}]
    assert stripped_schema.json()["servers"] == [{"url": PREFIX}]
    assert "/api/v1/login" in schema.json()["paths"]
    assert f"'{PREFIX}/openapi.json'" in docs.text
    assert live.status_code == probe.status_code == 200
    assert outside.status_code == 404


@pytest.mark.parametrize("prefix", [PREFIX, ""])
def test_prefixed_upload_routes_keep_their_request_bounds(
    tmp_path: Path, prefix: str
) -> None:
    with (
        running_server(_settings(tmp_path)) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        response = client.post(
            f"{prefix}/api/v1/templates",
            content=b"x" * 1_200_000,
            headers={"Content-Type": "application/octet-stream"},
        )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "TEMPLATE_REQUEST_TOO_LARGE"


def test_root_deployment_keeps_host_cookies(tmp_path: Path) -> None:
    with (
        running_server(_settings(tmp_path, "")) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        login = client.post(
            "/api/v1/login",
            headers={"Origin": origin},
            json={"username": "admin", "password": PASSWORD},
        )
        prefixed = client.get(f"{PREFIX}/health/live")
        schema = client.get("/openapi.json")

    cookies = _cookies(login)
    assert set(cookies) == {"md_converter_session", "__Host-md_converter_csrf"}
    assert {cookie["path"] for cookie in cookies.values()} == {"/"}
    assert prefixed.status_code == 404
    assert "servers" not in schema.json()


@pytest.mark.parametrize("prefix", [PREFIX, ""])
def test_prefixed_bearer_tokens_keep_their_route_scopes(
    tmp_path: Path, prefix: str
) -> None:
    with (
        running_server(_settings(tmp_path)) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        login = client.post(
            f"{PREFIX}/api/v1/login",
            headers={"Origin": origin},
            json={"username": "admin", "password": PASSWORD},
        )
        session = _cookies(login)["md_converter_session"]["value"]
        issued = client.post(
            f"{PREFIX}/api/v1/tokens",
            headers={
                "Cookie": f"md_converter_session={session}",
                "X-CSRF-Token": login.json()["csrf_token"],
            },
            json={"name": "CLI", "scopes": ["conversions"]},
        )
        bearer = {"Authorization": f"Bearer {issued.json()['token']}"}
        whoami = client.get(f"{prefix}/api/v1/whoami", headers=bearer)
        conversions = client.get(f"{prefix}/api/v1/conversions", headers=bearer)
        admin = client.get(f"{prefix}/api/v1/admin/users", headers=bearer)

    assert issued.status_code == 201
    assert whoami.status_code == conversions.status_code == 200
    assert admin.status_code == 403


def test_the_prefixed_session_cookie_wins_over_a_root_cookie_of_the_same_name(
    tmp_path: Path,
) -> None:
    with (
        running_server(_settings(tmp_path)) as origin,
        httpx.Client(base_url=origin) as client,
    ):
        login = client.post(
            f"{PREFIX}/api/v1/login",
            headers={"Origin": origin},
            json={"username": "admin", "password": PASSWORD},
        )
        session = _cookies(login)["md_converter_session"]["value"]
        # The browser sends the Path=/markweave cookie before a stale or foreign
        # Path=/ cookie of the same name (RFC 6265 section 5.4).
        prefixed_first = client.get(
            f"{PREFIX}/api/v1/session",
            headers={
                "Cookie": f"md_converter_session={session}; "
                "md_converter_session=stale-root-session"
            },
        )
        stale_first = client.get(
            f"{PREFIX}/api/v1/session",
            headers={
                "Cookie": "md_converter_session=stale-root-session; "
                f"md_converter_session={session}"
            },
        )

    assert prefixed_first.status_code == 200
    assert stale_first.status_code == 401
