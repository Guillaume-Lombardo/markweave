"""Unit tests for the public path prefix rules and their ASGI adapter."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import SecretStr, ValidationError
from starlette.requests import Request

from markweave.config import Settings
from markweave.http.dependencies import first_cookie
from markweave.http.middleware import PublicBasePath, route_path
from markweave.public_base_path import (
    PREFIXED_CSRF_COOKIE_NAME,
    PREFIXED_OIDC_FLOW_COOKIE_NAME,
    RESERVED_SEGMENTS,
    ROOT_CSRF_COOKIE_NAME,
    ROOT_OIDC_FLOW_COOKIE_NAME,
    cookie_path,
    csrf_cookie_name,
    oidc_flow_cookie_name,
    public_location,
    strip_base_path,
    validate_public_base_path,
)
from tests.settings import template_settings

if TYPE_CHECKING:
    from starlette.types import Message, Receive, Scope, Send

pytestmark = pytest.mark.unit

PREFIX = "/markweave"


def _settings(**overrides: Any) -> Settings:
    return Settings(
        **template_settings(),
        initial_admin_username="admin",
        initial_admin_password=SecretStr("secret"),
        storage_profile="standalone",
        standalone_data_directory="/data",
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3_600,
        **overrides,
    )


@pytest.mark.parametrize(
    "value", ["", "/markweave", "/tools/Mark_weave-2", "/" + "a" * 127]
)
def test_valid_public_base_paths_are_returned_unchanged(value: str) -> None:
    assert validate_public_base_path(value) == value


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("markweave", "must start with /"),
        ("/markweave/", "must not end with /"),
        ("/", "must not end with /"),
        ("/mark weave", "may contain only"),
        ("/a/../b", "may contain only"),
        ("/a/./b", "may contain only"),
        ("//markweave", "may contain only"),
        ("/markweave?x=1", "may contain only"),
        ("/markweave#top", "may contain only"),
        ("/mark%2fweave", "may contain only"),
        ("/marké", "may contain only"),
        ("/api", "must not start with the application path /api"),
        ("/Convert/tools", "must not start with the application path /convert"),
        (
            "/__markweave_base_path_placeholder__",
            "must not contain the build placeholder",
        ),
        (
            "/__markweave_base_path_placeholder__/x",
            "must not contain the build placeholder",
        ),
        (
            "/x/a__MARKWEAVE_BASE_PATH_PLACEHOLDER__b",
            "must not contain the build placeholder",
        ),
        ("/" + "a" * 128, "must be at most 128 characters"),
    ],
)
def test_invalid_public_base_paths_fail_with_an_actionable_message(
    value: str, reason: str
) -> None:
    with pytest.raises(ValueError, match="MARKWEAVE_PUBLIC_BASE_PATH") as raised:
        validate_public_base_path(value)
    assert reason in str(raised.value)
    assert str(raised.value).endswith("; for example /markweave")


def test_reserved_segments_cover_every_backend_root() -> None:
    assert {"api", "health", "metrics", "docs", "redoc"} <= RESERVED_SEGMENTS


def test_cookie_scope_follows_the_prefix() -> None:
    assert cookie_path("") == "/"
    assert cookie_path(PREFIX) == PREFIX
    assert csrf_cookie_name("") == ROOT_CSRF_COOKIE_NAME == "__Host-md_converter_csrf"
    assert csrf_cookie_name(PREFIX) == PREFIXED_CSRF_COOKIE_NAME
    assert oidc_flow_cookie_name("") == ROOT_OIDC_FLOW_COOKIE_NAME
    assert oidc_flow_cookie_name(PREFIX) == PREFIXED_OIDC_FLOW_COOKIE_NAME
    assert PREFIXED_CSRF_COOKIE_NAME.startswith("__Secure-")
    assert PREFIXED_OIDC_FLOW_COOKIE_NAME.startswith("__Secure-")


def test_strip_base_path_keeps_only_the_prefix_and_descendants() -> None:
    assert strip_base_path("/convert", "") == "/convert"
    assert strip_base_path(PREFIX, PREFIX) == "/"
    assert strip_base_path(PREFIX + "/convert", PREFIX) == "/convert"
    assert strip_base_path("/markweave2/convert", PREFIX) is None
    assert strip_base_path("/convert", PREFIX) is None


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("/convert", "/markweave/convert"),
        ("/login?sso=failed", "/markweave/login?sso=failed"),
        ("/tokens#new", "/markweave/tokens#new"),
        ("/", "/markweave/"),
        ("/markweave", "/markweave"),
        ("/markweave/convert", "/markweave/convert"),
        ("/markweave?next=/x", "/markweave?next=/x"),
        ("/markweave2", "/markweave/markweave2"),
        ("https://idp.example/authorize?x=1", "https://idp.example/authorize?x=1"),
        ("//attacker.example/convert", "//attacker.example/convert"),
        ("/\\attacker.example", "/\\attacker.example"),
        ("convert", "convert"),
    ],
)
def test_public_location_prefixes_only_root_relative_targets(
    location: str, expected: str
) -> None:
    assert public_location(location, PREFIX) == expected
    assert public_location(location, "") == location


def test_route_path_matches_the_application_path() -> None:
    assert route_path({"path": "/api/v1/conversions"}) == "/api/v1/conversions"
    assert (
        route_path({"path": "/markweave/api/v1/conversions", "root_path": PREFIX})
        == "/api/v1/conversions"
    )
    assert route_path({"path": "/markweave", "root_path": PREFIX}) == "/"
    assert route_path({"path": "/other", "root_path": PREFIX}) == "/other"


class _Recorder:
    def __init__(self, headers: list[tuple[bytes, bytes]]) -> None:
        self.headers = headers
        self.scopes: list[Scope] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.scopes.append(scope)
        if scope["type"] == "http":
            await send(
                {"type": "http.response.start", "status": 303, "headers": self.headers}
            )
            await send({"type": "http.response.body", "body": b""})


def _call(
    app: PublicBasePath, scope: dict[str, Any]
) -> tuple[list[Message], dict[str, Any]]:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent, scope


@pytest.mark.parametrize(
    ("path", "raw_path"),
    [
        ("/markweave/api/v1/login", b"/markweave/api/v1/login"),
        ("/api/v1/login", b"/api/v1/login"),
    ],
)
def test_middleware_gives_both_proxy_modes_the_root_path_form(
    path: str, raw_path: bytes
) -> None:
    inner = _Recorder(
        [
            (b"Location", b"/convert"),
            (b"location", b"https://idp.example/authorize"),
            (b"set-cookie", b"a=b"),
        ]
    )
    original = {"type": "http", "path": path, "raw_path": raw_path, "root_path": ""}
    sent, scope = _call(PublicBasePath(inner, base_path=PREFIX), original)

    assert scope == original, "the caller's scope must not be mutated"
    (seen,) = inner.scopes
    assert seen["root_path"] == PREFIX
    assert seen["path"] == "/markweave/api/v1/login"
    assert seen["raw_path"] == b"/markweave/api/v1/login"
    assert sent[0]["headers"] == [
        (b"Location", b"/markweave/convert"),
        (b"location", b"https://idp.example/authorize"),
        (b"set-cookie", b"a=b"),
    ]
    assert sent[1] == {"type": "http.response.body", "body": b""}


def test_middleware_accepts_scopes_without_raw_path_or_headers() -> None:
    class NoHeaders(_Recorder):
        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            self.scopes.append(scope)
            await send({"type": "http.response.start", "status": 204})

    inner = NoHeaders([])
    sent, _ = _call(
        PublicBasePath(inner, base_path=PREFIX),
        {"type": "websocket", "path": "/api/v1/events"},
    )
    assert inner.scopes[0]["path"] == "/markweave/api/v1/events"
    assert "raw_path" not in inner.scopes[0]
    assert sent == [{"type": "http.response.start", "status": 204, "headers": []}]


def test_middleware_passes_lifespan_scopes_through() -> None:
    inner = _Recorder([])
    scope = {"type": "lifespan"}
    _call(PublicBasePath(inner, base_path=PREFIX), scope)
    assert inner.scopes == [scope]


def test_settings_default_to_the_root_and_validate_the_prefix() -> None:
    assert _settings().public_base_path == ""
    assert _settings(public_base_path=PREFIX).public_base_path == PREFIX
    with pytest.raises(ValidationError, match="must not end with /"):
        _settings(public_base_path="/markweave/")


def test_settings_reject_a_host_session_cookie_below_a_prefix() -> None:
    assert (
        _settings(session_cookie_name="__Host-session").session_cookie_name
        == "__Host-session"
    )
    with pytest.raises(ValidationError, match="must not use the __Host- prefix"):
        _settings(public_base_path=PREFIX, session_cookie_name="__Host-session")
    assert (
        _settings(
            public_base_path=PREFIX, session_cookie_name="__Secure-session"
        ).session_cookie_name
        == "__Secure-session"
    )


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("session=prefixed; session=root", "prefixed"),
        ("other=1; session=prefixed; session=root", "prefixed"),
        ("bare; session=prefixed", "prefixed"),
        ('session="quoted"', "quoted"),
        ("other=1", None),
        ("", None),
    ],
)
def test_first_cookie_keeps_the_most_specific_path(
    header: str, expected: str | None
) -> None:
    headers = [(b"cookie", header.encode())] if header else []
    request = Request({"type": "http", "headers": headers})

    assert first_cookie(request, "session") == expected
    if header.count("session=") == 2:
        # Starlette keeps the last duplicate, which a Path=/ cookie would win.
        assert request.cookies["session"] == "root"
