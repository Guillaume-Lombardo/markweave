"""Exercise OIDC HTTP and SQLite with a deterministic test-only identity provider."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from markweave.app import create_app
from markweave.auth.models import SYSTEM_ACTOR_ID, Role, User
from markweave.auth.oidc_models import (
    OidcFlow,
    OidcIdentity,
    OidcLink,
    OidcLoginError,
    OidcUserInfoConflict,
)
from markweave.auth.oidc_provider import CALLBACK_PATH, OidcProvider
from markweave.auth.security import SystemClock
from markweave.config import ConfigurationError, Settings
from markweave.http.routers.oidc import BASE_PATH, FLOW_COOKIE
from markweave.persistence.migrations import upgrade_database, upgrade_database_to
from markweave.persistence.oidc import SqlOidcRepository
from markweave.persistence.schema import (
    ApiTokenAuditRow,
    AuthenticationAuditRow,
    ExternalIdentityRow,
    OidcFlowRow,
    UserRow,
)
from markweave.persistence.sql import (
    SqlUserRepository,
    create_database_engine,
    standalone_database_url,
)
from markweave.runtime import OidcAccessLogFilter
from tests.oidc_repository_contracts import (
    exercise_oidc_downgrade_on_userinfo_conflict,
    exercise_oidc_refusal_before_provisioning,
)
from tests.settings import template_settings

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fastapi import FastAPI
    from httpx2 import Response as TestResponse
    from pytest_mock import MockerFixture
    from sqlalchemy import Engine

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]

ISSUER = "https://idp.example.test/realm"
APP = "https://markweave.example.test"
PASSWORD = "test-password"  # noqa: S105 - test credential


def settings(path: Path, **overrides: Any) -> Settings:
    return Settings(
        **template_settings(
            initial_admin_username="Admin",
            initial_admin_password=PASSWORD,
            argon2_memory_cost=8,
            argon2_time_cost=1,
            storage_profile="standalone",
            standalone_data_directory=path,
            conversion_upload_max_bytes=1000,
            conversion_request_max_bytes=1200,
            conversion_retry_after_seconds=1,
            job_result_retention_seconds=3600,
            public_origin=APP,
            oidc_issuer=ISSUER,
            oidc_client_id="markweave",
            oidc_client_secret="fixture-secret",  # noqa: S106 - test credential
            oidc_admin_groups=["admins"],
            oidc_allow_open_admission=True,
            **overrides,
        )
    )


class FixtureIdp:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        self.jwk.update({"alg": "RS256", "kid": "fixture"})
        self.nonce = ""
        self.challenge = ""
        self.claims: dict[str, Any] = {
            "groups": ["admins"],
            "email": "alice@example.test",
        }
        self.userinfo: dict[str, Any] = {"sub": "employee-1", "groups": ["admins"]}
        self.response: httpx.Response | None = None
        self.exchanges = 0
        self.callback = APP + CALLBACK_PATH

    @staticmethod
    def json(data: Any) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    def request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.response is not None:
            return self.response
        if path.endswith("openid-configuration"):
            return self.json(
                {
                    "issuer": ISSUER,
                    "authorization_endpoint": ISSUER + "/authorize?test=1",
                    "token_endpoint": ISSUER + "/token",
                    "jwks_uri": ISSUER + "/jwks",
                    "userinfo_endpoint": ISSUER + "/userinfo",
                }
            )
        if path.endswith("/token"):
            self.exchanges += 1
            form = parse_qs(request.content.decode())
            assert form["redirect_uri"] == [self.callback]
            assert form["grant_type"] == ["authorization_code"]
            assert request.headers["Authorization"].startswith("Basic ")
            digest = hashlib.sha256(form["code_verifier"][0].encode("ascii")).digest()
            assert self.challenge == base64.urlsafe_b64encode(digest).decode().rstrip(
                "="
            )
            now = int(datetime.now(UTC).timestamp())
            claims = {
                "sub": "employee-1",
                "iat": now,
                "exp": now + 120,
                "aud": "markweave",
                "iss": ISSUER,
                "nonce": self.nonce,
                **self.claims,
            }
            return self.json(
                {
                    "id_token": jwt.encode(
                        claims, self.key, algorithm="RS256", headers={"kid": "fixture"}
                    ),
                    "access_token": "fixture-access",
                }
            )
        if path.endswith("/jwks"):
            return self.json({"keys": [self.jwk]})
        assert path.endswith("/userinfo")
        assert request.headers["Authorization"] == "Bearer fixture-access"
        return self.json(self.userinfo)

    def open(self, url: str) -> str:
        params = parse_qs(urlsplit(url).query)
        self.nonce = params["nonce"][0]
        self.challenge = params["code_challenge"][0]
        assert params["code_challenge_method"] == ["S256"]
        assert params["response_type"] == ["code"]
        assert params["client_id"] == ["markweave"]
        assert "test" in params
        return params["state"][0]


def install_fixture_idp(mocker: MockerFixture) -> FixtureIdp:
    """Route every provider request of the application to an in-process identity provider."""
    fixture = FixtureIdp()
    mocker.patch.object(
        OidcProvider,
        "_client",
        side_effect=lambda: httpx.Client(
            transport=httpx.MockTransport(fixture.request)
        ),
    )
    return fixture


@pytest.fixture
def idp(mocker: MockerFixture) -> FixtureIdp:
    return install_fixture_idp(mocker)


def start(client: TestClient, idp: FixtureIdp) -> str:
    response = client.get(BASE_PATH + "/login", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "HttpOnly" in response.headers["set-cookie"]
    return idp.open(response.headers["location"])


def callback(client: TestClient, state: str, **params: str) -> TestResponse:
    return client.get(
        CALLBACK_PATH,
        params={"state": state, "code": "fixture", **params},
        follow_redirects=False,
    )


def login(client: TestClient, username: str = "admin") -> TestResponse:
    return client.post(
        "/api/v1/login", json={"username": username, "password": PASSWORD}
    )


def test_prefixed_flow_uses_the_public_callback_and_cookie_path(
    tmp_path: Path, idp: FixtureIdp
) -> None:
    prefix = "/markweave"
    idp.callback = APP + prefix + CALLBACK_PATH
    app = create_app(settings(tmp_path, public_base_path=prefix))
    with TestClient(app, base_url=APP) as client:
        started = client.get(prefix + BASE_PATH + "/login", follow_redirects=False)
        flow_cookie = started.headers["set-cookie"]
        assert started.status_code == 303
        assert flow_cookie.startswith("__Secure-markweave_oidc=")
        assert "Path=/markweave" in flow_cookie
        assert "__Host-" not in flow_cookie
        assert parse_qs(urlsplit(started.headers["location"]).query)[
            "redirect_uri"
        ] == [idp.callback]
        state = idp.open(started.headers["location"])
        browser = flow_cookie.split(";", 1)[0].split("=", 1)[1]
        client.cookies.clear()
        # A stale or foreign Path=/ flow cookie, listed after the prefixed one,
        # does not shadow it.
        signed_in = client.get(
            prefix + CALLBACK_PATH,
            params={"state": state, "code": "fixture"},
            headers={
                "Cookie": f"__Secure-markweave_oidc={browser}; "
                f"__Secure-markweave_oidc={'A' * 43}"
            },
            follow_redirects=False,
        )
        cookies = signed_in.headers.get_list("set-cookie")
        replayed = client.get(
            prefix + CALLBACK_PATH,
            params={"state": state, "code": "fixture"},
            follow_redirects=False,
        )

    assert signed_in.headers["location"] == prefix + "/convert"
    assert idp.exchanges == 1
    assert all("Path=/markweave" in cookie for cookie in cookies)
    assert {cookie.split("=", 1)[0] for cookie in cookies} == {
        "__Secure-markweave_oidc",
        "md_converter_session",
        "__Secure-md_converter_csrf",
    }
    assert replayed.headers["location"] == prefix + "/login?sso=failed"


def test_accounts_roles_sessions_and_inactive_tokens(  # noqa: PLR0915 - one complete account lifecycle
    tmp_path: Path, idp: FixtureIdp
) -> None:
    config = settings(tmp_path, local_login="admins")
    app = create_app(config)
    engine = create_database_engine(standalone_database_url(tmp_path))
    users = SqlUserRepository(engine)
    try:
        with (
            TestClient(app, base_url=APP) as client,
            TestClient(app, base_url=APP) as peer,
        ):
            admin = login(peer).json()
            admin_csrf = {"X-CSRF-Token": admin["csrf_token"]}
            local_account = peer.post(
                "/api/v1/admin/users",
                headers=admin_csrf,
                json={"username": "alice@example.test", "password": PASSWORD},
            ).json()
            assert client.get(BASE_PATH).json() == {"enabled": True, "can_link": False}
            assert login(client, "alice@example.test").status_code == 401
            state = start(client, idp)
            browser = client.cookies[FLOW_COOKIE]
            assert callback(peer, state).headers["location"] == "/login?sso=failed"
            assert idp.exchanges == 0
            assert callback(client, state).headers["location"] == "/convert"
            client.cookies.set(FLOW_COOKIE, browser)
            assert callback(client, state).headers["location"] == "/login?sso=failed"
            assert idp.exchanges == 1
            session = client.get("/api/v1/session").json()
            user_id = session["id"]
            assert user_id != local_account["id"]
            assert session["role"] == "admin"
            assert session["username"].startswith("oidc-")
            issued = client.post(
                "/api/v1/tokens",
                headers={"X-CSRF-Token": client.cookies["__Host-md_converter_csrf"]},
                json={"name": "CLI", "scopes": ["admin"]},
            )
            assert issued.status_code == 201
            credential = issued.json()["token"]
            bearer = {"Authorization": f"Bearer {credential}"}
            with TestClient(app, base_url=APP) as cli:
                assert cli.get("/api/v1/whoami", headers=bearer).status_code == 200
                with Session(engine) as db, db.begin():
                    stored = db.get(UserRow, user_id)
                    assert stored is not None
                    assert stored.password_hash is None
                    stored.last_sso_at = datetime.now(UTC) - timedelta(days=90)
                    assert db.scalar(select(ExternalIdentityRow.user_id)) == user_id
                assert cli.get("/api/v1/whoami", headers=bearer).status_code == 401
                idp.claims.pop("groups")
                idp.userinfo["groups"] = []
                state = start(cli, idp)
                assert callback(cli, state).headers["location"] == "/convert"
                cli.cookies.clear()
                assert cli.get("/api/v1/whoami", headers=bearer).status_code == 200
                assert cli.get("/api/v1/admin/users", headers=bearer).status_code == 403
            assert client.get("/api/v1/session").status_code == 401
            assert (
                users.get_by_normalized_username(session["username"]).auth_version == 1
            )
            assert login(client, session["username"]).status_code == 401
            assert (
                peer.patch(
                    f"/api/v1/admin/users/{user_id}/active",
                    json={"active": False},
                    headers=admin_csrf,
                ).status_code
                == 200
            )
            assert (
                callback(client, start(client, idp)).headers["location"]
                == "/login?sso=failed"
            )
            with Session(engine) as db:
                assert {"break_glass_login", "oidc_create", "oidc_role_change"} <= set(
                    db.scalars(select(AuthenticationAuditRow.operation))
                )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "invalid",
    [
        "issuer",
        "audience",
        "nonce",
        "signature",
        "expired",
        "userinfo",
        "groups",
        "azp",
        "subject",
        "keys",
    ],
)
def test_invalid_identity_is_rejected_and_state_is_consumed(
    tmp_path: Path,
    idp: FixtureIdp,
    invalid: str,
) -> None:
    match invalid:
        case "issuer":
            idp.claims["iss"] = "https://other.example.test"
        case "audience":
            idp.claims["aud"] = "other"
        case "nonce":
            idp.claims["nonce"] = "different"
        case "signature":
            idp.jwk.update(
                json.loads(
                    RSAAlgorithm.to_jwk(
                        rsa.generate_private_key(
                            public_exponent=65537, key_size=2048
                        ).public_key()
                    )
                )
            )
        case "expired":
            idp.claims["exp"] = int(datetime.now(UTC).timestamp()) - 75
        case "userinfo":
            idp.claims.pop("groups")
            idp.userinfo["sub"] = "other"
        case "groups":
            idp.claims["groups"] = "admins"
        case "azp":
            idp.claims["azp"] = "other"
        case "subject":
            idp.claims["sub"] = ""
        case "keys":
            idp.jwk["kid"] = "unrelated"
    with TestClient(create_app(settings(tmp_path)), base_url=APP) as client:
        state = start(client, idp)
        browser = client.cookies[FLOW_COOKIE]
        assert callback(client, state).headers["location"] == "/login?sso=failed"
        assert client.get("/api/v1/session").status_code == 401
        client.cookies.set(FLOW_COOKIE, browser)
        assert callback(client, state).headers["location"] == "/login?sso=failed"
        assert idp.exchanges == 1


def test_skew_and_explicit_link(tmp_path: Path, idp: FixtureIdp) -> None:
    with TestClient(create_app(settings(tmp_path)), base_url=APP) as client:
        admin_csrf = {"X-CSRF-Token": login(client).json()["csrf_token"]}
        assert client.get(BASE_PATH).json() == {"enabled": True, "can_link": False}
        assert client.post(BASE_PATH + "/link", headers=admin_csrf).status_code == 403
        created = client.post(
            "/api/v1/admin/users",
            headers=admin_csrf,
            json={"username": "alice", "password": PASSWORD},
        ).json()
        local_csrf = {"X-CSRF-Token": login(client, "alice").json()["csrf_token"]}
        assert client.get(BASE_PATH).json()["can_link"]
        assert client.post(BASE_PATH + "/link").status_code == 403
        linked = client.post(BASE_PATH + "/link", headers=local_csrf)
        assert linked.status_code == 200
        state = idp.open(linked.json()["authorization_url"])
        idp.claims["exp"] = int(datetime.now(UTC).timestamp()) - 45
        assert callback(client, state).headers["location"] == "/tokens"
        assert client.get("/api/v1/session").json()["id"] == created["id"]
        assert not client.get(BASE_PATH).json()["can_link"]
        assert login(client, "alice").status_code == 401
        assert callback(client, start(client, idp)).headers["location"] == "/convert"
        assert client.get("/api/v1/session").json()["id"] == created["id"]


def test_only_one_replica_consumes_state_and_provisions_identity(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database(engine)
    repo = SqlOidcRepository(engine, SystemClock())
    now = datetime.now(UTC)
    flow = OidcFlow("nonce", "verifier", now + timedelta(minutes=5), None)
    repo.begin("state", "browser", flow, now)
    repo.begin("expired", "browser", OidcFlow("nonce", "verifier", now, None), now)
    with pytest.raises(OidcLoginError):
        repo.consume("expired", "browser")
    identity = OidcIdentity(ISSUER, "race", Role.USER, int(now.timestamp()))

    def consume() -> OidcFlow | None:
        try:
            return repo.consume("state", "browser")
        except OidcLoginError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(lambda _: consume(), range(2))).count(flow) == 1
        users = list(workers.map(lambda _: repo.reconcile(identity, None), range(2)))
    assert users[0].id == users[1].id
    assert users[0].password_hash is None
    engine.dispose()


@pytest.mark.parametrize(
    "invalid",
    [
        "http://insecure.example.test",
        "https://accounts.google.com",
        "https://login.microsoftonline.com/common/v2.0",
        "https://login.microsoft.com",
        "https://sts.windows.net/tenant",
        "https://appleid.apple.com",
        "https://gitlab.com",
        "https://admin@idp.example.test",
        "https://idp.example.test#fragment",
        "https://idp.example.test?query=1",
        "https://[broken",
    ],
)
def test_issuer_configuration_fails_closed(tmp_path: Path, invalid: str) -> None:
    config = settings(tmp_path)
    with pytest.raises(ValidationError):
        Settings.model_validate({**config.model_dump(), "oidc_issuer": invalid})


def test_private_issuer_requires_explicit_admission(tmp_path: Path) -> None:
    config = settings(tmp_path).model_dump()
    config["oidc_allow_open_admission"] = False
    with pytest.raises(ValidationError, match="MARKWEAVE_OIDC_ALLOW_OPEN_ADMISSION"):
        Settings.model_validate(config)
    config["oidc_allowed_groups"] = ["employees"]
    assert Settings.model_validate(config).oidc_allowed_groups == {"employees"}


def test_oidc_https_uses_configured_ca_without_env_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "provider.crt"
    key_path = tmp_path / "provider.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert_path, key_path)

    class DiscoveryHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"issuer":"local-test"}')

    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    with ThreadingHTTPServer(("127.0.0.1", 0), DiscoveryHandler) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"https://localhost:{server.server_port}/.well-known/openid-configuration"
            with OidcProvider._client() as client, pytest.raises(OidcLoginError):
                OidcProvider._request(client, "GET", endpoint)
            monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
            with OidcProvider._client() as client:
                assert OidcProvider._request(client, "GET", endpoint) == {
                    "issuer": "local-test"
                }
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.mark.parametrize("prefix", ["", "/markweave"])
def test_access_logs_omit_callback_credentials(prefix: str) -> None:
    message = '%s - "%s %s HTTP/%s" %d'
    target = prefix + CALLBACK_PATH + "?code=secret&state=state"
    record = logging.LogRecord(
        "uvicorn.access",
        20,
        __file__,
        1,
        message,
        ("127.0.0.1", "GET", target, "1.1", 303),
        None,
    )
    assert OidcAccessLogFilter().filter(record)
    assert "?" not in record.getMessage()
    assert f'"GET {prefix}{CALLBACK_PATH} HTTP/1.1"' in record.getMessage()
    other = logging.LogRecord(
        "uvicorn.access",
        20,
        __file__,
        1,
        message,
        ("127.0.0.1", "GET", "/api/v1/session?x=1", "1.1", 200),
        None,
    )
    assert OidcAccessLogFilter().filter(other)
    assert "/api/v1/session?x=1" in other.getMessage()


@pytest.mark.parametrize(
    ("email_verified", "email", "groups", "accepted"),
    [
        (True, "employee@EXAMPLE.TEST", [], True),
        (False, "employee@example.test", [], False),
        (True, "employee@other.test", ["employees"], True),
        (True, "employee@child.example.test", [], False),
    ],
)
def test_admission_groups_or_verified_email_domain(  # noqa: PLR0913, PLR0917 - parameterized policy controls
    tmp_path: Path,
    idp: FixtureIdp,
    email_verified: bool,
    email: str,
    groups: list[str],
    accepted: bool,
) -> None:
    config = settings(
        tmp_path,
        oidc_allowed_groups=["employees"],
        oidc_allowed_email_domains=["example.test"],
    )
    idp.claims.update(email=email, email_verified=email_verified, groups=groups)
    with TestClient(create_app(config), base_url=APP) as client:
        response = callback(client, start(client, idp))
        expected = "/convert" if accepted else "/login?sso=failed"
        assert response.headers["location"] == expected
        if accepted:
            assert client.get("/api/v1/session").json()["role"] == "user"


def test_oidc_disabled_and_discovery_failure(
    tmp_path: Path, idp: FixtureIdp, mocker: MockerFixture
) -> None:
    mocker.patch("markweave.persistence.oidc.OIDC_FLOW_CAPACITY", 1)
    config = settings(tmp_path)
    disabled = Settings.model_validate(
        {
            **config.model_dump(),
            "oidc_issuer": None,
            "oidc_client_id": None,
            "oidc_client_secret": None,
        }
    )
    with TestClient(create_app(disabled), base_url=APP) as client:
        assert client.get(BASE_PATH).json() == {"enabled": False, "can_link": False}
        assert client.get(BASE_PATH + "/login").status_code == 404
        assert callback(client, "unknown").status_code == 404
    idp.response = httpx.Response(502)
    app = create_app(config)
    with TestClient(app, base_url=APP) as client:
        response = client.get(BASE_PATH + "/login", follow_redirects=False)
        assert response.headers["location"] == "/login?sso=failed"
        assert FLOW_COOKIE not in client.cookies
        _, repository = app.state.components.oidc
        with Session(repository.engine) as database:
            assert database.scalar(select(OidcFlowRow).limit(1)) is None
        idp.response = None
        assert callback(client, start(client, idp)).headers["location"] == "/convert"


def test_sqlite_upgrade_preserves_existing_users_and_sessions(tmp_path: Path) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    upgrade_database_to(engine, "20261206_30")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO users (id, username, normalized_username, password_hash, role,"
            " active, auth_version) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "3b5f3401-27b1-42b0-916d-380f42413afb",
                "Alice",
                "alice",
                "local-hash",
                "user",
                True,
                2,
            ),
        )
        connection.exec_driver_sql(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "a" * 64,
                "b" * 64,
                "3b5f3401-27b1-42b0-916d-380f42413afb",
                2,
                "2026-12-06 12:00:00",
                "2026-12-06 12:00:00",
                "2026-12-06 12:30:00",
                "2026-12-06 20:00:00",
            ),
        )
    upgrade_database(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert connection.exec_driver_sql("SELECT count(*) FROM sessions").scalar() == 1
        assert connection.exec_driver_sql(
            "SELECT password_hash, last_sso_at FROM users"
        ).one() == ("local-hash", None)
    engine.dispose()


def test_oidc_environment_json_is_decoded_by_runtime_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = settings(tmp_path)
    for name in config.model_fields_set:
        value = getattr(config, name)
        if isinstance(value, (tuple, frozenset)):
            value = json.dumps(list(value))
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        monkeypatch.setenv("MARKWEAVE_" + name.upper(), str(value))
    monkeypatch.setenv("MARKWEAVE_OIDC_SCOPES", '["openid","groups"]')
    monkeypatch.setenv("MARKWEAVE_OIDC_ALLOWED_GROUPS", '["employees"]')
    monkeypatch.setenv("MARKWEAVE_OIDC_ALLOWED_EMAIL_DOMAINS", '["example.test"]')
    loaded = Settings.load()
    assert loaded.oidc_admin_groups == {"admins"}
    assert loaded.oidc_allowed_groups == {"employees"}
    assert loaded.oidc_scopes == ("openid", "groups")
    assert loaded.oidc_allowed_email_domains == {"example.test"}


def test_stale_admin_callbacks_cannot_restore_privileges(
    tmp_path: Path, idp: FixtureIdp
) -> None:
    with TestClient(create_app(settings(tmp_path)), base_url=APP) as client:
        now = int(datetime.now(UTC).timestamp())
        idp.claims.update(iat=now - 2)
        assert callback(client, start(client, idp)).headers["location"] == "/convert"
        assert client.get("/api/v1/session").json()["role"] == "admin"
        idp.claims.update(iat=now, groups=[])
        assert callback(client, start(client, idp)).headers["location"] == "/convert"
        assert client.get("/api/v1/session").json()["role"] == "user"
        for timestamp in (now - 1, now):
            idp.claims.update(iat=timestamp, groups=["admins"])
            assert (
                callback(client, start(client, idp)).headers["location"]
                == "/login?sso=failed"
            )
            assert client.get("/api/v1/session").json()["role"] == "user"


@pytest.mark.parametrize("admin", [False, True])
def test_rejected_new_claims_revoke_sessions_and_tokens(
    tmp_path: Path, idp: FixtureIdp, admin: bool
) -> None:
    app = create_app(settings(tmp_path, oidc_allowed_groups=["employees"]))
    engine = create_database_engine(standalone_database_url(tmp_path))
    try:
        exercise_admission_loss_revocation(app, engine, idp, admin=admin)
    finally:
        engine.dispose()


def exercise_admission_loss_revocation(
    app: FastAPI, engine: Engine, idp: FixtureIdp, *, admin: bool
) -> None:
    """Revoke every credential of an account whose newer claims lose admission (M1).

    The application must require the ``employees`` group and use ``APP`` as its
    public origin; ``engine`` reads the same database as the application.
    """
    now = int(datetime.now(UTC).timestamp())
    groups = ["employees", "admins"] if admin else ["employees"]
    idp.claims.update(groups=groups, iat=now - 2)
    with (
        TestClient(app, base_url=APP) as first,
        TestClient(app, base_url=APP) as second,
    ):
        assert callback(first, start(first, idp)).headers["location"] == "/convert"
        previous = first.get("/api/v1/session").json()
        assert previous["role"] == ("admin" if admin else "user")
        token = issue_conversions_token(first)
        assert second.get("/api/v1/whoami", headers=token).status_code == 200
        idp.claims.update(groups=[], iat=now - 1)
        assert (
            callback(second, start(second, idp)).headers["location"]
            == "/login?sso=failed"
        )
        assert first.get("/api/v1/session").status_code == 401
        assert second.get("/api/v1/whoami", headers=token).status_code == 401
        stored = app.state.components.authentication.users.get_by_normalized_username(
            previous["username"]
        )
        assert stored is not None
        assert stored.role is Role.USER
        assert stored.auth_version == 1
        idp.claims.update(groups=groups, iat=now)
        assert callback(first, start(first, idp)).headers["location"] == "/convert"
        assert second.get("/api/v1/whoami", headers=token).status_code == 401
        with Session(engine) as db:
            event = db.scalar(
                select(AuthenticationAuditRow).where(
                    AuthenticationAuditRow.operation == "oidc_admission_revoked"
                )
            )
            assert event is not None
            assert event.actor_id == str(SYSTEM_ACTOR_ID)
            audit = db.scalar(
                select(ApiTokenAuditRow).where(
                    ApiTokenAuditRow.operation == "api_token_revoke_all"
                )
            )
            assert audit is not None
            assert audit.actor_id == str(SYSTEM_ACTOR_ID)


def issue_conversions_token(client: TestClient) -> dict[str, str]:
    issued = client.post(
        "/api/v1/tokens",
        headers={"X-CSRF-Token": client.cookies["__Host-md_converter_csrf"]},
        json={"name": "CLI", "scopes": ["conversions"]},
    )
    assert issued.status_code == 201
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def test_admins_only_suspends_existing_local_credentials(tmp_path: Path) -> None:
    config = settings(tmp_path)
    with TestClient(create_app(config), base_url=APP) as client:
        admin_csrf = {"X-CSRF-Token": login(client).json()["csrf_token"]}
        assert (
            client.post(
                "/api/v1/admin/users",
                headers=admin_csrf,
                json={"username": "alice", "password": PASSWORD},
            ).status_code
            == 201
        )
        assert login(client, "alice").status_code == 200
        token = issue_conversions_token(client)
        token["Cookie"] = ""
        cookies = client.cookies
    admins_only = Settings.model_validate(
        {**config.model_dump(), "local_login": "admins"}
    )
    with TestClient(create_app(admins_only), base_url=APP, cookies=cookies) as client:
        assert client.get("/api/v1/session").status_code == 401
        assert client.get("/api/v1/whoami", headers=token).status_code == 401
    with TestClient(create_app(config), base_url=APP, cookies=cookies) as client:
        assert client.get("/api/v1/session").status_code == 200
        assert client.get("/api/v1/whoami", headers=token).status_code == 200


def test_saturated_flow_store_evicts_oldest_and_allows_login(
    tmp_path: Path, idp: FixtureIdp, mocker: MockerFixture
) -> None:
    mocker.patch("markweave.persistence.oidc.OIDC_FLOW_CAPACITY", 2)
    app = create_app(settings(tmp_path))
    with TestClient(app, base_url=APP) as client:
        _, repository = app.state.components.oidc
        now = repository.clock.now()
        oldest = OidcFlow("old", "verifier", now + timedelta(minutes=1), None)
        newer = OidcFlow("new", "verifier", now + timedelta(minutes=2), None)
        repository.begin("old", "browser", oldest, now)
        repository.begin("new", "browser", newer, now)
        state = start(client, idp)
        with pytest.raises(OidcLoginError):
            repository.consume("old", "browser")
        assert repository.consume("new", "browser") == newer
        assert callback(client, state).headers["location"] == "/convert"


@pytest.mark.parametrize("end_session", ["logout", "expiry"])
def test_link_requires_a_live_local_session_at_commit(
    tmp_path: Path,
    idp: FixtureIdp,
    mocker: MockerFixture,
    end_session: str,
) -> None:
    app = create_app(settings(tmp_path))
    auth = app.state.components.authentication
    _, repository = app.state.components.oidc
    with TestClient(app, base_url=APP) as client:
        admin_csrf = {"X-CSRF-Token": login(client).json()["csrf_token"]}
        created = client.post(
            "/api/v1/admin/users",
            headers=admin_csrf,
            json={"username": "alice", "password": PASSWORD},
        )
        assert created.status_code == 201
        local_csrf = {"X-CSRF-Token": login(client, "alice").json()["csrf_token"]}
        linked = client.post(BASE_PATH + "/link", headers=local_csrf)
        assert linked.status_code == 200
        state = idp.open(linked.json()["authorization_url"])
        session = client.cookies["md_converter_session"]
        reconcile = repository.reconcile
        clock_patch = None

        def reconcile_after_session_ends(
            identity: OidcIdentity, link: OidcLink | None
        ) -> User:
            nonlocal clock_patch
            if end_session == "logout":
                auth.logout(session)
            else:
                clock_patch = mocker.patch.object(
                    auth.clock,
                    "now",
                    return_value=datetime.now(UTC) + timedelta(days=1),
                )
            return reconcile(identity, link)

        mocker.patch.object(
            repository, "reconcile", side_effect=reconcile_after_session_ends
        )
        assert callback(client, state).headers["location"] == "/tokens?sso=failed"
        assert client.get("/api/v1/session").status_code == 401
        if clock_patch is not None:
            mocker.stop(clock_patch)
        assert login(client, "alice").status_code == 200


def test_initial_admin_cannot_reuse_an_oidc_account(
    tmp_path: Path, idp: FixtureIdp
) -> None:
    config = settings(tmp_path)
    with TestClient(create_app(config), base_url=APP) as client:
        assert callback(client, start(client, idp)).headers["location"] == "/convert"
        username = client.get("/api/v1/session").json()["username"]
    collision = Settings.model_validate(
        {**config.model_dump(), "initial_admin_username": username}
    )
    with (
        pytest.raises(ConfigurationError, match="Initial administrator conflicts"),
        TestClient(create_app(collision), base_url=APP),
    ):
        pytest.fail("The configured break-glass account has no password")


@pytest.mark.parametrize("repeat_conflict", [False, True])
def test_userinfo_downgrade_survives_conflict_and_retries_once(
    tmp_path: Path,
    idp: FixtureIdp,
    mocker: MockerFixture,
    repeat_conflict: bool,
) -> None:
    app = create_app(settings(tmp_path))
    _, repository = app.state.components.oidc
    now = int(datetime.now(UTC).timestamp())
    idp.claims.update(iat=now - 2)
    with TestClient(app, base_url=APP) as client, TestClient(app, base_url=APP) as peer:
        assert callback(peer, start(peer, idp)).headers["location"] == "/convert"
        assert peer.get("/api/v1/session").json()["role"] == "admin"
        idp.claims.update(iat=now - 1)
        idp.claims.pop("groups")
        request = idp.request
        observations = 0

        def overlap(outbound: httpx.Request) -> httpx.Response:
            nonlocal observations
            if not outbound.url.path.endswith("/userinfo"):
                return request(outbound)
            observations += 1
            if observations == 1 or repeat_conflict:
                repository.reconcile(
                    OidcIdentity(
                        ISSUER, "employee-1", Role.ADMIN, now - 2 + observations
                    ),
                    None,
                )
            # The first response observes group removal. A retry may see a
            # more permissive replica and must keep the observed downgrade.
            idp.userinfo["groups"] = [] if observations == 1 else ["admins"]
            return request(outbound)

        mocker.patch.object(idp, "request", side_effect=overlap)
        response = callback(client, start(client, idp))
        assert observations == 2
        assert peer.get("/api/v1/session").status_code == 401
        if repeat_conflict:
            assert response.headers["location"] == "/login?sso=failed"
            assert client.get("/api/v1/session").status_code == 401
        else:
            assert response.headers["location"] == "/convert"
            assert client.get("/api/v1/session").json()["role"] == "user"


def test_admission_denial_wins_over_equally_dated_claims(
    tmp_path: Path, idp: FixtureIdp
) -> None:
    config = settings(tmp_path, oidc_allowed_groups=["employees"])
    app = create_app(config)
    now = int(datetime.now(UTC).timestamp())
    idp.claims.update(iat=now - 1, groups=["employees"])
    with TestClient(app, base_url=APP) as client:
        assert callback(client, start(client, idp)).headers["location"] == "/convert"
        username = client.get("/api/v1/session").json()["username"]
        users = app.state.components.authentication.users
        initial = users.get_by_normalized_username(username)
        assert initial is not None
        client.cookies.clear()
        idp.claims.update(iat=now, groups=[])
        assert (
            callback(client, start(client, idp)).headers["location"]
            == "/login?sso=failed"
        )
        idp.claims["groups"] = ["employees"]
        assert (
            callback(client, start(client, idp)).headers["location"]
            == "/login?sso=failed"
        )
        assert client.get("/api/v1/session").status_code == 401
        current = users.get_by_normalized_username(username)
        assert current is not None
        assert current.last_sso_at == initial.last_sso_at


@pytest.mark.parametrize(
    "exercise",
    [
        exercise_oidc_refusal_before_provisioning,
        exercise_oidc_downgrade_on_userinfo_conflict,
    ],
)
def test_sqlite_orders_oidc_decisions(
    tmp_path: Path, exercise: Callable[[SqlOidcRepository], None]
) -> None:
    engine = create_database_engine(standalone_database_url(tmp_path))
    try:
        upgrade_database(engine)
        exercise(SqlOidcRepository(engine, SystemClock()))
    finally:
        engine.dispose()


@pytest.mark.parametrize("concurrent_admission", [False, True])
def test_permissive_userinfo_retry_preserves_concurrent_restrictions(
    tmp_path: Path,
    idp: FixtureIdp,
    mocker: MockerFixture,
    concurrent_admission: bool,
) -> None:
    config = settings(tmp_path, oidc_allowed_groups=["employees"])
    app = create_app(config)
    _, repository = app.state.components.oidc
    now = int(datetime.now(UTC).timestamp())
    if concurrent_admission:
        repository.reconcile(
            OidcIdentity(ISSUER, "employee-1", Role.ADMIN, now - 2), None
        )
    idp.claims.update(iat=now)
    idp.claims.pop("groups")
    idp.userinfo["groups"] = ["employees", "admins"]
    request = idp.request
    observations = 0

    def overlap(outbound: httpx.Request) -> httpx.Response:
        nonlocal observations
        if outbound.url.path.endswith("/userinfo"):
            observations += 1
            if observations == 1:
                restriction = OidcIdentity(
                    ISSUER,
                    "employee-1",
                    Role.USER,
                    now - 1,
                    admitted=concurrent_admission,
                )
                if concurrent_admission:
                    repository.reconcile(restriction, None)
                else:
                    with pytest.raises(OidcLoginError):
                        repository.reconcile(restriction, None)
        return request(outbound)

    mocker.patch.object(idp, "request", side_effect=overlap)
    with TestClient(app, base_url=APP) as client:
        response = callback(client, start(client, idp))
        assert observations == 2
        if concurrent_admission:
            assert response.headers["location"] == "/convert"
            assert client.get("/api/v1/session").json()["role"] == "user"
        else:
            assert response.headers["location"] == "/login?sso=failed"
            assert client.get("/api/v1/session").status_code == 401
    with Session(repository.engine) as database:
        decision = database.get(ExternalIdentityRow, (ISSUER, "employee-1"))
        assert decision is not None
        assert decision.last_admitted is concurrent_admission
        assert (decision.user_id is not None) is concurrent_admission


@pytest.mark.parametrize("concurrent_admission", [False, True])
def test_userinfo_retry_fails_if_restriction_follows_first_conflict(
    tmp_path: Path,
    idp: FixtureIdp,
    mocker: MockerFixture,
    concurrent_admission: bool,
) -> None:
    config = settings(tmp_path, oidc_allowed_groups=["employees"])
    app = create_app(config)
    _, repository = app.state.components.oidc
    now = int(datetime.now(UTC).timestamp())
    if concurrent_admission:
        repository.reconcile(
            OidcIdentity(ISSUER, "employee-1", Role.ADMIN, now - 3), None
        )
    idp.claims.update(iat=now)
    idp.claims.pop("groups")
    idp.userinfo["groups"] = ["employees", "admins"]
    request = idp.request
    reconcile = repository.reconcile
    observations = 0

    def overlap(outbound: httpx.Request) -> httpx.Response:
        nonlocal observations
        if outbound.url.path.endswith("/userinfo"):
            observations += 1
            if observations == 1:
                reconcile(OidcIdentity(ISSUER, "employee-1", Role.ADMIN, now - 2), None)
        return request(outbound)

    def commit_restriction_after_conflict(
        identity: OidcIdentity, link: OidcLink | None
    ) -> User:
        try:
            return reconcile(identity, link)
        except OidcUserInfoConflict:
            if observations == 1:
                restriction = OidcIdentity(
                    ISSUER,
                    "employee-1",
                    Role.USER,
                    now - 1,
                    admitted=concurrent_admission,
                )
                if concurrent_admission:
                    reconcile(restriction, None)
                else:
                    with pytest.raises(OidcLoginError):
                        reconcile(restriction, None)
            raise

    mocker.patch.object(idp, "request", side_effect=overlap)
    mocker.patch.object(
        repository, "reconcile", side_effect=commit_restriction_after_conflict
    )
    with TestClient(app, base_url=APP) as client:
        assert (
            callback(client, start(client, idp)).headers["location"]
            == "/login?sso=failed"
        )
        assert observations == 2
        assert client.get("/api/v1/session").status_code == 401
    with Session(repository.engine) as database:
        decision = database.get(ExternalIdentityRow, (ISSUER, "employee-1"))
        assert decision is not None
        assert decision.last_admitted is concurrent_admission
        assert decision.last_role == Role.USER.value
