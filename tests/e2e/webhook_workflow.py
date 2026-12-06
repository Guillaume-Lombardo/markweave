"""Final-image signed webhook workflow against a private HTTPS receiver.

The receiver runs in its own container and prints every request it receives.
This workflow drives the API with a scoped Bearer token and a session, then
checks the delivered bytes, Standard Webhooks signatures (with an independent
verifier), rotation, redelivery, retry, redirect refusal, scope enforcement,
and log hygiene.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from scripts.container.api_workflow_smoke import multipart  # noqa: E402
from tests.e2e.service_workflow import (  # noqa: E402 - executable path bootstrap
    HttpResult,
    ServiceClient,
    WorkflowFailure,
    create_user,
    decode_object,
    error_payload,
    expect,
    json_request,
    required_string,
)

HOOK_ORIGIN = "https://hooks.e2e.test:8443"
PAYLOAD_KEYS = {"type", "job_id", "kind", "state", "error_code", "occurred_at"}
TOLERANCE_SECONDS = 300
TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "expired"})


def verify_signature(secret: str, headers: dict[str, str], body: bytes) -> None:
    """Independent Standard Webhooks check, as documented for receivers."""

    message_id = headers["webhook-id"]
    timestamp = headers["webhook-timestamp"]
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > TOLERANCE_SECONDS:
        raise WorkflowFailure("webhook signature: timestamp outside tolerance")
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
    for candidate in headers["webhook-signature"].split(" "):
        version, _, signature = candidate.partition(",")
        if version == "v1" and hmac.compare_digest(signature.encode(), expected):
            return
    raise WorkflowFailure("webhook signature: no matching signature")


class Bearer:
    """API client that authenticates with one scoped token and no cookie."""

    def __init__(self, base_url: str, token: str) -> None:
        self._client = ServiceClient(base_url)
        self._headers = {"Authorization": f"Bearer {token}"}

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> HttpResult:
        if payload is not None:
            body = json.dumps(payload).encode()
            content_type = "application/json"
        return self._client.request(
            method, path, body=body, content_type=content_type, headers=self._headers
        )


class Receiver:
    """Reads the receiver container's request log."""

    def __init__(self, container: str) -> None:
        self._container = container

    def requests(self) -> list[dict[str, Any]]:
        completed = subprocess.run(
            ["podman", "logs", self._container],
            capture_output=True,
            check=True,
            text=True,
            timeout=30,
        )
        records = []
        for line in completed.stdout.splitlines():
            if line.startswith("{"):
                record = json.loads(line)
                record["body"] = base64.b64decode(record["body"])
                records.append(record)
        return records

    def wait_for(
        self,
        matches: Callable[[dict[str, Any]], bool],
        operation: str,
        *,
        count: int = 1,
        timeout_seconds: float = 60,
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            found = [record for record in self.requests() if matches(record)]
            if len(found) >= count:
                return found
            time.sleep(0.25)
        raise WorkflowFailure(f"{operation}: receiver did not get the delivery")


def _payload(record: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = json.loads(record["body"])
    except json.JSONDecodeError, UnicodeDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _event(path: str, event_type: str, job_id: str | None = None):
    def matches(record: dict[str, Any]) -> bool:
        payload = _payload(record)
        return (
            record["path"] == path
            and payload.get("type") == event_type
            and (job_id is None or payload.get("job_id") == job_id)
        )

    return matches


def require_error(result: HttpResult, status: int, code: str, operation: str) -> None:
    expect(result, status, operation)
    if error_payload(result).get("code") != code:
        raise WorkflowFailure(f"{operation}: stable error code {code} missing")


def create_token(client: ServiceClient, name: str, scopes: list[str]) -> str:
    result = json_request(
        client,
        "POST",
        "/api/v1/tokens",
        {"name": name, "scopes": scopes, "expires_in_days": 1},
        expected=201,
        operation=f"create token {name}",
    )
    return required_string(decode_object(result, "create token"), "token", "token")


def create_endpoint(api: Bearer, target: str) -> dict[str, Any]:
    result = api.request("POST", "/api/v1/webhooks", {"url": HOOK_ORIGIN + target})
    expect(result, 201, f"create webhook {target.split('?', maxsplit=1)[0]}")
    endpoint = decode_object(result, "create webhook")
    if endpoint.get("destination") != HOOK_ORIGIN:
        raise WorkflowFailure("create webhook: destination must be the origin only")
    _, _, query = target.partition("?")
    if query and query.encode() in result.body:
        raise WorkflowFailure("create webhook: URL query was returned")
    if result.headers.get("cache-control") != "private, no-store":
        raise WorkflowFailure("create webhook: response must not be cached")
    required_string(endpoint, "secret", "create webhook")
    return endpoint


def submit(api: Bearer, source: bytes, filename: str) -> dict[str, Any]:
    body, content_type = multipart([("output", "docx")], [("source", filename, source)])
    result = api.request(
        "POST", "/api/v1/conversions", body=body, content_type=content_type
    )
    expect(result, 202, f"submit {filename}")
    location = result.headers.get("location", "")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        polled = api.request("GET", location)
        expect(polled, 200, "poll conversion")
        job = decode_object(polled, "poll conversion")
        if job.get("state") in TERMINAL_STATES:
            return job
        time.sleep(0.25)
    raise WorkflowFailure(f"submit {filename}: terminal state timeout")


def deliveries(api: Bearer, endpoint_id: str) -> list[dict[str, Any]]:
    result = api.request("GET", f"/api/v1/webhooks/{endpoint_id}/deliveries")
    expect(result, 200, "list deliveries")
    listed = decode_object(result, "list deliveries").get("deliveries")
    if not isinstance(listed, list):
        raise WorkflowFailure("list deliveries: deliveries array missing")
    return listed


def wait_for_delivery(
    api: Bearer,
    endpoint_id: str,
    matches: Callable[[dict[str, Any]], bool],
    operation: str,
    *,
    timeout_seconds: float = 60,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        for delivery in deliveries(api, endpoint_id):
            if matches(delivery):
                return delivery
        time.sleep(0.25)
    raise WorkflowFailure(f"{operation}: delivery state timeout")


def check_delivered_request(
    record: dict[str, Any], secret: str, expected: dict[str, Any]
) -> None:
    headers = record["headers"]
    if headers["content-type"] != "application/json":
        raise WorkflowFailure("delivery: JSON content type missing")
    if headers["user-agent"] != "Markweave-Webhooks/1":
        raise WorkflowFailure("delivery: user agent missing")
    if not headers["webhook-id"].startswith("msg_"):
        raise WorkflowFailure("delivery: message identifier missing")
    payload = _payload(record)
    if set(payload) != PAYLOAD_KEYS:
        raise WorkflowFailure("delivery: payload must contain exactly the D9 fields")
    for key, value in expected.items():
        if payload.get(key) != value:
            raise WorkflowFailure(f"delivery: unexpected {key}")
    verify_signature(secret, headers, record["body"])


def check_logs(container: str, forbidden: tuple[str, ...]) -> None:
    completed = subprocess.run(
        ["podman", "logs", container],
        capture_output=True,
        check=True,
        text=True,
        timeout=30,
    )
    logs = completed.stdout + completed.stderr
    if '"event":"webhook_delivery_succeeded"' not in logs:
        raise WorkflowFailure("logs: webhook delivery event missing")
    for value in forbidden:
        if value in logs:
            raise WorkflowFailure("logs: webhook destination or secret leaked")


def exercise(arguments: argparse.Namespace) -> None:  # noqa: PLR0912, PLR0915
    run_id = uuid.uuid4().hex[:10]
    query_secret = f"e2e-query-secret-{run_id}"
    admin = ServiceClient(arguments.base_url)
    admin.login(arguments.admin_username, arguments.admin_password)
    owner_name = f"e2e-hooks-{run_id}"
    owner_password = secrets.token_urlsafe(24)
    create_user(admin, owner_name, owner_password)
    owner = ServiceClient(arguments.base_url)
    owner.login(owner_name, owner_password)

    listed = owner.request("GET", "/api/v1/webhooks")
    expect(listed, 200, "list webhooks")
    if decode_object(listed, "list webhooks") != {"enabled": True, "endpoints": []}:
        raise WorkflowFailure("list webhooks: enabled empty list expected")

    api = Bearer(
        arguments.base_url,
        create_token(owner, "webhooks e2e", ["webhooks", "conversions"]),
    )
    conversions_only = Bearer(
        arguments.base_url, create_token(owner, "conversions e2e", ["conversions"])
    )
    expect(conversions_only.request("GET", "/api/v1/webhooks"), 403, "scope refusal")

    for url, operation in (
        ("https://127.0.0.1:8443/ok", "loopback literal"),
        ("http://hooks.e2e.test:8443/ok", "plain HTTP"),
        ("https://hooks.e2e.test:9443/ok", "port"),
        ("https://user@hooks.e2e.test:8443/ok", "userinfo"),
    ):
        require_error(
            api.request("POST", "/api/v1/webhooks", {"url": url}),
            422,
            "WEBHOOK_URL_NOT_ALLOWED",
            f"refuse {operation}",
        )

    ok = create_endpoint(api, f"/ok?token={query_secret}")
    redirect = create_endpoint(api, "/redirect")
    unavailable = create_endpoint(api, "/unavailable")
    secret = required_string(ok, "secret", "create webhook")
    receiver = Receiver(arguments.receiver_container)

    succeeded = submit(api, f"# Webhook E2E {run_id}\n\nBody.\n".encode(), "webhook.md")
    if succeeded.get("state") != "succeeded":
        raise WorkflowFailure("conversion: success expected")
    job_id = required_string(succeeded, "id", "conversion")
    record = receiver.wait_for(
        _event("/ok", "conversion.succeeded", job_id), "conversion.succeeded"
    )[0]
    if record["query"] != f"token={query_secret}":
        raise WorkflowFailure("delivery: endpoint query was not preserved")
    check_delivered_request(
        record,
        secret,
        {
            "job_id": job_id,
            "kind": "conversion",
            "state": "succeeded",
            "error_code": None,
        },
    )
    if run_id.encode() in record["body"]:
        raise WorkflowFailure("delivery: document content leaked into the payload")

    failed = submit(
        api,
        b"# File URI image\n\n![blocked](file:///image.png)\n",
        "file-uri-image.md",
    )
    if (failed.get("state"), failed.get("error_code")) != ("failed", "validation"):
        raise WorkflowFailure("conversion: validation failure expected")
    failed_record = receiver.wait_for(
        _event("/ok", "conversion.failed", failed["id"]), "conversion.failed"
    )[0]
    check_delivered_request(
        failed_record,
        secret,
        {"state": "failed", "error_code": failed.get("error_code")},
    )

    redirected = wait_for_delivery(
        api,
        redirect["id"],
        lambda item: item["job_id"] == job_id and item["state"] == "failed",
        "redirect",
    )
    if (redirected["last_error"], redirected["attempts"]) != ("redirect", 1):
        raise WorkflowFailure("redirect: must fail once without retry")
    message_id = record["headers"]["webhook-id"]
    for path in ("/ok", "/redirect"):
        sent = [
            item
            for item in receiver.requests()
            if item["path"] == path and item["headers"]["webhook-id"] == message_id
        ]
        if len(sent) != 1:
            raise WorkflowFailure("redirect: a redirect was followed or retried")
    retrying = wait_for_delivery(
        api,
        unavailable["id"],
        lambda item: item["job_id"] == job_id and item["attempts"] >= 1,
        "retry",
    )
    if (retrying["last_status"], retrying["last_error"]) != (503, "http_status"):
        raise WorkflowFailure("retry: 503 must be recorded")
    if retrying["state"] not in {"pending", "delivering"}:
        raise WorkflowFailure("retry: 503 must schedule another attempt")

    rotated = api.request("POST", f"/api/v1/webhooks/{ok['id']}/rotate-secret")
    expect(rotated, 200, "rotate secret")
    new_secret = required_string(decode_object(rotated, "rotate"), "secret", "rotate")
    if new_secret == secret:
        raise WorkflowFailure("rotate secret: a new secret is required")
    expect(api.request("POST", f"/api/v1/webhooks/{ok['id']}/test"), 202, "test ping")
    ping = receiver.wait_for(_event("/ok", "webhook.test"), "test ping")[0]
    if len(ping["headers"]["webhook-signature"].split(" ")) != 2:
        raise WorkflowFailure("rotation: both secrets must sign during the overlap")
    for active in (new_secret, secret):
        check_delivered_request(ping, active, {"kind": "test", "job_id": None})

    original = wait_for_delivery(
        api,
        ok["id"],
        lambda item: item["job_id"] == job_id and item["state"] == "succeeded",
        "redelivery source",
    )
    expect(
        api.request(
            "POST",
            f"/api/v1/webhooks/{ok['id']}/deliveries/{original['id']}/redeliver",
        ),
        202,
        "redeliver",
    )
    replays = receiver.wait_for(
        _event("/ok", "conversion.succeeded", job_id), "redelivery", count=2
    )
    if {replay["headers"]["webhook-id"] for replay in replays} != {message_id}:
        raise WorkflowFailure("redelivery: message identifier must be stable")
    check_delivered_request(replays[-1], new_secret, {"job_id": job_id})

    disabled = json_request(
        owner,
        "PATCH",
        f"/api/v1/webhooks/{unavailable['id']}",
        {"enabled": False},
        expected=200,
        operation="disable webhook",
    )
    if decode_object(disabled, "disable").get("disabled_reason") != "owner":
        raise WorkflowFailure("disable webhook: owner reason missing")
    wait_for_delivery(
        api,
        unavailable["id"],
        lambda item: item["job_id"] == job_id and item["state"] == "discarded",
        "disabled endpoint",
        timeout_seconds=90,
    )
    expect(
        owner.request("DELETE", f"/api/v1/webhooks/{redirect['id']}", mutate=True),
        204,
        "delete webhook",
    )
    require_error(
        api.request("GET", f"/api/v1/webhooks/{redirect['id']}"),
        404,
        "WEBHOOK_NOT_FOUND",
        "deleted webhook",
    )
    check_logs(
        arguments.application_container,
        (query_secret, "hooks.e2e.test", secret, new_secret, "whsec_"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--receiver-container", required=True)
    parser.add_argument("--application-container", required=True)
    parser.add_argument(
        "--admin-username",
        default=os.getenv("T21_ADMIN_USERNAME", "e2e-admin"),
    )
    parser.add_argument(
        "--admin-password",
        default=os.getenv("T21_ADMIN_PASSWORD", "e2e-admin-password"),
    )
    arguments = parser.parse_args(argv)
    try:
        exercise(arguments)
    except WorkflowFailure as error:
        print(f"webhook E2E failed: {error}", file=sys.stderr)
        return 1
    print(f"webhook E2E passed for {arguments.profile}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
