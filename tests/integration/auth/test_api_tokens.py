"""Scoped API credential security and lifecycle with the assembled SQLite service."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from markweave.api_token_format import API_TOKEN_RE
from markweave.auth.models import Role
from markweave.persistence import api_tokens as token_persistence
from markweave.persistence.retention import SqlRetentionRepository
from markweave.persistence.schema import ApiTokenAuditRow, ApiTokenRow, UserRow
from markweave.templates.validation import ValidatedTemplate
from tests.functional.test_auth_api import csrf, login, make_client, session_cookie

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]
USER_PASSWORD = "test-user-" + "password"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKWEAVE_MALWARE_SCANNING_MODE", "trusted-upstream")
    with make_client(tmp_path) as api:
        yield api


def session(client: TestClient, username: str = "admin", password: str | None = None):
    payload = login(client, username, password)
    cookie = session_cookie(client)
    client.cookies.clear()
    return {**csrf(payload), "Cookie": f"md_converter_session={cookie}"}


def create_user(client, admin, name):
    created = client.post(
        "/api/v1/admin/users",
        headers=admin,
        json={"username": name, "password": USER_PASSWORD},
    )
    assert created.status_code == 201
    return created.json()["id"], session(client, name, USER_PASSWORD)


def issue(client, session_headers, scopes=("conversions",), **kwargs):
    response = client.post(
        "/api/v1/tokens",
        headers=session_headers,
        json={"name": "integration", "scopes": scopes, **kwargs},
    )
    assert response.status_code == 201, response.status_code
    assert response.headers["Cache-Control"] == "private, no-store"
    payload = response.json()
    assert API_TOKEN_RE.fullmatch(payload["token"]) is not None
    return payload, bearer(payload["token"])


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


def engine(client):
    return client.app.state.components.owned_engines[0]


def test_bearer_only_scope_csrf_content_free_audit(client, mocker):
    admin = session(client)
    _, alice = create_user(client, admin, "alice")
    _, bob = create_user(client, admin, "bob")
    payload, authorization = issue(client, alice)
    token_id = payload["id"]

    compare = mocker.spy(secrets, "compare_digest")
    identity = client.get("/api/v1/whoami", headers=authorization)
    assert identity.status_code == 200
    assert identity.json()["token_id"] == token_id
    assert identity.json()["scopes"] == ["conversions"]
    assert compare.call_count == 1
    digest = compare.call_args.args[0]
    assert len(digest) == 32
    with Session(engine(client)) as database:
        row = database.get(ApiTokenRow, token_id)
        assert row is not None
        match = API_TOKEN_RE.fullmatch(payload["token"])
        assert match is not None
        if row.secret_digest != hashlib.sha256(match[2].encode()).digest():
            pytest.fail("Expected a SHA-256 digest of the token secret")
    assert client.get("/api/v1/templates", headers=authorization).status_code == 403
    submitted = client.post(
        "/api/v1/conversions",
        headers=authorization,
        data={"output": "docx"},
        files={"source": ("source.md", b"# Token job")},
    )
    assert submitted.status_code == 202
    path = f"/api/v1/conversions/{submitted.json()['id']}"
    assert client.get(path, headers=bob).status_code == 404
    assert client.get(path, headers=authorization).status_code == 200
    assert client.delete(path, headers={"Cookie": alice["Cookie"]}).status_code == 403
    for method, route in [
        ("POST", "/api/v1/login"),
        ("POST", "/api/v1/logout"),
        ("POST", "/api/v1/password"),
        ("GET", "/api/v1/session"),
        ("DELETE", "/api/v1/tokens"),
        ("GET", "/api/v1/admin/session-policy"),
        ("PUT", "/api/v1/admin/api-token-policy"),
        ("GET", "/api/v1/composer/capabilities"),
        ("POST", "/api/v1/reversions"),
        ("GET", "/api/v1/reversions/capabilities"),
    ]:
        assert client.request(method, route, headers=authorization).status_code == 401
    assert (
        client.get("/api/v1/whoami", headers=authorization | alice).status_code == 401
    )
    assert (
        client.get("/api/v1/whoami", headers=bearer("invalid") | alice).status_code
        == 401
    )
    assert (
        client.get("/api/v1/whoami", headers=alice).json()["authentication"]
        == "session"
    )
    assert (
        client.get(
            "/api/v1/whoami",
            headers=[
                ("Authorization", authorization["Authorization"]),
                ("Authorization", "Basic irrelevant"),
            ],
        ).status_code
        == 401
    )
    other_secret = "a" if payload["token"][-1] != "a" else "b"
    assert (
        client.get(
            "/api/v1/whoami", headers=bearer(payload["token"][:-1] + other_secret)
        ).status_code
        == 401
    )

    assert client.delete(f"/api/v1/tokens/{token_id}", headers=bob).status_code == 404
    assert client.get("/api/v1/tokens", headers=bob).json()["tokens"] == []
    listing = client.get("/api/v1/tokens", headers=alice).json()
    assert "token" not in listing["tokens"][0]
    assert listing["tokens"][0]["last_used_at"] is not None
    assert client.delete(f"/api/v1/tokens/{token_id}", headers=admin).status_code == 204
    assert client.delete(f"/api/v1/tokens/{token_id}", headers=admin).status_code == 204
    assert client.get("/api/v1/whoami", headers=authorization).status_code == 401

    admin_token, admin_auth = issue(client, admin, ("admin",))
    assert client.get("/api/v1/admin/users", headers=admin_auth).status_code == 200
    audits = client.get("/api/v1/audit", headers=admin).json()
    assert {
        "api_token_create",
        "api_token_revoke",
        "api_token_mutation",
        "api_token_refused",
        "api_token_admin_read",
    } <= {row["operation"] for row in audits}
    assert any(
        row.get("route") == "POST /api/v1/conversions" and row.get("request_id")
        for row in audits
    )
    assert {
        (row["status"], row["owner_id"], row["target_id"].replace("-", ""))
        for row in audits
        if row["operation"] == "api_token_refused"
    } == {(401, payload["owner_id"], token_id), (403, payload["owner_id"], token_id)}
    if (
        payload["token"] in str(audits)
        or admin_token["token"] in str(audits)
        or digest.hex() in str(audits)
    ):
        pytest.fail("A credential leaked into audit records")


def test_unverified_bearer_only_emits_safe_structured_logs(client, mocker):
    admin = session(client)
    created, _ = issue(client, admin)
    reserve_write = mocker.spy(token_persistence, "serialize_sqlite_write")
    log = mocker.patch("markweave.http.api_token_auth.log_event")
    candidates = ("malformed", f"mwk_{uuid4().hex}_{'x' * 43}", created["token"][:-1])
    match = API_TOKEN_RE.fullmatch(created["token"])
    assert match is not None
    wrong_secret = "x" if match[2][-1] != "x" else "y"
    wrong_digest = created["token"][:-1] + wrong_secret

    for value in (*candidates, wrong_digest):
        for path in ("/api/v1/whoami", "/api/v1/session", "/unregistered"):
            assert client.get(path, headers=bearer(value)).status_code == 401

    with Session(engine(client)) as database:
        assert (
            database.scalars(
                select(ApiTokenAuditRow).where(
                    ApiTokenAuditRow.operation == "api_token_refused"
                )
            ).all()
            == []
        )
    reserve_write.assert_not_called()
    assert (
        log.call_args_list == [mocker.call("api_token_refused", status_code=401)] * 12
    )


@pytest.mark.parametrize("reason", ["expired", "revoked", "renewal"])
def test_verified_refusal_is_attributed_to_its_token_and_owner(client, mocker, reason):
    admin = session(client)
    owner_id, owner = create_user(client, admin, "token-owner")
    created, authorization = issue(client, owner)
    if reason == "expired":
        clock = mocker.patch.object(client.app.state.components.api_tokens, "_clock")
        clock.now.return_value = datetime.fromisoformat(created["expires_at"])
    elif reason == "revoked":
        assert (
            client.delete(
                f"/api/v1/tokens/{created['id']}",
                headers=admin,
            ).status_code
            == 204
        )
    else:
        assert (
            client.patch(
                f"/api/v1/admin/users/{owner_id}/password-change-required",
                headers=admin,
                json={"required": True},
            ).status_code
            == 200
        )

    response = client.get("/api/v1/whoami", headers=authorization)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_API_TOKEN"
    audits = [
        row
        for row in client.get("/api/v1/audit", headers=admin).json()
        if row["operation"] == "api_token_refused"
    ]
    assert len(audits) == 1
    assert audits[0]["owner_id"] == audits[0]["actor_id"] == owner_id
    assert audits[0]["target_id"].replace("-", "") == created["id"]
    assert audits[0]["status"] == 401
    assert audits[0]["route"] == "GET /api/v1/whoami"
    assert audits[0]["request_id"] == response.headers["X-Correlation-ID"]


def test_rate_limit_audit_is_once_per_window_without_repeated_writes(client, mocker):
    admin = session(client)
    tokens = client.app.state.components.api_tokens
    mocker.patch.object(tokens._settings, "api_token_requests_per_minute", 1)
    clock = mocker.patch.object(tokens, "_clock")
    started = datetime.now(UTC)
    clock.now.return_value = started
    created, authorization = issue(client, admin)
    reserve_write = mocker.spy(token_persistence, "serialize_sqlite_write")

    for window in range(2):
        clock.now.return_value = started + timedelta(minutes=window)
        assert client.get("/api/v1/whoami", headers=authorization).status_code == 200
        clock.now.return_value += timedelta(seconds=10)
        first = client.get("/api/v1/whoami", headers=authorization)
        assert first.status_code == 429
        assert first.headers["Retry-After"] == "50"
        reserve_write.reset_mock()
        for _ in range(6):
            assert (
                client.get("/api/v1/whoami", headers=authorization).status_code == 429
            )
        reserve_write.assert_not_called()
        with Session(engine(client)) as database:
            rows = database.scalars(
                select(ApiTokenAuditRow)
                .where(ApiTokenAuditRow.status == 429)
                .order_by(ApiTokenAuditRow.created_at)
            ).all()
            assert len(rows) == window + 1
            assert rows[-1].target_id == created["id"]
            assert rows[-1].request_id == first.headers["X-Correlation-ID"]


def test_account_changes_recompute_and_revoke(client):
    admin = session(client)
    alice_id, alice = create_user(client, admin, "alice")
    assert (
        client.post(
            "/api/v1/tokens",
            headers=alice,
            json={"name": "Escalation", "scopes": ["admin"]},
        ).status_code
        == 403
    )
    _, auth = issue(client, alice, ("templates:write",))
    assert client.get("/api/v1/whoami", headers=auth).json()["scopes"] == [
        "templates:read",
        "templates:write",
    ]
    assert client.get("/api/v1/templates", headers=auth).status_code == 200
    assert client.get("/api/v1/admin/users", headers=auth).status_code == 403
    _, admin_auth = issue(client, admin, ("admin", "conversions"))
    with engine(client).begin() as connection:
        connection.execute(
            update(UserRow)
            .where(UserRow.normalized_username == "admin")
            .values(role=Role.USER.value)
        )
    assert client.get("/api/v1/admin/users", headers=admin_auth).status_code == 403
    assert client.get("/api/v1/whoami", headers=admin_auth).json()["scopes"] == [
        "conversions"
    ]
    with engine(client).begin() as connection:
        connection.execute(
            update(UserRow)
            .where(UserRow.normalized_username == "admin")
            .values(role=Role.ADMIN.value)
        )

    account = f"/api/v1/admin/users/{alice_id}"
    assert (
        client.patch(
            f"{account}/password-change-required",
            headers=admin,
            json={"required": True},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401
    renewal = session(client, "alice", USER_PASSWORD)
    assert (
        client.post(
            "/api/v1/password",
            headers=renewal,
            json={"password": "new-password", "confirmation": "new-password"},
        ).status_code
        == 204
    )
    assert client.get("/api/v1/whoami", headers=auth).status_code == 200

    assert (
        client.post(
            f"{account}/password", headers=admin, json={"password": USER_PASSWORD}
        ).status_code
        == 204
    )
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401
    _, auth = issue(client, session(client, "alice", USER_PASSWORD))
    assert (
        client.patch(
            f"{account}/active", headers=admin, json={"active": False}
        ).status_code
        == 200
    )
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401
    assert (
        client.patch(
            f"{account}/active", headers=admin, json={"active": True}
        ).status_code
        == 200
    )
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401


def test_policy_cap_expiry_rate_and_last_used(client, mocker):
    admin = session(client)
    tokens = client.app.state.components.api_tokens
    settings = tokens._settings
    mocker.patch.object(settings, "api_token_requests_per_minute", 2)
    mocker.patch.object(settings, "api_token_max_lifetime_days", 120)
    clock = mocker.patch.object(tokens, "_clock")
    current = datetime.now(UTC)
    clock.now.return_value = current
    first, auth = issue(client, admin)
    assert datetime.fromisoformat(first["expires_at"]) - current == timedelta(days=90)
    for scopes, days in [
        (("admin",), 91),
        (("conversions",), 121),
        (("conversions",), 366),
    ]:
        response = client.post(
            "/api/v1/tokens",
            headers=admin,
            json={"name": "Too long", "scopes": scopes, "expires_in_days": days},
        )
        assert response.status_code == 422
    for scopes in [[], ["reversions"]]:
        assert (
            client.post(
                "/api/v1/tokens",
                headers=admin,
                json={"name": "Invalid", "scopes": scopes},
            ).status_code
            == 422
        )

    assert client.get("/api/v1/whoami", headers=auth).status_code == 200
    clock.now.return_value = current + timedelta(seconds=10)
    assert client.get("/api/v1/whoami", headers=auth).status_code == 200
    throttle = client.get("/api/v1/whoami", headers=auth)
    assert throttle.status_code == 429
    assert throttle.headers["Retry-After"] == "50"
    listed = client.get("/api/v1/tokens", headers=admin).json()
    assert datetime.fromisoformat(listed["tokens"][0]["last_used_at"]) == current
    clock.now.return_value = current + timedelta(minutes=5)
    assert client.get("/api/v1/whoami", headers=auth).status_code == 200
    listed = client.get("/api/v1/tokens", headers=admin).json()
    assert (
        datetime.fromisoformat(listed["tokens"][0]["last_used_at"])
        == clock.now.return_value
    )
    clock.now.return_value = current + timedelta(days=90)
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401

    for _ in range(25):
        _, auth = issue(client, admin, expires_in_days=120)
    assert (
        client.post(
            "/api/v1/tokens",
            headers=admin,
            json={"name": "over cap", "scopes": ["conversions"]},
        ).status_code
        == 409
    )
    _, alice = create_user(client, admin, "alice")
    policy = "/api/v1/admin/api-token-policy"
    assert client.put(policy, headers=alice, json={"enabled": False}).status_code == 403
    assert client.put(policy, headers=admin, json={"enabled": False}).json() == {
        "enabled": False
    }
    assert client.put(policy, headers=admin, json={"enabled": False}).status_code == 200
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401
    assert (
        client.post(
            "/api/v1/tokens",
            headers=admin,
            json={"name": "Disabled", "scopes": ["conversions"]},
        ).status_code
        == 403
    )
    assert client.put(policy, headers=admin, json={"enabled": True}).json() == {
        "enabled": True
    }
    assert client.get("/api/v1/whoami", headers=auth).status_code == 200
    assert client.delete("/api/v1/tokens", headers=admin).status_code == 204
    assert client.get("/api/v1/whoami", headers=auth).status_code == 401
    issue(client, admin)

    database_engine = engine(client)
    with database_engine.begin() as connection:
        assert connection.scalar(select(ApiTokenAuditRow.id).limit(1)) is not None
    assert (
        SqlRetentionRepository(database_engine).cleanup_audits(
            cutoff_at=current + timedelta(days=366),
            completed_at=current + timedelta(days=366),
            limit=100,
        )
        > 0
    )
    with database_engine.connect() as connection:
        assert connection.scalar(select(ApiTokenAuditRow.id).limit(1)) is None


@pytest.mark.parametrize("operation", ["create", "replace"])
@pytest.mark.parametrize("stage", ["validation", "object-publication"])
def test_template_upload_rejects_token_revoked_before_publication(
    client, mocker, operation, stage
):
    admin = session(client)
    components = client.app.state.components
    template_bytes = b"validated-test-template"
    data = {
        "name": "Reference",
        "description": "Fixture",
        "expected_fonts": ["Calibri"],
    }
    files = {"content": ("reference.docx", template_bytes)}
    validated = ValidatedTemplate(
        hashlib.sha256(template_bytes).hexdigest(), (), (), (), ()
    )
    validator = mocker.patch.object(
        components.templates, "_validate_content", return_value=validated
    )
    request_headers = {}
    path = "/api/v1/templates"
    method = "POST"
    if operation == "replace":
        existing = client.post(path, headers=admin, data=data, files=files)
        assert existing.status_code == 201
        template_id = existing.json()["id"]
        path = f"/api/v1/templates/{template_id}/content"
        request_headers["If-Match"] = existing.headers["ETag"]
        method = "PUT"
        data = {"expected_fonts": ["Calibri"]}

    created, authorization = issue(client, admin, ("templates:write",))

    def revoke():
        response = client.delete(f"/api/v1/tokens/{created['id']}", headers=admin)
        assert response.status_code == 204

    def revoke_in_validator(*_args):
        revoke()
        return validated

    original_put = components.object_store.put

    def revoke_in_put(*args):
        original_put(*args)
        revoke()

    if stage == "validation":
        validator.side_effect = revoke_in_validator
    else:
        mocker.patch.object(components.object_store, "put", side_effect=revoke_in_put)

    failure = client.request(
        method,
        path,
        headers=authorization | request_headers,
        data=data,
        files=files,
    )
    assert failure.status_code == 401
    assert failure.json()["error"]["code"] == "INVALID_API_TOKEN"
    if operation == "create":
        assert client.get("/api/v1/templates", headers=admin).json()["total"] == 0
    else:
        versions = client.get(
            f"/api/v1/templates/{template_id}/versions", headers=admin
        )
        assert len(versions.json()) == 1
