"""Profile-agnostic service workflow against the deployed final image.

This module is an executable E2E driver, not a Pytest test. Container orchestration
invokes its subcommands before and after disruptive scenarios. Failure evidence is
deliberately bounded and never contains credentials or uploaded document bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import struct
import subprocess
import sys
import time
import uuid
import zipfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

from pypdf import PdfReader

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from markweave.conversion.document_options import PdfProfile  # noqa: E402
from markweave.templates.validation import PANDOC_REQUIRED_STYLES  # noqa: E402
from scripts.container.api_workflow_smoke import (  # noqa: E402 - executable path bootstrap
    candidate_reference,
    multipart,
)
from tests.golden.citations import (  # noqa: E402 - executable path bootstrap
    CORPUS as CITATION_CORPUS,
)
from tests.golden.citations import (  # noqa: E402 - executable path bootstrap
    DEFAULT_STYLE_WARNING,
    LINKS_WARNING,
    MISSING_WARNING,
    STYLES,
    assert_citations_docx,
    assert_citations_pdf,
    citation_archive,
)
from tests.golden.cross_references import (  # noqa: E402 - executable path bootstrap
    UNRESOLVED_WARNING,
    assert_cross_reference_openxml,
    assert_cross_reference_pdf,
    cross_reference_archive,
)
from tests.golden.document_structure import (  # noqa: E402 - executable path bootstrap
    DOCUMENT_STRUCTURE,
    assert_populated_pdf_toc,
    assert_structure_docx,
)
from tests.golden.html_block_boundaries import (  # noqa: E402 - executable path bootstrap
    BOUNDARY_CASES,
    assert_boundary_docx,
)
from tests.golden.html_odt import (  # noqa: E402 - executable path bootstrap
    assert_self_contained_html,
    odt_parts,
    odt_table_of_contents_entries,
)
from tests.golden.html_policy import (  # noqa: E402 - executable path bootstrap
    assert_html_docx,
    assert_html_pdf,
    assert_html_pptx,
    html_source_package,
)
from tests.golden.pdf_profiles import (  # noqa: E402 - executable path bootstrap
    PDF_CUSTOM_STYLE,
    PDF_PROFILE_CORPUS,
    assert_exported_pdf_profile,
)

TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "expired"})
EXPIRATION_SCHEMA = "t21-service-expiration-v1"
# Cleanup runs every second in the E2E runtime; this bounds how late after its
# retention deadline a retained result may still be observed unexpired.
EXPIRATION_GRACE_SECONDS = 30.0
REQUIRED_METRICS = frozenset(
    {
        "md_converter_queue_depth",
        "md_converter_queue_oldest_age_seconds",
        "md_converter_active_jobs",
        "md_converter_reversion_queue_depth",
        "md_converter_reversion_queue_oldest_age_seconds",
        "md_converter_reversion_active_jobs",
        "md_converter_shared_capacity_used",
        "md_converter_reversion_proof_blocked_attempts",
        "md_converter_reversion_proof_ack_backlog",
        "md_converter_reversion_reconciliation_pending",
    }
)
EXPECTED_FONTS = (
    "Aptos",
    "Aptos Display",
    "Calibri",
    "Cambria",
    "Cambria Math",
    "Consolas",
    "Courier New",
    "Times New Roman",
)


class WorkflowFailure(RuntimeError):
    """A concise failure safe to persist as E2E evidence."""


@dataclass(frozen=True, slots=True)
class HttpResult:
    status: int
    headers: dict[str, str]
    body: bytes
    set_cookies: tuple[str, ...]


class ServiceClient:
    """Small HTTP(S) client with explicit secure-session cookie handling."""

    def __init__(self, base_url: str) -> None:
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base URL must be an absolute HTTP(S) URL")
        if parsed.query or parsed.fragment:
            raise ValueError("base URL must not contain a query or fragment")
        self._scheme = parsed.scheme
        self._host = parsed.hostname
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._prefix = parsed.path.rstrip("/")
        self._cookie = ""
        self.csrf = ""

    def request(  # noqa: PLR0913 - explicit transport options
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
        mutate: bool = False,
        headers: dict[str, str] | None = None,
        timeout: float = 30,
    ) -> HttpResult:
        request_headers = dict(headers or {})
        if self._cookie:
            request_headers["Cookie"] = self._cookie
        if content_type:
            request_headers["Content-Type"] = content_type
        if mutate:
            request_headers["X-CSRF-Token"] = self.csrf
        connection_type = (
            http.client.HTTPSConnection
            if self._scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_type(self._host, self._port, timeout=timeout)
        try:
            connection.request(
                method, f"{self._prefix}{path}", body=body, headers=request_headers
            )
            response = connection.getresponse()
            content = response.read()
            raw_headers = tuple(response.getheaders())
        finally:
            connection.close()
        response_headers = {name.casefold(): value for name, value in raw_headers}
        set_cookies = tuple(
            value for name, value in raw_headers if name.casefold() == "set-cookie"
        )
        for value in set_cookies:
            first = value.split(";", 1)[0]
            if first.startswith("md_converter_session="):
                session = first.removeprefix("md_converter_session=")
                self._cookie = f"md_converter_session={session}" if session else ""
        return HttpResult(response.status, response_headers, content, set_cookies)

    def login(
        self,
        username: str,
        password: str,
        *,
        origin: str | None = None,
        expected: int = 200,
    ) -> dict[str, Any]:
        headers = {"Origin": origin} if origin is not None else None
        result = self.request(
            "POST",
            "/api/v1/login",
            body=json.dumps({"username": username, "password": password}).encode(),
            content_type="application/json",
            headers=headers,
        )
        expect(result, expected, "login")
        if expected != 200:
            return error_payload(result)
        payload = decode_object(result, "login")
        self.csrf = required_string(payload, "csrf_token", "login")
        cookie = next(
            (
                value
                for value in result.set_cookies
                if value.startswith("md_converter_session=")
            ),
            "",
        )
        lowered = cookie.casefold()
        if not all(
            attribute in lowered for attribute in ("httponly", "secure", "samesite=lax")
        ):
            raise WorkflowFailure("login: secure session cookie contract is missing")
        return payload


def expect(result: HttpResult, expected: int, operation: str) -> None:
    """Require one status without including response content in failures."""

    if result.status != expected:
        code = error_payload(result).get("code", "UNKNOWN")
        raise WorkflowFailure(
            f"{operation}: HTTP {result.status}, expected {expected}, code {code}"
        )


def error_payload(result: HttpResult) -> dict[str, Any]:
    try:
        payload = json.loads(result.body)
    except json.JSONDecodeError, UnicodeDecodeError:
        return {}
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    return error if isinstance(error, dict) else {}


def decode_object(result: HttpResult, operation: str) -> dict[str, Any]:
    try:
        payload = json.loads(result.body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise WorkflowFailure(f"{operation}: invalid JSON response") from error
    if not isinstance(payload, dict):
        raise WorkflowFailure(f"{operation}: JSON object response required")
    return payload


def required_string(payload: dict[str, Any], key: str, operation: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise WorkflowFailure(f"{operation}: missing {key}")
    return value


def json_request(  # noqa: PLR0913 - explicit expected-response contract
    client: ServiceClient,
    method: str,
    path: str,
    payload: dict[str, Any],
    *,
    expected: int,
    operation: str,
    headers: dict[str, str] | None = None,
) -> HttpResult:
    result = client.request(
        method,
        path,
        body=json.dumps(payload).encode(),
        content_type="application/json",
        mutate=True,
        headers=headers,
    )
    expect(result, expected, operation)
    return result


def create_user(admin: ServiceClient, username: str, password: str) -> dict[str, Any]:
    result = json_request(
        admin,
        "POST",
        "/api/v1/admin/users",
        {"username": username, "password": password},
        expected=201,
        operation=f"create {username}",
    )
    return decode_object(result, f"create {username}")


def exercise_idle_session_policy(
    admin: ServiceClient, standard_user: ServiceClient
) -> None:
    """Verify final-image authorization, concurrency, and atomic role policy state."""
    forbidden = standard_user.request("GET", "/api/v1/admin/session-policy")
    expect(forbidden, 403, "standard-user session policy denial")

    current_result = admin.request("GET", "/api/v1/admin/session-policy")
    expect(current_result, 200, "read idle-session policy")
    current = decode_object(current_result, "read idle-session policy")
    etag = current_result.headers.get("etag", "")
    if not etag:
        raise WorkflowFailure("read idle-session policy: ETag is missing")
    if current.get("revision") == 0 and (
        current.get("user_idle_minutes"),
        current.get("admin_idle_minutes"),
    ) != (30, 15):
        raise WorkflowFailure("read idle-session policy: defaults mismatch")
    if current.get("absolute_lifetime_seconds") != 28_800:
        raise WorkflowFailure("read idle-session policy: absolute ceiling mismatch")
    if (
        current.get("user_idle_minutes_bounds")
        != {
            "minimum_minutes": 5,
            "default_minutes": 30,
            "maximum_minutes": 300,
        }
        or current.get("admin_idle_minutes_bounds")
        != {
            "minimum_minutes": 5,
            "default_minutes": 15,
            "maximum_minutes": 60,
        }
        or current.get("idle_minutes_granularity") != 1
    ):
        raise WorkflowFailure("read idle-session policy: authoritative bounds mismatch")

    def race(payload: dict[str, int]) -> HttpResult:
        return admin.request(
            "PUT",
            "/api/v1/admin/session-policy",
            body=json.dumps(payload).encode(),
            content_type="application/json",
            mutate=True,
            headers={"If-Match": etag},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = tuple(
            pool.map(
                race,
                (
                    {"user_idle_minutes": 300, "admin_idle_minutes": 60},
                    {"user_idle_minutes": 299, "admin_idle_minutes": 59},
                ),
            )
        )
    if sorted(outcome.status for outcome in outcomes) != [200, 412]:
        raise WorkflowFailure("concurrent idle-session policy update was not atomic")
    updated_result = next(outcome for outcome in outcomes if outcome.status == 200)
    updated = decode_object(updated_result, "update idle-session policy")
    if updated.get("revision") != int(current.get("revision", -1)) + 1:
        raise WorkflowFailure("update idle-session policy: revision mismatch")
    final = admin.request("GET", "/api/v1/admin/session-policy")
    expect(final, 200, "reread idle-session policy")
    if decode_object(final, "reread idle-session policy") != updated:
        raise WorkflowFailure("stale idle-session policy update changed state")
    audit_result = admin.request("GET", "/api/v1/audit?limit=100")
    expect(audit_result, 200, "idle-session policy audit")
    audits = json.loads(audit_result.body)
    if not isinstance(audits, list) or not any(
        record.get("operation") == "idle_session_policy_update"
        and record.get("target_version") == str(updated["revision"])
        and record.get("old_user_idle_minutes") == current["user_idle_minutes"]
        and record.get("new_user_idle_minutes") == updated["user_idle_minutes"]
        for record in audits
    ):
        raise WorkflowFailure("idle-session policy audit evidence is missing")


def require_runtime_metadata(  # noqa: PLR0913 - explicit expected metadata contract
    client: ServiceClient,
    *,
    source: str,
    template_id: str | None = None,
    version_id: str | None = None,
    preferred_id: str | None = None,
    fallback_id: str | None = None,
) -> None:
    """Require exact final-image limits and one consistent template selection."""
    options_result = client.request("GET", "/api/v1/conversion-options")
    expect(options_result, 200, "conversion options")
    options = decode_object(options_result, "conversion options")
    resolved = options.get("resolved_template")
    if (
        options_result.headers.get("cache-control") != "no-store"
        or options.get("conversion_upload_max_bytes") != 1_000_000
        or options.get("selection_source") != source
        or options.get("template_version_id") != version_id
        or (resolved.get("id") if isinstance(resolved, dict) else None) != template_id
        or (resolved.get("current_version_id") if isinstance(resolved, dict) else None)
        != version_id
    ):
        raise WorkflowFailure("conversion options: runtime metadata mismatch")
    context_result = client.request("GET", "/api/v1/template-context")
    expect(context_result, 200, "template context")
    context = decode_object(context_result, "template context")
    if (
        context_result.headers.get("cache-control") != "no-store"
        or context.get("template_max_archive_bytes") != 1_000_000
        or context.get("preferred_template_id") != preferred_id
        or context.get("system_fallback_template_id") != fallback_id
    ):
        raise WorkflowFailure("template context: runtime metadata mismatch")


def create_template(
    owner: ServiceClient,
    template_path: Path,
    *,
    run_id: str,
    document_options: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any]:
    fields = [
        ("name", f"T21 E2E {run_id}"),
        ("description", "Final-image service workflow"),
        *(("expected_fonts", family) for family in EXPECTED_FONTS),
        *document_options,
    ]
    body, content_type = multipart(
        fields,
        [
            (
                "content",
                "template.docx",
                candidate_reference(template_path.read_bytes()),
            )
        ],
    )
    result = owner.request(
        "POST",
        "/api/v1/templates",
        body=body,
        content_type=content_type,
        mutate=True,
    )
    expect(result, 201, "create template")
    return decode_object(result, "create template")


def _zip_fixture(
    entries: list[tuple[str, bytes]], *, compression: int = zipfile.ZIP_DEFLATED
) -> bytes:
    """Build one deterministic regular-file ZIP fixture."""

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in entries:
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            member.compress_type = compression
            archive.writestr(member, content)
    return output.getvalue()


def _rewrite_docx(
    content: bytes,
    *,
    replacements: dict[str, bytes] | None = None,
    additions: list[tuple[str, bytes]] | None = None,
) -> bytes:
    """Rewrite selected OpenXML parts while retaining the source member metadata."""

    replacement_parts = replacements or {}
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(content)) as source,
        zipfile.ZipFile(output, "w") as target,
    ):
        for member in source.infolist():
            target.writestr(
                member,
                replacement_parts.get(member.filename, source.read(member)),
            )
        for name, payload in additions or []:
            member = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            member.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(member, payload)
    return output.getvalue()


def template_rejection_fixtures(
    template: bytes,
) -> dict[str, tuple[bytes, tuple[str, ...]]]:
    """Create bounded candidates for the four final-image activation rejections."""

    candidate = candidate_reference(template)
    with zipfile.ZipFile(io.BytesIO(candidate)) as archive:
        relationships = ElementTree.fromstring(  # noqa: S314 - trusted generated fixture
            archive.read("word/_rels/document.xml.rels")
        )
        styles = ElementTree.fromstring(  # noqa: S314 - trusted generated fixture
            archive.read("word/styles.xml")
        )

    relationship_namespace = (
        "http://schemas.openxmlformats.org/package/2006/relationships"
    )
    ElementTree.SubElement(
        relationships,
        f"{{{relationship_namespace}}}Relationship",
        {
            "Id": "rIdFinalImageExternal",
            "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            "Target": "https://attacker.invalid/private.png",
            "TargetMode": "External",
        },
    )
    word_namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    missing_style_id = PANDOC_REQUIRED_STYLES[0].style_id
    missing_style = next(
        node
        for node in styles.findall(f"{{{word_namespace}}}style")
        if node.attrib.get(f"{{{word_namespace}}}styleId") == missing_style_id
    )
    styles.remove(missing_style)

    return {
        "active_content": (
            _rewrite_docx(candidate, additions=[("word/vbaProject.bin", b"bounded")]),
            EXPECTED_FONTS,
        ),
        "external_relationship": (
            _rewrite_docx(
                candidate,
                replacements={
                    "word/_rels/document.xml.rels": ElementTree.tostring(
                        relationships, encoding="utf-8", xml_declaration=True
                    )
                },
            ),
            EXPECTED_FONTS,
        ),
        "required_styles": (
            _rewrite_docx(
                candidate,
                replacements={
                    "word/styles.xml": ElementTree.tostring(
                        styles, encoding="utf-8", xml_declaration=True
                    )
                },
            ),
            EXPECTED_FONTS,
        ),
        "font_contract": (
            candidate,
            (*EXPECTED_FONTS, "Unsupported Final Image Font"),
        ),
    }


def reject_template_candidate(
    client: ServiceClient,
    content: bytes,
    fonts: tuple[str, ...],
    *,
    expected_code: str,
) -> None:
    """Require one candidate to fail at the final-image HTTP activation boundary."""

    body, content_type = multipart(
        [
            ("name", f"Rejected {expected_code}"),
            ("description", "Bounded final-image rejection fixture"),
            *(("expected_fonts", family) for family in fonts),
        ],
        [("content", "rejected-template.docx", content)],
    )
    result = client.request(
        "POST",
        "/api/v1/templates",
        body=body,
        content_type=content_type,
        mutate=True,
    )
    expect(result, 422, f"reject {expected_code}")
    if error_payload(result).get("code") != expected_code:
        raise WorkflowFailure(f"reject {expected_code}: stable error code missing")


def submit_conversion(  # noqa: PLR0913 - explicit conversion submission contract
    client: ServiceClient,
    template: dict[str, Any] | None,
    output: str,
    source: bytes,
    *,
    idempotency_key: str | None = None,
    filename: str = "source.md",
    document_options: tuple[tuple[str, str], ...] = (),
    strict: bool = False,
) -> tuple[dict[str, Any], str]:
    fields = [("output", output), *document_options]
    if template is not None:
        fields.extend(
            [
                ("template_id", required_string(template, "id", "template")),
                (
                    "template_version_id",
                    required_string(template, "current_version_id", "template"),
                ),
            ]
        )
    if strict:
        fields.append(("strict", "true"))
    body, content_type = multipart(fields, [("source", filename, source)])
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    result = client.request(
        "POST",
        "/api/v1/conversions",
        body=body,
        content_type=content_type,
        mutate=True,
        headers=headers,
    )
    expect(result, 202, f"submit {output}")
    job = decode_object(result, f"submit {output}")
    location = result.headers.get("location", "")
    correlation = result.headers.get("x-correlation-id", "")
    validate_submission_contract(job, location, correlation)
    return job, location


def validate_submission_contract(
    job: dict[str, Any], location: str, correlation: str
) -> None:
    """Validate independent durable-response invariants with precise safe errors."""

    job_id = required_string(job, "id", "conversion")
    expected_location = f"/api/v1/conversions/{job_id}"
    if not location:
        raise WorkflowFailure("submit conversion: Location header is missing")
    if location != expected_location:
        raise WorkflowFailure("submit conversion: Location does not match job identity")
    if not correlation:
        raise WorkflowFailure("submit conversion: correlation header is missing")
    try:
        correlation_uuid = uuid.UUID(correlation)
    except ValueError as error:
        raise WorkflowFailure(
            "submit conversion: correlation UUID is invalid"
        ) from error
    if correlation_uuid.version != 4:
        raise WorkflowFailure("submit conversion: correlation UUID is not version 4")
    job_correlation = required_string(job, "correlation_id", "conversion")
    if job_correlation != correlation:
        raise WorkflowFailure(
            "submit conversion: response and durable correlation identifiers differ "
            f"(header={correlation}, durable={job_correlation})"
        )


def wait_for_job(
    client: ServiceClient, location: str, *, timeout_seconds: float = 180
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = client.request("GET", location)
        expect(result, 200, "poll conversion")
        job = decode_object(result, "poll conversion")
        if job.get("state") in TERMINAL_STATES:
            return job
        time.sleep(0.25)
    raise WorkflowFailure("poll conversion: terminal state timeout")


def wait_for_running_job(
    client: ServiceClient, location: str, *, timeout_seconds: float = 120
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = client.request("GET", location)
        expect(result, 200, "poll running conversion")
        job = decode_object(result, "poll running conversion")
        if job.get("state") == "running":
            return job
        if job.get("state") in TERMINAL_STATES:
            raise WorkflowFailure("poll running conversion: job terminated too early")
        time.sleep(0.05)
    raise WorkflowFailure("poll running conversion: claim timeout")


def long_mermaid_source(diagrams: int = 8) -> bytes:
    """Build bounded work that keeps the real Mermaid pipeline cancellable."""

    if not 1 <= diagrams <= 20:
        raise ValueError("diagram count must be between 1 and 20")
    blocks = [
        f"## Diagram {index}\n\n```mermaid\nflowchart LR\nA{index}-->B{index}\n```"
        for index in range(1, diagrams + 1)
    ]
    return ("# Cancellation workflow\n\n" + "\n\n".join(blocks) + "\n").encode()


def multipage_markdown(paragraphs: int = 400) -> bytes:
    """Build a bounded source guaranteed to exceed a five-page PDF policy."""

    if not 100 <= paragraphs <= 1_000:
        raise ValueError("paragraph count must be between 100 and 1000")
    paragraph = "Bounded final-image PDF validation text. " * 8
    body = "\n\n".join(f"{index}. {paragraph}" for index in range(paragraphs))
    return f"# PDF output limit\n\n{body}\n".encode()


def retain_conversion_artifact(
    artifact_dir: Path | None, *, job_id: str, output: str, content: bytes
) -> None:
    if artifact_dir is None:
        return
    directory = artifact_dir / "conversion-results"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    extension = "zip" if output == "both" else output
    path = directory / f"{uuid.UUID(job_id)}.{extension}"
    path.write_bytes(content)
    os.chmod(path, 0o600)


def validate_pdf(content: bytes, output: str, page_range: range | None) -> None:
    if not content.startswith(b"%PDF-"):
        raise WorkflowFailure(f"download {output}: invalid PDF")
    if page_range is not None:
        page_count = len(PdfReader(io.BytesIO(content)).pages)
        if page_count not in page_range:
            raise WorkflowFailure(f"quickstart PDF: unexpected page count {page_count}")
        print(f"Quickstart PDF contains {page_count} pages.")


def validate_result(  # noqa: PLR0912, PLR0915 - one final artifact contract covers all outputs
    client: ServiceClient,
    job: dict[str, Any],
    output: str,
    artifact_dir: Path | None = None,
    *,
    pdf_page_range: range | None = None,
) -> None:
    path = f"/api/v1/conversions/{required_string(job, 'id', 'result')}/result"
    result = client.request("GET", path)
    expect(result, 200, f"download {output}")
    retain_conversion_artifact(
        artifact_dir,
        job_id=required_string(job, "id", "result"),
        output=output,
        content=result.body,
    )
    if result.headers.get("cache-control") != "private, no-store":
        raise WorkflowFailure(f"download {output}: private cache contract missing")
    embedded_manifest: bytes | None = None
    if output == "docx":
        validate_docx(result.body, "DOCX result")
        manifest_response = client.request("GET", f"{path}/manifest")
        if job.get("document_options") is None:
            expect(manifest_response, 409, "legacy DOCX manifest denial")
        else:
            expect(manifest_response, 200, "DOCX manifest download")
            manifest = decode_object(manifest_response, "DOCX manifest")
            if (
                manifest.get("schema_version") != 3
                or manifest.get("document_options") != job["document_options"]
                or manifest.get("output_docx_sha256")
                != hashlib.sha256(result.body).hexdigest()
            ):
                raise WorkflowFailure("DOCX manifest invariants mismatch")
        return
    if output == "both":
        try:
            with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
                if archive.namelist() != [
                    "document.docx",
                    "document.pdf",
                    "traceability.json",
                ]:
                    raise WorkflowFailure("BOTH result: unexpected archive members")
                validate_docx(archive.read("document.docx"), "BOTH DOCX")
                pdf = archive.read("document.pdf")
                embedded_manifest = archive.read("traceability.json")
        except zipfile.BadZipFile as error:
            raise WorkflowFailure("BOTH result: invalid ZIP") from error
    else:
        pdf = result.body
    validate_pdf(pdf, output, pdf_page_range)
    manifest_result = client.request("GET", f"{path}/manifest")
    expect(manifest_result, 200, f"download {output} manifest")
    manifest = decode_object(manifest_result, f"download {output} manifest")
    schema_version = manifest.get("schema_version")
    job_template_mode = job.get("template_mode")
    if type(schema_version) is not int:
        template_mode = None
        compatible_mode = False
    elif schema_version == 1:
        template_mode = "versioned"
        compatible_mode = job_template_mode is None and "template_mode" not in manifest
    else:
        template_mode = manifest.get("template_mode")
        compatible_mode = (
            schema_version in {2, 3, 4} and template_mode == job_template_mode
        )
    if (
        not compatible_mode
        or manifest.get("document_options") != job.get("document_options")
        or manifest.get("output_format") != "pdf"
        or manifest.get("output_pdf_sha256") != hashlib.sha256(pdf).hexdigest()
        or manifest.get("output_pdf_bytes") != len(pdf)
    ):
        raise WorkflowFailure(f"download {output}: manifest invariants mismatch")
    template_values = (
        manifest.get("template_id"),
        manifest.get("template_version"),
        manifest.get("template_sha256"),
    )
    if template_mode == "pandoc-default":
        if any(value is not None for value in template_values):
            raise WorkflowFailure(
                f"download {output}: default manifest invented template identity"
            )
    elif (
        template_mode != "versioned"
        or manifest.get("template_id") != job.get("template_id")
        or not all(isinstance(value, str) and value for value in template_values)
    ):
        raise WorkflowFailure(
            f"download {output}: versioned manifest identity mismatch"
        )
    if embedded_manifest is not None and embedded_manifest != manifest_result.body:
        raise WorkflowFailure("BOTH result: embedded and sidecar manifests differ")


def exercise_document_structure(
    owner: ServiceClient, template_path: Path, *, run_id: str
) -> None:
    template = create_template(
        owner,
        template_path,
        run_id=f"{run_id}-structure",
        document_options=(
            ("toc", "true"),
            ("toc_depth", "2"),
            ("number_sections", "true"),
        ),
    )
    source = (REPOSITORY_ROOT / DOCUMENT_STRUCTURE).read_bytes()
    for output, overrides, expected in (
        (
            "both",
            (("toc_depth", "1"),),
            {"toc": True, "toc_depth": 1, "number_sections": True},
        ),
        (
            "docx",
            (("toc", "false"), ("number_sections", "false")),
            {"toc": False, "toc_depth": 2, "number_sections": False},
        ),
    ):
        job, location = submit_conversion(
            owner, template, output, source, document_options=overrides
        )
        if job.get("document_options") != expected:
            raise WorkflowFailure(
                "document structure: effective options were not frozen"
            )
        terminal = wait_for_job(owner, location)
        if terminal.get("state") != "succeeded":
            raise WorkflowFailure(
                f"document structure: {output} conversion did not succeed"
            )
        validate_result(owner, terminal, output)
        result = owner.request("GET", f"{location}/result")
        expect(result, 200, f"download document structure {output}")
        if output == "both":
            with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
                assert_structure_docx(
                    archive.read("document.docx"), toc=True, numbered=True
                )
                assert_populated_pdf_toc(archive.read("document.pdf"))
        else:
            assert_structure_docx(result.body, toc=False, numbered=False)


def exercise_pdf_profiles(
    owner: ServiceClient, template_path: Path, *, run_id: str, artifact_dir: Path | None
) -> None:
    template = create_template(
        owner,
        template_path,
        run_id=f"{run_id}-pdf-profiles",
        document_options=(("pdf_profile", "pdf-a-2b"),),
    )
    source = (REPOSITORY_ROOT / PDF_PROFILE_CORPUS).read_bytes() + (
        "\n\n" + PDF_CUSTOM_STYLE
    ).encode()
    for profile, overrides in (
        (PdfProfile.PDF_A_2B, ()),
        (PdfProfile.TAGGED, (("pdf_profile", "tagged"),)),
    ):
        job, location = submit_conversion(
            owner, template, "pdf", source, document_options=overrides
        )
        if job["document_options"]["pdf_profile"] != profile:
            raise WorkflowFailure("PDF export profile was not frozen")
        terminal = wait_for_job(owner, location)
        if terminal.get("state") != "succeeded" or terminal.get("warnings"):
            raise WorkflowFailure(f"PDF conversion did not apply the {profile} profile")
        validate_result(owner, terminal, "pdf")
        manifest = owner.request("GET", f"{location}/result/manifest")
        expect(manifest, 200, "PDF profile manifest")
        metadata = decode_object(manifest, "PDF profile manifest")
        if (
            metadata["schema_version"] != 4
            or metadata["pdf_profile_applied"] is not True
        ):
            raise WorkflowFailure("PDF traceability did not record the applied profile")
        result = owner.request("GET", f"{location}/result")
        expect(result, 200, "PDF profile result")
        assert_exported_pdf_profile(result.body, profile)
        if profile is PdfProfile.PDF_A_2B and artifact_dir is not None:
            artifact_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            (artifact_dir / "pdf-a-2b.pdf").write_bytes(result.body)


def exercise_cross_references(owner: ServiceClient) -> None:
    source = cross_reference_archive()
    for output in ("both", "pptx"):
        body, content_type = multipart(
            [("output", output)],
            [("source", "references.zip", source)],
        )
        response = owner.request(
            "POST",
            "/api/v1/conversions",
            body=body,
            content_type=content_type,
            mutate=True,
        )
        expect(response, 202, f"submit cross-references for {output}")
        location = response.headers["location"]
        terminal = wait_for_job(owner, location)
        if terminal.get("state") != "succeeded":
            raise WorkflowFailure(
                f"cross-reference conversion did not succeed for {output}"
            )
        expected_warnings = []
        if output == "pptx":
            expected_warnings.append(
                "[slide_layout] Layout overflow is not measured automatically. "
                "Review the generated slides before presenting."
            )
        expected_warnings.append(UNRESOLVED_WARNING)
        if terminal.get("warnings") != expected_warnings:
            raise WorkflowFailure(f"cross-reference warnings differ for {output}")
        result = owner.request("GET", f"{location}/result")
        expect(result, 200, f"download cross-references for {output}")
        if output == "both":
            with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
                assert_cross_reference_openxml(archive.read("document.docx"), "docx")
                assert_cross_reference_pdf(archive.read("document.pdf"))
        else:
            assert_cross_reference_openxml(result.body, "pptx")


def exercise_citations(
    admin: ServiceClient, owner: ServiceClient, other: ServiceClient, run_id: str
) -> None:
    style = (STYLES / "harvard-cite-them-right-1.csl").read_bytes()
    replacement = (STYLES / "ieee-1.csl").read_bytes()
    body, media_type = multipart(
        [
            ("name", f"Citation style {run_id}"),
            ("description", "An immutable citation style"),
            ("expected_fonts", ""),
        ],
        [("content", "style.csl", style)],
    )
    for actor, status in ((owner, 403), (admin, 201)):
        created = actor.request(
            "POST",
            "/api/v1/citation-styles",
            body=body,
            content_type=media_type,
            mutate=True,
        )
        expect(created, status, "create a citation style")
    template = decode_object(created, "create a citation style")
    template_path = f"/api/v1/citation-styles/{template['id']}"
    version_id = template["current_version_id"]
    selector = f"{template['id']}/{version_id}"
    body, media_type = multipart(
        [("expected_fonts", "")], [("content", "replacement.csl", replacement)]
    )
    for actor, status in ((other, 403), (admin, 201)):
        response = actor.request(
            "PUT",
            f"{template_path}/content",
            body=body,
            content_type=media_type,
            mutate=True,
            headers={"If-Match": created.headers["etag"]},
        )
        expect(response, status, "replace a citation style")
    old = owner.request("GET", f"{template_path}/versions/{version_id}/content")
    expect(old, 200, "download the original citation style version")
    if old.body != style:
        raise WorkflowFailure("citation style bytes changed when replaced")

    references = json.loads((CITATION_CORPUS / "references.json").read_bytes())
    references[0]["note"] = "DOI: javascript://example.test/reference"
    for source, expected_warnings in (
        (citation_archive("references.bib", style=selector), [MISSING_WARNING]),
        (
            citation_archive(style=None, bibliography=json.dumps(references).encode()),
            [DEFAULT_STYLE_WARNING, LINKS_WARNING, MISSING_WARNING],
        ),
        (citation_archive(style="https://example.test/remote.csl"), None),
        (
            citation_archive(
                style=selector, bibliography_selector="../references.json"
            ),
            None,
        ),
    ):
        _, location = submit_conversion(
            owner, None, "both", source, filename="citations.zip"
        )
        terminal = wait_for_job(owner, location)
        if expected_warnings is None:
            if (
                terminal.get("state") != "failed"
                or terminal.get("error_code") != "validation"
            ):
                raise WorkflowFailure("unsafe citation input was not rejected")
            continue
        if (
            terminal.get("state") != "succeeded"
            or terminal.get("warnings") != expected_warnings
        ):
            raise WorkflowFailure("citation conversion or missing-key warning failed")
        result = owner.request("GET", f"{location}/result")
        expect(result, 200, "download citation documents")
        with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
            assert_citations_docx(archive.read("document.docx"))
            assert_citations_pdf(archive.read("document.pdf"))


def exercise_html_odt_outputs(
    owner: ServiceClient, intruder: ServiceClient, template: dict[str, Any]
) -> None:
    """Deliver inert HTML and ODT, deny other owners, and cancel ODT export."""

    package = html_source_package(REPOSITORY_ROOT)
    for output, source, filename in (
        ("html", package, "readme.zip"),
        ("odt", (REPOSITORY_ROOT / DOCUMENT_STRUCTURE).read_bytes(), "report.md"),
    ):
        _job, location = submit_conversion(
            owner,
            template,
            output,
            source,
            filename=filename,
            document_options=(("toc", "true"), ("toc_depth", "2")),
        )
        job = wait_for_job(owner, location)
        if job.get("state") != "succeeded":
            raise WorkflowFailure(
                f"{output} conversion: did not succeed ({job.get('error_code')})"
            )
        warnings = {warning.split()[0] for warning in job.get("warnings", [])}
        if output == "html" and "[template_not_applied]" not in warnings:
            raise WorkflowFailure("HTML conversion: template warning missing")
        result = owner.request("GET", f"{location}/result")
        expect(result, 200, f"download {output}")
        stem = filename.rsplit(".", 1)[0]
        if (
            result.headers.get("content-type") != "application/octet-stream"
            or result.headers.get("x-content-type-options") != "nosniff"
            or result.headers.get("content-disposition")
            != f'attachment; filename="{stem}.{output}"'
        ):
            raise WorkflowFailure(f"download {output}: inert download contract")
        if output == "html":
            inventory = assert_self_contained_html(result.body)
            if not inventory.image_sources:
                raise WorkflowFailure("HTML conversion: package images missing")
        else:
            parts = odt_parts(result.body)
            if not odt_table_of_contents_entries(parts):
                raise WorkflowFailure("ODT conversion: table of contents is empty")
        manifest_result = owner.request("GET", f"{location}/result/manifest")
        expect(manifest_result, 200, f"download {output} manifest")
        manifest = decode_object(manifest_result, f"{output} manifest")
        if (
            manifest.get("schema_version") != 3
            or manifest.get("output_format") != output
            or manifest.get(f"output_{output}_sha256")
            != hashlib.sha256(result.body).hexdigest()
            or manifest.get("document_options") != job.get("document_options")
        ):
            raise WorkflowFailure(f"download {output}: manifest invariants mismatch")
        assert_denied(intruder, f"{location}/result", f"cross-owner {output} result")
    _submitted, location = submit_conversion(
        owner, template, "odt", long_mermaid_source()
    )
    running = wait_for_running_job(owner, location)
    expect(owner.request("DELETE", location, mutate=True), 200, "cancel ODT")
    require_cancelled_terminal(wait_for_job(owner, location), running)
    expect(owner.request("GET", f"{location}/result"), 409, "cancelled ODT result")


def exercise_html_policy(client: ServiceClient, template: dict[str, Any]) -> None:
    plain = (
        b'# README\n\n<p align="center">Welcome</p>\n\n/opt/stacks/<stack>/settings.'
    )
    package = html_source_package(REPOSITORY_ROOT)
    for output, reference, source, filename in (
        ("docx", template, plain, "readme.md"),
        ("both", template, package, "readme.zip"),
        ("pptx", None, package, "readme.zip"),
    ):
        _, location = submit_conversion(
            client, reference, output, source, filename=filename
        )
        job = wait_for_job(client, location)
        warnings = job.get("warnings", [])
        if job.get("state") != "succeeded" or not {
            "html_unwrapped",
            "html_literal",
        } <= {warning.split()[0] for warning in warnings}:
            raise WorkflowFailure(
                f"HTML policy: {output} conversion or warnings missing"
            )
        result = client.request("GET", f"{location}/result")
        expect(result, 200, f"download HTML policy {output}")
        if output == "both":
            with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
                assert_html_docx(archive.read("document.docx"))
                assert_html_pdf(archive.read("document.pdf"))
        elif output == "pptx":
            assert_html_pptx(result.body)
        else:
            validate_docx(result.body, "standalone HTML policy")
    exercise_quoted_html_and_math(client, template)
    exercise_unfinished_html_and_projected_math(client, template)
    exercise_html_block_boundaries(client, template)
    for markdown, strict in (
        (plain, True),
        (b"<script>sample</script>", False),
        (b'> <img src="figure.png"\n> onerror="sample">', False),
        (b"<b title=x\xc2\xa0onclick=sample>t</b>", False),
        (b"> Quote `\n<sample onclick=sample>\nend`", False),
    ):
        _, location = submit_conversion(
            client, template, "docx", markdown, strict=strict
        )
        job = wait_for_job(client, location)
        if job.get("state") != "failed" or job.get("error_code") != "validation":
            raise WorkflowFailure("HTML policy: expected validation failure")
        expect(
            client.request("GET", f"{location}/result"),
            409,
            "HTML policy result denial",
        )


QUOTED_HTML_AND_MATH = (
    b"> Compare $a<c+ <!-- note -->onx$ and $$a<<!-- note -->b $$.\n"
    b'> Read <a href="https://example.com/quoted"\n'
    b'> title="Quoted guide">the quoted guide</a>.\n'
)


def exercise_quoted_html_and_math(
    client: ServiceClient, template: dict[str, Any]
) -> None:
    """Convert T176 math comparisons and a tag continued on a quote line."""
    _, location = submit_conversion(
        client, template, "docx", QUOTED_HTML_AND_MATH, strict=True
    )
    job = wait_for_job(client, location)
    if job.get("state") != "succeeded" or job.get("warnings"):
        raise WorkflowFailure("HTML policy: quoted HTML and math conversion failed")
    result = client.request("GET", f"{location}/result")
    expect(result, 200, "download quoted HTML and math")
    validate_docx(result.body, "quoted HTML and math")
    with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
        document = archive.read("word/document.xml")
        relationships = archive.read("word/_rels/document.xml.rels")
    if (
        document.count(b"<m:oMath>") != 2
        or b"&amp;lt;" in document
        or b"<w:hyperlink" not in document
        or b"https://example.com/quoted" not in relationships
        or b"title=" in document
    ):
        raise WorkflowFailure("HTML policy: quoted HTML or math rendered incorrectly")


UNFINISHED_HTML_AND_PROJECTED_MATH = (
    b"> Compare $$a<b-\n> <!-- note -->\n> c$$ and $$a<<!-- note -->b- d$$\n"
    b"> after the equations.\n\n"
    b"An unfinished <b onclick=sample tag stays text.\n"
    b'Read <a href="https://example.com/no-break" title=Read\xc2\xa0only>the guide</a>.\n'
    b"\n\xc2\xa0\nA <i>slanted</i> heading\n===\n"
)


def exercise_unfinished_html_and_projected_math(
    client: ServiceClient, template: dict[str, Any]
) -> None:
    """Convert the T205 cases that the sanitizer used to reject or over-escape."""
    _, location = submit_conversion(
        client, template, "docx", UNFINISHED_HTML_AND_PROJECTED_MATH
    )
    job = wait_for_job(client, location)
    warnings = job.get("warnings", [])
    if job.get("state") != "succeeded" or [
        warning.split()[0] for warning in warnings
    ] != ["html_literal"]:
        raise WorkflowFailure("HTML policy: unfinished HTML conversion failed")
    result = client.request("GET", f"{location}/result")
    expect(result, 200, "download unfinished HTML and projected math")
    validate_docx(result.body, "unfinished HTML and projected math")
    with zipfile.ZipFile(io.BytesIO(result.body)) as archive:
        document = archive.read("word/document.xml")
        relationships = archive.read("word/_rels/document.xml.rels")
    if (
        document.count(b"<m:oMath>") != 2
        or b"&amp;lt;" in document
        or b"&lt;b onclick=sample tag stays text." not in document
        or b"<w:hyperlink" not in document
        or b"https://example.com/no-break" not in relationships
        or b"title=" in document
        or b"&lt;i&gt;" in document
        or _ITALIC_SLANTED_RUN.search(document) is None
    ):
        raise WorkflowFailure(
            "HTML policy: unfinished HTML or projected math rendered incorrectly"
        )


# The translated <i> must reach Word as an italic run, not as escaped tag text.
_ITALIC_SLANTED_RUN = re.compile(
    rb"<w:r>(?:(?!</w:r>).)*?<w:i ?/>(?:(?!</w:r>).)*?slanted", re.DOTALL
)


def exercise_html_block_boundaries(
    client: ServiceClient, template: dict[str, Any]
) -> None:
    source = "\n\n".join(case.source().rstrip() for case in BOUNDARY_CASES)
    _, location = submit_conversion(client, template, "docx", source.encode())
    job = wait_for_job(client, location)
    if job.get("state") != "succeeded" or not {"html_unwrapped", "html_literal"} <= {
        warning.split()[0] for warning in job.get("warnings", [])
    }:
        raise WorkflowFailure(
            "HTML policy: block boundary conversion or warnings missing"
        )
    result = client.request("GET", f"{location}/result")
    expect(result, 200, "download HTML block boundaries")
    assert_boundary_docx(result.body, BOUNDARY_CASES)


def validate_docx(content: bytes, operation: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            required = {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
            if not required <= set(archive.namelist()):
                raise WorkflowFailure(f"{operation}: required OpenXML parts missing")
    except zipfile.BadZipFile as error:
        raise WorkflowFailure(f"{operation}: invalid OpenXML archive") from error


def assert_denied(client: ServiceClient, path: str, operation: str) -> None:
    result = client.request("GET", path)
    expect(result, 404, operation)


def scrape_metrics(url: str, *, role: str, forbidden: tuple[str, ...]) -> str:
    path = "" if urlsplit(url).path.rstrip("/").endswith("/metrics") else "/metrics"
    result = ServiceClient(url).request("GET", path)
    expect(result, 200, f"scrape {role} metrics")
    try:
        rendered = result.body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise WorkflowFailure(f"scrape {role} metrics: invalid text") from error
    names = {line.split("{", 1)[0].split(" ", 1)[0] for line in rendered.splitlines()}
    if not names >= REQUIRED_METRICS:
        raise WorkflowFailure(f"scrape {role} metrics: required gauges missing")
    if any(value and value in rendered for value in forbidden):
        raise WorkflowFailure(f"scrape {role} metrics: identifier/content leak")
    if role == "api" and "md_converter_http_requests_total" not in names:
        raise WorkflowFailure("scrape api metrics: HTTP metrics missing")
    if role == "worker" and "md_converter_http_requests_total" in names:
        raise WorkflowFailure("scrape worker metrics: API-only metrics leaked")
    return rendered


def state_payload(  # noqa: PLR0913 - explicit durable checkpoint schema
    *,
    profile: str,
    owner: str,
    location: str,
    output: str,
    job: dict[str, Any],
    template: dict[str, Any],
    result_sha256: str,
) -> dict[str, str]:
    """Return the complete, content-free restart checkpoint schema."""

    return {
        "schema": "t21-service-checkpoint-v1",
        "profile": profile,
        "owner": owner,
        "location": location,
        "output": output,
        "job_id": required_string(job, "id", "checkpoint"),
        "correlation_id": required_string(job, "correlation_id", "checkpoint"),
        "template_id": required_string(template, "id", "checkpoint"),
        "template_version_id": required_string(
            template, "current_version_id", "checkpoint"
        ),
        "result_sha256": result_sha256,
    }


def write_state(path: Path, state: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def validate_policy_state(state: dict[str, str]) -> None:
    """Validate the additional evidence emitted by the source-built image."""
    try:
        uuid.UUID(state["policy_audit_id"])
        uuid.UUID(state["policy_audit_actor_id"])
    except ValueError as error:
        raise WorkflowFailure("checkpoint: invalid identifier") from error
    numeric_fields = (
        "policy_user_idle_minutes",
        "policy_admin_idle_minutes",
        "policy_revision",
        "policy_audit_old_user_idle_minutes",
        "policy_audit_old_admin_idle_minutes",
        "policy_audit_new_user_idle_minutes",
        "policy_audit_new_admin_idle_minutes",
        "policy_audit_revision",
    )
    if any(
        not state[key].isascii() or not state[key].isdecimal() for key in numeric_fields
    ):
        raise WorkflowFailure("checkpoint: invalid policy evidence")
    if state["policy_audit_operation"] != "idle_session_policy_update":
        raise WorkflowFailure("checkpoint: invalid policy operation")


def read_state(path: Path, *, expected_profile: str) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise WorkflowFailure("checkpoint: unreadable state") from error
    base_keys = {
        "schema",
        "profile",
        "owner",
        "location",
        "output",
        "job_id",
        "correlation_id",
        "template_id",
        "template_version_id",
        "result_sha256",
    }
    policy_keys = {
        "policy_user_idle_minutes",
        "policy_admin_idle_minutes",
        "policy_revision",
        "policy_audit_id",
        "policy_audit_actor_id",
        "policy_audit_operation",
        "policy_audit_created_at",
        "policy_audit_old_user_idle_minutes",
        "policy_audit_old_admin_idle_minutes",
        "policy_audit_new_user_idle_minutes",
        "policy_audit_new_admin_idle_minutes",
        "policy_audit_revision",
    }
    if not isinstance(raw, dict):
        raise WorkflowFailure("checkpoint: invalid schema")
    schema = raw.get("schema")
    keys = (
        base_keys | policy_keys if schema == "t59-service-checkpoint-v2" else base_keys
    )
    if set(raw) != keys:
        raise WorkflowFailure("checkpoint: invalid schema")
    if not all(isinstance(raw[key], str) and raw[key] for key in keys):
        raise WorkflowFailure("checkpoint: invalid values")
    if (
        schema not in {"t21-service-checkpoint-v1", "t59-service-checkpoint-v2"}
        or raw["profile"] != expected_profile
    ):
        raise WorkflowFailure("checkpoint: profile or version mismatch")
    if raw["output"] not in {"docx", "pdf", "both"}:
        raise WorkflowFailure("checkpoint: invalid output")
    if raw["location"] != f"/api/v1/conversions/{raw['job_id']}":
        raise WorkflowFailure("checkpoint: job location mismatch")
    try:
        uuid.UUID(raw["job_id"])
        uuid.UUID(raw["correlation_id"])
        uuid.UUID(raw["template_id"])
        uuid.UUID(raw["template_version_id"])
    except ValueError as error:
        raise WorkflowFailure("checkpoint: invalid identifier") from error
    if len(raw["result_sha256"]) != 64:
        raise WorkflowFailure("checkpoint: invalid result digest")
    if schema == "t59-service-checkpoint-v2":
        validate_policy_state(raw)
    return {key: raw[key] for key in keys}


def exercise_cancellation(
    client: ServiceClient, template: dict[str, Any]
) -> dict[str, Any]:
    """Cancel active real engine work and prove that nothing was published."""

    _submitted, location = submit_conversion(
        client, template, "both", long_mermaid_source()
    )
    running = wait_for_running_job(client, location)
    cancellation = client.request("DELETE", location, mutate=True)
    expect(cancellation, 200, "cancel running conversion")
    terminal = wait_for_job(client, location)
    require_cancelled_terminal(terminal, running)
    result_path = f"{location}/result"
    expect(client.request("GET", result_path), 409, "cancelled result denial")
    expect(
        client.request("GET", f"{result_path}/manifest"),
        409,
        "cancelled manifest denial",
    )
    return terminal


def require_cancelled_terminal(
    terminal: dict[str, Any], running: dict[str, Any]
) -> None:
    """Require durable cancellation without relying on transient request flags."""

    if terminal.get("state") != "cancelled":
        raise WorkflowFailure("cancel running conversion: cancelled state missing")
    if terminal.get("id") != running.get("id"):
        raise WorkflowFailure("cancel running conversion: durable identity changed")


def exercise_pdf_limit_failure(
    client: ServiceClient, template: dict[str, Any]
) -> dict[str, Any]:
    """Run LibreOffice and require the configured output-page validation failure."""

    _submitted, location = submit_conversion(
        client, template, "pdf", multipage_markdown()
    )
    terminal = wait_for_job(client, location)
    if (
        terminal.get("state") != "failed"
        or terminal.get("error_code") != "pdf_limit_exceeded"
    ):
        raise WorkflowFailure("PDF output limit: deterministic failure missing")
    result_path = f"{location}/result"
    expect(client.request("GET", result_path), 409, "failed PDF result denial")
    expect(
        client.request("GET", f"{result_path}/manifest"),
        409,
        "failed PDF manifest denial",
    )
    return terminal


def _encrypted_archive(content: bytes) -> bytes:
    """Set the real ZIP encryption flag in local and central member headers."""

    archive = bytearray(content)
    local = archive.find(b"PK\x03\x04")
    central = archive.find(b"PK\x01\x02")
    if local < 0 or central < 0:
        raise ValueError("ZIP fixture is missing required member headers")
    local_flags = struct.unpack_from("<H", archive, local + 6)[0]
    central_flags = struct.unpack_from("<H", archive, central + 8)[0]
    struct.pack_into("<H", archive, local + 6, local_flags | 1)
    struct.pack_into("<H", archive, central + 8, central_flags | 1)
    return bytes(archive)


def _corrupt_archive(content: bytes, marker: bytes) -> bytes:
    """Corrupt one stored member payload without changing its ZIP metadata."""

    archive = bytearray(content)
    offset = archive.find(marker)
    if offset < 0:
        raise ValueError("ZIP fixture marker is missing")
    archive[offset] ^= 0x01
    return bytes(archive)


def require_failed_conversion(
    client: ServiceClient,
    template: dict[str, Any],
    source: bytes,
    *,
    label: str,
    filename: str | None = None,
) -> None:
    """Require an invalid archive/image upload to fail without publishing a result."""

    _job, location = submit_conversion(
        client, template, "docx", source, filename=filename or f"{label}.zip"
    )
    terminal = wait_for_job(client, location)
    if terminal.get("state") != "failed" or terminal.get("error_code") != "validation":
        raise WorkflowFailure(f"{label}: deterministic validation failure missing")
    expect(client.request("GET", f"{location}/result"), 409, f"{label} result denial")


def validate_external_hyperlinks(content: bytes) -> None:
    """Require the anonymized fixture's external links in generated OpenXML."""

    relationship_namespace = (
        "http://schemas.openxmlformats.org/package/2006/relationships"
    )
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as document:
            relationships = ElementTree.fromstring(  # noqa: S314 - generated OpenXML
                document.read("word/_rels/document.xml.rels")
            )
    except (KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        raise WorkflowFailure(
            "external hyperlinks: invalid OpenXML relationships"
        ) from error
    targets = {
        relationship.attrib.get("Target")
        for relationship in relationships.iter(
            f"{{{relationship_namespace}}}Relationship"
        )
        if relationship.attrib.get("Type", "").endswith("/hyperlink")
        and relationship.attrib.get("TargetMode") == "External"
    }
    expected = {
        "http://packages.example.invalid/document-tool",
        "https://documentation.example.invalid/document-tool",
    }
    if targets != expected:
        raise WorkflowFailure("external hyperlinks: relationship targets differ")


def exercise_remote_image_policy(
    client: ServiceClient, template: dict[str, Any]
) -> None:
    image_url = "https://images.example.invalid/pixel.png"
    _job, location = submit_conversion(
        client,
        template,
        "docx",
        f"# Remote image\n\n![Image description]({image_url})\n".encode(),
        filename="remote-image.md",
    )
    terminal = wait_for_job(client, location)
    if terminal.get("state") != "succeeded" or not any(
        warning.startswith("remote_image_omitted")
        for warning in terminal.get("warnings", ())
    ):
        raise WorkflowFailure("remote image: conversion or omission warning missing")
    result = client.request("GET", f"{location}/result")
    expect(result, 200, "remote image result")
    validate_docx(result.body, "remote image DOCX result")
    with zipfile.ZipFile(io.BytesIO(result.body)) as document:
        if (
            b"Image description" not in document.read("word/document.xml")
            or image_url.encode() not in document.read("word/_rels/document.xml.rels")
            or any(name.startswith("word/media/") for name in document.namelist())
        ):
            raise WorkflowFailure("remote image: description or HTTPS link missing")


def exercise_security_boundaries(arguments: argparse.Namespace) -> None:
    """Exercise archive/image and template rejection paths through the final image."""

    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    template_content = arguments.template.read_bytes()

    before = decode_object(
        client.request("GET", "/api/v1/templates"), "template rejection baseline"
    ).get("total")
    if not isinstance(before, int):
        raise WorkflowFailure("template rejection baseline: total is missing")
    for category, (candidate, fonts) in template_rejection_fixtures(
        template_content
    ).items():
        reject_template_candidate(
            client,
            candidate,
            fonts,
            expected_code=f"TEMPLATE_{category.upper()}",
        )
    after = decode_object(
        client.request("GET", "/api/v1/templates"), "template rejection result"
    ).get("total")
    if after != before:
        raise WorkflowFailure("rejected templates were published")

    template = create_template(client, arguments.template, run_id="security-boundaries")
    svg = (
        REPOSITORY_ROOT / "tests/corpus/local-images/assets/safe-local.svg"
    ).read_bytes()
    valid_archive = _zip_fixture(
        [
            ("document.md", b"# Final-image archive\n\n![safe](assets/safe.svg)\n"),
            ("assets/safe.svg", svg),
        ]
    )
    _job, location = submit_conversion(
        client, template, "docx", valid_archive, filename="source.zip"
    )
    terminal = wait_for_job(client, location)
    if terminal.get("state") != "succeeded":
        raise WorkflowFailure("archive/image primary path did not succeed")
    result = client.request("GET", f"{location}/result")
    expect(result, 200, "archive/image result")
    validate_docx(result.body, "archive/image DOCX result")
    with zipfile.ZipFile(io.BytesIO(result.body)) as document:
        media = [
            document.read(name)
            for name in document.namelist()
            if name.startswith("word/media/")
        ]
    if len(media) != 1 or not media[0].startswith(b"\x89PNG\r\n\x1a\n"):
        raise WorkflowFailure("archive/image result: normalized PNG evidence missing")

    hyperlink_source = (
        REPOSITORY_ROOT / "tests/e2e/fixtures/external-hyperlinks.md"
    ).read_bytes()
    _job, location = submit_conversion(
        client,
        template,
        "docx",
        hyperlink_source,
        filename="external-hyperlinks.md",
    )
    terminal = wait_for_job(client, location)
    if terminal.get("state") != "succeeded":
        raise WorkflowFailure("external hyperlinks: conversion did not succeed")
    result = client.request("GET", f"{location}/result")
    expect(result, 200, "external hyperlinks result")
    validate_external_hyperlinks(result.body)

    exercise_remote_image_policy(client, template)
    require_failed_conversion(
        client,
        template,
        b"# Local file URI\n\n![blocked](file:///image.png)\n",
        label="file-uri-image",
        filename="file-uri-image.md",
    )

    stored = _zip_fixture(
        [("document.md", b"sensitive archive marker")],
        compression=zipfile.ZIP_STORED,
    )
    require_failed_conversion(
        client,
        template,
        _corrupt_archive(stored, b"sensitive archive marker"),
        label="corrupt-archive",
    )
    require_failed_conversion(
        client,
        template,
        _encrypted_archive(_zip_fixture([("document.md", b"safe")])),
        label="encrypted-archive",
    )
    require_failed_conversion(
        client,
        template,
        _zip_fixture(
            [
                ("document.md", b"# Invalid image\n\n![bad](bad.png)\n"),
                ("bad.png", b"not an image"),
            ]
        ),
        label="invalid-image",
    )


def exercise(arguments: argparse.Namespace) -> None:  # noqa: PLR0912, PLR0915
    run_id = uuid.uuid4().hex[:10]
    alice_password = secrets.token_urlsafe(24)
    alice_reset_password = secrets.token_urlsafe(24)
    bob_password = secrets.token_urlsafe(24)
    source_marker = f"t21-{run_id}-content-marker"
    source = f"# Final image service E2E\n\n{source_marker}\n".encode()
    admin = ServiceClient(arguments.base_url)
    hostile = ServiceClient(arguments.base_url)
    hostile_error = hostile.login(
        arguments.admin_username,
        arguments.admin_password,
        origin="https://attacker.invalid",
        expected=403,
    )
    if hostile_error.get("code") != "LOGIN_ORIGIN_INVALID":
        raise WorkflowFailure("hostile login: stable origin error missing")
    admin_login = admin.login(arguments.admin_username, arguments.admin_password)
    admin_id = required_string(admin_login["user"], "id", "admin login")
    session = admin.request("GET", "/api/v1/session")
    expect(session, 200, "admin session")

    alice_name = f"e2e-alice-{run_id}"
    bob_name = f"e2e-bob-{run_id}"
    alice_user = create_user(admin, alice_name, alice_password)
    bob_user = create_user(admin, bob_name, bob_password)
    alice = ServiceClient(arguments.base_url)
    bob = ServiceClient(arguments.base_url)
    alice.login(alice_name, alice_password)
    bob.login(bob_name, bob_password)
    require_runtime_metadata(alice, source="pandoc_default")
    exercise_idle_session_policy(admin, alice)

    json_request(
        admin,
        "POST",
        f"/api/v1/admin/users/{alice_user['id']}/password",
        {"password": alice_reset_password},
        expected=204,
        operation="reset Alice password",
    )
    expect(alice.request("GET", "/api/v1/session"), 401, "revoke Alice session")
    ServiceClient(arguments.base_url).login(alice_name, alice_password, expected=401)
    alice = ServiceClient(arguments.base_url)
    alice.login(alice_name, alice_reset_password)

    json_request(
        admin,
        "PATCH",
        f"/api/v1/admin/users/{bob_user['id']}/active",
        {"active": False},
        expected=200,
        operation="deactivate Bob",
    )
    expect(bob.request("GET", "/api/v1/session"), 401, "revoke Bob session")
    ServiceClient(arguments.base_url).login(bob_name, bob_password, expected=401)
    json_request(
        admin,
        "PATCH",
        f"/api/v1/admin/users/{bob_user['id']}/active",
        {"active": True},
        expected=200,
        operation="reactivate Bob",
    )
    bob = ServiceClient(arguments.base_url)
    bob.login(bob_name, bob_password)

    template = create_template(alice, arguments.template, run_id=run_id)
    template_id = required_string(template, "id", "template")
    version_id = required_string(template, "current_version_id", "template")
    fallback = admin.request(
        "PUT", f"/api/v1/templates/{template_id}/system-fallback", mutate=True
    )
    expect(fallback, 204, "set system fallback for runtime metadata")
    require_runtime_metadata(
        bob,
        source="system_fallback",
        template_id=template_id,
        version_id=version_id,
        fallback_id=template_id,
    )
    preferred = alice.request(
        "PUT", f"/api/v1/templates/{template_id}/preferred", mutate=True
    )
    expect(preferred, 204, "set preferred template for runtime metadata")
    require_runtime_metadata(
        alice,
        source="preferred",
        template_id=template_id,
        version_id=version_id,
        preferred_id=template_id,
        fallback_id=template_id,
    )
    context = decode_object(
        alice.request("GET", "/api/v1/template-context"), "selected template context"
    )
    if (
        context.get("preferred_template_id") != template_id
        or context.get("system_fallback_template_id") != template_id
    ):
        raise WorkflowFailure("template context: selection identifiers mismatch")
    visible = bob.request("GET", f"/api/v1/templates/{template_id}")
    expect(visible, 200, "Bob template visibility")
    visible_etag = visible.headers.get("etag", "")
    if not visible_etag:
        raise WorkflowFailure("Bob template visibility: ETag missing")
    downloaded = bob.request("GET", f"/api/v1/templates/{template_id}/content")
    expect(downloaded, 200, "Bob template download")
    validate_docx(downloaded.body, "visible template")
    forbidden_update = json_request(
        bob,
        "PATCH",
        f"/api/v1/templates/{template_id}",
        {"name": "Forbidden", "description": "Forbidden"},
        expected=403,
        operation="Bob template mutation denial",
        headers={"If-Match": visible_etag},
    )
    if error_payload(forbidden_update).get("code") != "FORBIDDEN":
        raise WorkflowFailure("Bob template mutation denial: stable error missing")
    template_snapshot = alice.request("GET", f"/api/v1/templates/{template_id}")
    expect(template_snapshot, 200, "template revision")
    etag = template_snapshot.headers.get("etag", "")
    admin_update = admin.request(
        "PATCH",
        f"/api/v1/templates/{template_id}",
        body=json.dumps(
            {"name": f"T21 E2E {run_id}", "description": "Admin-reviewed E2E template"}
        ).encode(),
        content_type="application/json",
        mutate=True,
        headers={"If-Match": etag},
    )
    expect(admin_update, 200, "administrator template intervention")

    exercise_pdf_profiles(
        alice, arguments.template, run_id=run_id, artifact_dir=arguments.artifact_dir
    )
    completed: dict[str, dict[str, Any]] = {}
    locations: dict[str, str] = {}
    for output in ("docx", "pdf", "both"):
        _job, location = submit_conversion(alice, template, output, source)
        terminal = wait_for_job(alice, location)
        if terminal.get("state") != "succeeded":
            raise WorkflowFailure(f"{output} conversion: did not succeed")
        validate_result(alice, terminal, output, arguments.artifact_dir)
        completed[output], locations[output] = terminal, location

    # Later service scenarios may outlive the initial result's retention window.
    checkpoint_digest = (
        result_digest(alice, completed["both"]) if arguments.state_file else None
    )

    exercise_cancellation(alice, template)
    exercise_pdf_limit_failure(alice, template)
    exercise_document_structure(alice, arguments.template, run_id=run_id)
    exercise_cross_references(alice)
    exercise_citations(admin, alice, bob, run_id)
    exercise_html_policy(alice, template)
    exercise_html_odt_outputs(alice, bob, template)

    replay_key = f"t21-{run_id}-replay"
    replay_first, replay_location = submit_conversion(
        alice, template, "docx", source, idempotency_key=replay_key
    )
    replay_second, replay_second_location = submit_conversion(
        alice,
        template,
        "docx",
        source,
        idempotency_key=replay_key,
        filename="replayed-name.md",
    )
    if (
        replay_first["id"] != replay_second["id"]
        or replay_location != replay_second_location
    ):
        raise WorkflowFailure("idempotency replay: job identity changed")
    conflict_body, conflict_type = multipart(
        [
            ("template_id", template_id),
            ("template_version_id", str(template["current_version_id"])),
            ("output", "docx"),
        ],
        [("source", "source.md", b"# Different idempotency payload")],
    )
    conflict = alice.request(
        "POST",
        "/api/v1/conversions",
        body=conflict_body,
        content_type=conflict_type,
        mutate=True,
        headers={"Idempotency-Key": replay_key},
    )
    expect(conflict, 409, "idempotency conflict")
    if error_payload(conflict).get("code") != "CONVERSION_CONFLICT":
        raise WorkflowFailure("idempotency conflict: stable error missing")

    alice_job_id = required_string(completed["docx"], "id", "Alice job")
    assert_denied(bob, locations["docx"], "cross-owner job denial")
    assert_denied(
        bob,
        f"/api/v1/conversions/{alice_job_id}/result",
        "cross-owner result denial",
    )
    assert_denied(
        bob,
        f"/api/v1/conversions/{alice_job_id}/result/manifest",
        "cross-owner manifest denial",
    )
    expect(bob.request("GET", "/api/v1/audit"), 403, "non-admin audit denial")

    with ThreadPoolExecutor(max_workers=2) as pool:
        alice_future = pool.submit(
            submit_conversion, alice, template, "docx", b"# Concurrent Alice"
        )
        bob_future = pool.submit(
            submit_conversion, bob, template, "pdf", b"# Concurrent Bob"
        )
        alice_concurrent, alice_location = alice_future.result()
        bob_concurrent, bob_location = bob_future.result()
    alice_terminal = wait_for_job(alice, alice_location)
    bob_terminal = wait_for_job(bob, bob_location)
    if (
        alice_terminal.get("state") != "succeeded"
        or bob_terminal.get("state") != "succeeded"
    ):
        raise WorkflowFailure("concurrent conversions: terminal success missing")
    validate_result(alice, alice_terminal, "docx", arguments.artifact_dir)
    validate_result(bob, bob_terminal, "pdf", arguments.artifact_dir)
    assert_denied(alice, bob_location, "Alice-to-Bob job isolation")
    assert_denied(bob, alice_location, "Bob-to-Alice job isolation")
    if alice_concurrent["owner_id"] == bob_concurrent["owner_id"]:
        raise WorkflowFailure("concurrent conversions: owners were not isolated")

    audit_result = admin.request("GET", "/api/v1/audit?limit=100")
    expect(audit_result, 200, "administrator audit read")
    audits = json.loads(audit_result.body)
    if not isinstance(audits, list):
        raise WorkflowFailure("administrator audit read: list required")
    timestamps = [str(record.get("created_at", "")) for record in audits]
    if timestamps != sorted(timestamps, reverse=True):
        raise WorkflowFailure("administrator audit read: ordering is not deterministic")
    account_operations = {
        record.get("operation")
        for record in audits
        if record.get("target_type") == "user"
    }
    if (
        not {
            "user_create",
            "user_password_reset",
            "user_deactivate",
            "user_reactivate",
        }
        <= account_operations
    ):
        raise WorkflowFailure("administrator audit read: account operations missing")
    template_records = [
        record
        for record in audits
        if record.get("target_type") == "template"
        and record.get("target_id") == template_id
    ]
    if not any(record.get("administrator_intervention") for record in template_records):
        raise WorkflowFailure("administrator audit read: template intervention missing")
    serialized_audits = json.dumps(audits, sort_keys=True)
    forbidden_values = (
        source_marker,
        alice_password,
        alice_reset_password,
        bob_password,
        arguments.admin_password,
    )
    if any(value in serialized_audits for value in forbidden_values):
        raise WorkflowFailure("administrator audit read: content or credential leak")

    api_metrics_url = arguments.api_metrics_url or arguments.base_url
    scrape_metrics(
        api_metrics_url,
        role="api",
        forbidden=(source_marker, alice_name, bob_name, alice_job_id, admin_id),
    )
    for worker_metrics_url in arguments.worker_metrics_url or ():
        for _ in range(2):
            scrape_metrics(
                worker_metrics_url,
                role="worker",
                forbidden=(source_marker, alice_name, bob_name, alice_job_id, admin_id),
            )
    if arguments.state_file and checkpoint_digest is not None:
        write_state(
            arguments.state_file,
            state_payload(
                profile=arguments.profile,
                owner=alice_name,
                location=locations["both"],
                output="both",
                job=completed["both"],
                template=template,
                result_sha256=checkpoint_digest,
            ),
        )

    logout = alice.request("POST", "/api/v1/logout", mutate=True)
    expect(logout, 204, "Alice logout")
    expect(alice.request("GET", "/api/v1/session"), 401, "Alice logout revocation")

    expiring = ServiceClient(arguments.base_url)
    expiring.login(alice_name, alice_reset_password)
    expiring_job, expiring_location = submit_conversion(
        expiring, template, "docx", b"# Expiration boundary"
    )
    expiring_completed = wait_for_job(expiring, expiring_location)
    if expiring_completed.get("state") != "succeeded":
        raise WorkflowFailure("expiration: prerequisite conversion did not succeed")
    if expiring_completed.get("id") != expiring_job.get("id") or expiring_completed.get(
        "correlation_id"
    ) != expiring_job.get("correlation_id"):
        raise WorkflowFailure("expiration: durable identity changed")
    # verify-expiration proves the expiry after later journeys have used the
    # retention window, instead of sleeping through it here.
    write_state(
        arguments.expiration_state_file,
        expiration_payload(
            profile=arguments.profile,
            location=expiring_location,
            job=expiring_completed,
        ),
    )


def _aware_timestamp(value: object, operation: str) -> datetime:
    if not isinstance(value, str):
        raise WorkflowFailure(f"{operation}: timestamp missing")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise WorkflowFailure(f"{operation}: invalid timestamp") from error
    if parsed.tzinfo is None:
        raise WorkflowFailure(f"{operation}: timestamp has no time zone")
    return parsed


def expiration_payload(
    *, profile: str, location: str, job: dict[str, Any]
) -> dict[str, str]:
    """Return content-free evidence for a retained result awaiting expiry."""

    expires_at = required_string(job, "expires_at", "expiration")
    _aware_timestamp(expires_at, "expiration")
    return {
        "schema": EXPIRATION_SCHEMA,
        "profile": profile,
        "location": location,
        "job_id": required_string(job, "id", "expiration"),
        "correlation_id": required_string(job, "correlation_id", "expiration"),
        "expires_at": expires_at,
    }


def read_expiration_state(path: Path, *, expected_profile: str) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise WorkflowFailure("expiration: unreadable state") from error
    keys = {"schema", "profile", "location", "job_id", "correlation_id", "expires_at"}
    if not isinstance(raw, dict) or set(raw) != keys:
        raise WorkflowFailure("expiration: invalid schema")
    if not all(isinstance(raw[key], str) and raw[key] for key in keys):
        raise WorkflowFailure("expiration: invalid values")
    if raw["schema"] != EXPIRATION_SCHEMA or raw["profile"] != expected_profile:
        raise WorkflowFailure("expiration: profile or version mismatch")
    if raw["location"] != f"/api/v1/conversions/{raw['job_id']}":
        raise WorkflowFailure("expiration: job location mismatch")
    try:
        uuid.UUID(raw["job_id"])
        uuid.UUID(raw["correlation_id"])
    except ValueError as error:
        raise WorkflowFailure("expiration: invalid durable identity") from error
    _aware_timestamp(raw["expires_at"], "expiration")
    return {key: raw[key] for key in keys}


def verify_expiration(
    arguments: argparse.Namespace,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Require a retained result to expire in place no later than its grace bound."""

    state = read_expiration_state(
        arguments.state_file, expected_profile=arguments.profile
    )
    expires_at = _aware_timestamp(state["expires_at"], "expiration")
    observer = ServiceClient(arguments.base_url)
    observer.login(arguments.admin_username, arguments.admin_password)
    started = now()
    while True:
        response = observer.request("GET", state["location"])
        expect(response, 200, "expired conversion read")
        job = decode_object(response, "expired conversion read")
        if job.get("state") == "expired":
            break
        if job.get("state") != "succeeded":
            raise WorkflowFailure("expiration: retained job left succeeded state")
        if (now() - expires_at).total_seconds() > EXPIRATION_GRACE_SECONDS:
            raise WorkflowFailure("expiration: durable job did not expire in time")
        sleep(0.5)
    if (
        job.get("id") != state["job_id"]
        or job.get("correlation_id") != state["correlation_id"]
    ):
        raise WorkflowFailure("expiration: durable job did not expire in place")
    if _aware_timestamp(job.get("expires_at"), "expiration") != expires_at:
        raise WorkflowFailure("expiration: retention deadline changed")
    # The expiry transition sets updated_at; bound it even when the first read
    # already finds the job expired, so a late verifier still proves timeliness.
    transition = _aware_timestamp(job.get("updated_at"), "expiration")
    if transition < expires_at:
        raise WorkflowFailure("expiration: job expired before its retention deadline")
    if (transition - expires_at).total_seconds() > EXPIRATION_GRACE_SECONDS:
        raise WorkflowFailure("expiration: job expired after its grace bound")
    expect(
        observer.request("GET", f"{state['location']}/result"),
        409,
        "expired result denial",
    )
    waited = (now() - started).total_seconds()
    print(f"expiration verified after waiting {waited:.1f} s", flush=True)


def result_digest(client: ServiceClient, job: dict[str, Any]) -> str:
    job_id = required_string(job, "id", "result digest")
    result = client.request("GET", f"/api/v1/conversions/{job_id}/result")
    expect(result, 200, "result digest")
    return hashlib.sha256(result.body).hexdigest()


def require_template_audit(client: ServiceClient, template_id: str) -> None:
    result = client.request("GET", "/api/v1/audit?limit=100")
    expect(result, 200, "checkpoint audit")
    records = json.loads(result.body)
    if not isinstance(records, list) or not any(
        record.get("target_type") == "template"
        and record.get("target_id") == template_id
        and record.get("operation") == "create"
        for record in records
    ):
        raise WorkflowFailure("checkpoint audit: template creation record missing")


def checkpoint_policy_evidence(client: ServiceClient) -> dict[str, str]:
    """Persist one exact policy revision and return content-free audit evidence."""
    current_result = client.request("GET", "/api/v1/admin/session-policy")
    expect(current_result, 200, "checkpoint policy baseline")
    current = decode_object(current_result, "checkpoint policy baseline")
    etag = current_result.headers.get("etag")
    if etag is None:
        raise WorkflowFailure("checkpoint policy baseline: ETag is missing")
    target = (
        {"user_idle_minutes": 26, "admin_idle_minutes": 11}
        if (current.get("user_idle_minutes"), current.get("admin_idle_minutes"))
        == (25, 10)
        else {"user_idle_minutes": 25, "admin_idle_minutes": 10}
    )
    updated_result = json_request(
        client,
        "PUT",
        "/api/v1/admin/session-policy",
        target,
        expected=200,
        operation="checkpoint policy update",
        headers={"If-Match": etag},
    )
    updated = decode_object(updated_result, "checkpoint policy update")
    audit_result = client.request("GET", "/api/v1/audit?limit=100")
    expect(audit_result, 200, "checkpoint policy audit")
    records = json.loads(audit_result.body)
    matches = (
        [
            record
            for record in records
            if isinstance(record, dict)
            and record.get("operation") == "idle_session_policy_update"
            and record.get("target_version") == str(updated.get("revision"))
            and record.get("old_user_idle_minutes") == current.get("user_idle_minutes")
            and record.get("old_admin_idle_minutes")
            == current.get("admin_idle_minutes")
            and record.get("new_user_idle_minutes") == target["user_idle_minutes"]
            and record.get("new_admin_idle_minutes") == target["admin_idle_minutes"]
        ]
        if isinstance(records, list)
        else []
    )
    if len(matches) != 1:
        raise WorkflowFailure("checkpoint policy audit evidence is not unique")
    audit = matches[0]
    required = ("id", "actor_id", "operation", "created_at")
    if not all(isinstance(audit.get(key), str) and audit[key] for key in required):
        raise WorkflowFailure("checkpoint policy audit evidence is incomplete")
    return {
        "policy_user_idle_minutes": str(target["user_idle_minutes"]),
        "policy_admin_idle_minutes": str(target["admin_idle_minutes"]),
        "policy_revision": str(updated["revision"]),
        "policy_audit_id": audit["id"],
        "policy_audit_actor_id": audit["actor_id"],
        "policy_audit_operation": audit["operation"],
        "policy_audit_created_at": audit["created_at"],
        "policy_audit_old_user_idle_minutes": str(current["user_idle_minutes"]),
        "policy_audit_old_admin_idle_minutes": str(current["admin_idle_minutes"]),
        "policy_audit_new_user_idle_minutes": str(target["user_idle_minutes"]),
        "policy_audit_new_admin_idle_minutes": str(target["admin_idle_minutes"]),
        "policy_audit_revision": str(updated["revision"]),
    }


def checkpoint(arguments: argparse.Namespace) -> None:
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    template = create_template(client, arguments.template, run_id=uuid.uuid4().hex[:10])
    source = b"# Restart recovery checkpoint\n\nDurable final-image job.\n"
    pdf_page_range = None
    if arguments.quickstart_pdf:
        source = multipage_markdown(120)
        pdf_page_range = range(6, 51)
    _job, location = submit_conversion(client, template, arguments.output, source)
    terminal = wait_for_job(client, location)
    if terminal.get("state") != "succeeded":
        raise WorkflowFailure("checkpoint: conversion did not succeed")
    validate_result(
        client,
        terminal,
        arguments.output,
        arguments.artifact_dir,
        pdf_page_range=pdf_page_range,
    )
    require_template_audit(client, str(template["id"]))
    state = state_payload(
        profile=arguments.profile,
        owner=arguments.admin_username,
        location=location,
        output=arguments.output,
        job=terminal,
        template=template,
        result_sha256=result_digest(client, terminal),
    )
    if arguments.policy_evidence:
        state["schema"] = "t59-service-checkpoint-v2"
        state.update(checkpoint_policy_evidence(client))
    write_state(
        arguments.state_file,
        state,
    )


def seed_browser_prerequisites(arguments: argparse.Namespace) -> None:
    """Seed a fresh deployment with the state the browser shard expects.

    The service phase normally leaves a system fallback template and an audited
    idle-session policy at revision 2. A browser shard that starts from a fresh
    deployment re-creates exactly that state instead of sharing it implicitly.
    """
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    template = create_template(
        client, arguments.template, run_id=f"seed-{uuid.uuid4().hex[:10]}"
    )
    template_id = required_string(template, "id", "seed template")
    fallback = client.request(
        "PUT", f"/api/v1/templates/{template_id}/system-fallback", mutate=True
    )
    expect(fallback, 204, "seed system fallback")
    current_result = client.request("GET", "/api/v1/admin/session-policy")
    expect(current_result, 200, "seed policy baseline")
    current = decode_object(current_result, "seed policy baseline")
    if current.get("revision") != 0:
        raise WorkflowFailure("seed policy baseline: deployment is not fresh")
    etag = current_result.headers.get("etag")
    if etag is None:
        raise WorkflowFailure("seed policy baseline: ETag is missing")
    json_request(
        client,
        "PUT",
        "/api/v1/admin/session-policy",
        {"user_idle_minutes": 300, "admin_idle_minutes": 60},
        expected=200,
        operation="seed policy update",
        headers={"If-Match": etag},
    )
    state = {
        "schema": "t135-browser-seed-v1",
        "profile": arguments.profile,
        "template_id": template_id,
        **checkpoint_policy_evidence(client),
    }
    validate_policy_state(state)
    write_state(arguments.state_file, state)


def exercise_mermaid(arguments: argparse.Namespace) -> None:
    """Complete one real Mermaid conversion through the deployed service."""
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    template = create_template(client, arguments.template, run_id="podman-mermaid")
    _submitted, location = submit_conversion(
        client,
        template,
        "both",
        b"# Podman Mermaid\n\n```mermaid\nflowchart LR\nA-->B\n```\n",
    )
    job = wait_for_job(client, location)
    if job.get("state") != "succeeded":
        raise WorkflowFailure("Podman Mermaid conversion did not succeed")
    validate_result(client, job, "both", arguments.artifact_dir)


def verify_checkpoint(arguments: argparse.Namespace) -> None:
    state = read_state(arguments.state_file, expected_profile=arguments.profile)
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    job = wait_for_job(client, state["location"])
    if job.get("state") != "succeeded":
        raise WorkflowFailure("checkpoint recovery: job did not succeed")
    if (
        job.get("id") != state["job_id"]
        or job.get("correlation_id") != state["correlation_id"]
    ):
        raise WorkflowFailure("checkpoint recovery: durable identity changed")
    validate_result(client, job, state["output"], arguments.artifact_dir)
    if result_digest(client, job) != state["result_sha256"]:
        raise WorkflowFailure("checkpoint recovery: result bytes changed")
    require_template_audit(client, state["template_id"])
    if state["schema"] != "t59-service-checkpoint-v2":
        return
    policy_result = client.request("GET", "/api/v1/admin/session-policy")
    expect(policy_result, 200, "checkpoint idle-session policy")
    policy = decode_object(policy_result, "checkpoint idle-session policy")
    expected_policy = {
        "user_idle_minutes": int(state["policy_user_idle_minutes"]),
        "admin_idle_minutes": int(state["policy_admin_idle_minutes"]),
        "revision": int(state["policy_revision"]),
        "absolute_lifetime_seconds": 28_800,
        "user_idle_minutes_bounds": {
            "minimum_minutes": 5,
            "default_minutes": 30,
            "maximum_minutes": 300,
        },
        "admin_idle_minutes_bounds": {
            "minimum_minutes": 5,
            "default_minutes": 15,
            "maximum_minutes": 60,
        },
        "idle_minutes_granularity": 1,
    }
    if policy != expected_policy:
        raise WorkflowFailure("checkpoint idle-session policy was not preserved")
    audit = client.request("GET", "/api/v1/audit?limit=100")
    expect(audit, 200, "checkpoint idle-session policy audit")
    records = json.loads(audit.body)
    expected_audit = {
        "id": state["policy_audit_id"],
        "actor_id": state["policy_audit_actor_id"],
        "operation": state["policy_audit_operation"],
        "created_at": state["policy_audit_created_at"],
        "target_version": state["policy_audit_revision"],
        "old_user_idle_minutes": int(state["policy_audit_old_user_idle_minutes"]),
        "old_admin_idle_minutes": int(state["policy_audit_old_admin_idle_minutes"]),
        "new_user_idle_minutes": int(state["policy_audit_new_user_idle_minutes"]),
        "new_admin_idle_minutes": int(state["policy_audit_new_admin_idle_minutes"]),
    }
    if not isinstance(records, list) or not any(
        isinstance(record, dict)
        and all(record.get(key) == value for key, value in expected_audit.items())
        for record in records
    ):
        raise WorkflowFailure("checkpoint idle-session policy audit was not preserved")


def recovery_payload(
    *, profile: str, location: str, output: str, job: dict[str, Any]
) -> dict[str, str]:
    """Return content-free evidence for a leased job before worker interruption."""

    return {
        "schema": "t21-service-recovery-v1",
        "profile": profile,
        "location": location,
        "output": output,
        "job_id": required_string(job, "id", "recovery"),
        "correlation_id": required_string(job, "correlation_id", "recovery"),
        "attempt": str(job.get("attempt", "")),
    }


def read_recovery_state(path: Path, *, expected_profile: str) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise WorkflowFailure("recovery: unreadable state") from error
    keys = {
        "schema",
        "profile",
        "location",
        "output",
        "job_id",
        "correlation_id",
        "attempt",
    }
    if not isinstance(raw, dict) or set(raw) != keys:
        raise WorkflowFailure("recovery: invalid schema")
    if not all(isinstance(raw[key], str) and raw[key] for key in keys):
        raise WorkflowFailure("recovery: invalid values")
    if raw["schema"] != "t21-service-recovery-v1" or raw["profile"] != expected_profile:
        raise WorkflowFailure("recovery: profile or version mismatch")
    if raw["output"] not in {"docx", "pdf", "both"}:
        raise WorkflowFailure("recovery: invalid output")
    if raw["location"] != f"/api/v1/conversions/{raw['job_id']}":
        raise WorkflowFailure("recovery: job location mismatch")
    try:
        uuid.UUID(raw["job_id"])
        uuid.UUID(raw["correlation_id"])
        int(raw["attempt"])
    except ValueError as error:
        raise WorkflowFailure("recovery: invalid durable identity") from error
    return {key: raw[key] for key in keys}


def submit_recovery(arguments: argparse.Namespace) -> None:
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    template = create_template(client, arguments.template, run_id=uuid.uuid4().hex[:10])
    source = b"# Worker recovery\n\n```mermaid\nflowchart LR\nA-->B\n```\n"
    _job, location = submit_conversion(client, template, arguments.output, source)
    deadline = time.monotonic() + arguments.timeout_seconds
    while time.monotonic() < deadline:
        result = client.request("GET", location)
        expect(result, 200, "recovery poll")
        snapshot = decode_object(result, "recovery poll")
        if snapshot.get("state") == "running":
            write_state(
                arguments.state_file,
                recovery_payload(
                    profile=arguments.profile,
                    location=location,
                    output=arguments.output,
                    job=snapshot,
                ),
            )
            return
        if snapshot.get("state") in TERMINAL_STATES:
            raise WorkflowFailure("recovery: job terminated before worker interruption")
        time.sleep(0.1)
    raise WorkflowFailure("recovery: job was not claimed before timeout")


def verify_recovery(arguments: argparse.Namespace) -> None:
    state = read_recovery_state(
        arguments.state_file, expected_profile=arguments.profile
    )
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    job = wait_for_job(
        client, state["location"], timeout_seconds=arguments.timeout_seconds
    )
    if job.get("state") != "succeeded":
        raise WorkflowFailure("recovery: interrupted job did not succeed")
    if (
        job.get("id") != state["job_id"]
        or job.get("correlation_id") != state["correlation_id"]
    ):
        raise WorkflowFailure("recovery: durable identity changed")
    validate_recovery_attempt(job, previous_attempt=int(state["attempt"]))
    validate_result(client, job, state["output"], arguments.artifact_dir)


def validate_recovery_attempt(job: dict[str, Any], *, previous_attempt: int) -> None:
    """Require one and only one reclaim after the forced worker interruption."""

    if int(job.get("attempt", 0)) != previous_attempt + 1:
        raise WorkflowFailure("recovery: job was not reclaimed exactly once")


_LEASE_CAP_SOURCE = b"# Lease recovery cap fixture"
_LEASE_CAP_PASSWORD = "lease-cap-fixture-password"  # noqa: S105 - synthetic E2E password
_LEASE_CAP_MESSAGE = "Conversion could not resume after repeated interruptions."


def prepare_lease_recovery_cap(arguments: argparse.Namespace) -> None:
    """Reserve a real upload and seed the final abandoned attempt with execution held."""
    if not arguments.application_container:
        raise WorkflowFailure("lease cap: an application container is required")
    admin = ServiceClient(arguments.base_url)
    admin.login(arguments.admin_username, arguments.admin_password)
    owner_name = f"lease-cap-{uuid.uuid4().hex[:12]}"
    create_user(admin, owner_name, _LEASE_CAP_PASSWORD)
    create_user(admin, f"{owner_name}-other", _LEASE_CAP_PASSWORD)
    owner = ServiceClient(arguments.base_url)
    owner.login(owner_name, _LEASE_CAP_PASSWORD)
    job, location = submit_conversion(
        owner, None, "docx", _LEASE_CAP_SOURCE, idempotency_key=owner_name
    )
    seeded = subprocess.run(
        [
            "podman",
            "exec",
            "-i",
            arguments.application_container,
            "python",
            "-",
            job["id"],
        ],
        input="""\
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import update

from markweave.config import Settings, StorageProfile
from markweave.persistence.schema import ConversionJobRow
from markweave.persistence.sql import managed_database_engine, standalone_database_url

settings = Settings.load()
if settings.storage_profile is StorageProfile.STANDALONE:
    url = standalone_database_url(settings.standalone_data_directory)
else:
    url = settings.distributed_database_url.get_secret_value()
now = datetime.now(UTC)
with managed_database_engine(url) as engine, engine.begin() as connection:
    changed = connection.execute(
        update(ConversionJobRow)
        .where(
            ConversionJobRow.id == sys.argv[1],
            ConversionJobRow.state == "queued",
            ConversionJobRow.source_ready.is_(True),
            ConversionJobRow.attempt == 0,
        )
        .values(
            state="running",
            step="publishing",
            attempt=settings.worker_max_lease_recoveries + 1,
            lease_owner="abandoned-e2e-worker",
            lease_token=str(uuid4()),
            heartbeat_at=now - timedelta(seconds=2),
            lease_expires_at=now - timedelta(seconds=1),
        )
    )
    if changed.rowcount != 1:
        raise SystemExit("lease cap fixture was unexpectedly claimed")
print(settings.worker_max_lease_recoveries + 1)
""",
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    attempt = seeded.stdout.strip()
    if not attempt.isdecimal():
        raise WorkflowFailure("lease cap: seeded attempt is invalid")
    write_state(
        arguments.state_file,
        {"owner": owner_name, "location": location, "attempt": attempt},
    )


def verify_lease_recovery_cap(arguments: argparse.Namespace) -> None:
    """Prove forward exhaustion independently of the short failed-job retention.

    The router readiness probe can delay the first read past the 60-second
    retention, so an expired job passes when its attempt is unchanged and exactly
    one forward worker logged its exhaustion.
    """
    state = json.loads(arguments.state_file.read_text(encoding="utf-8"))
    owner = ServiceClient(arguments.base_url)
    owner.login(state["owner"], _LEASE_CAP_PASSWORD)
    location = state["location"]
    job_id = location.rsplit("/", 1)[-1]
    job = wait_for_job(owner, location, timeout_seconds=arguments.timeout_seconds)
    require_exhausted_outcome(
        FORWARD_EXHAUSTION_LOG,
        job,
        seeded_attempt=int(state["attempt"]),
        message=_LEASE_CAP_MESSAGE,
    )
    expect(owner.request("GET", f"{location}/result"), 409, "lease cap result denial")
    replay, _ = submit_conversion(
        owner, None, "docx", _LEASE_CAP_SOURCE, idempotency_key=state["owner"]
    )
    require_unchanged_replay(FORWARD_EXHAUSTION_LOG, job | {"id": job_id}, replay)
    other = ServiceClient(arguments.base_url)
    other.login(f"{state['owner']}-other", _LEASE_CAP_PASSWORD)
    expect(other.request("GET", location), 404, "lease cap ownership denial")
    wait_for_exhaustion_log(
        FORWARD_EXHAUSTION_LOG, arguments.log_containers, job_id, timeout_seconds=30
    )


_REVERSE_LEASE_CAP_SOURCE = b"{\\rtf1 Reverse lease recovery cap fixture}"
_REVERSE_LEASE_CAP_SEED = """\
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import insert, select, update

from markweave.config import Settings, StorageProfile
from markweave.persistence.schema import (
    ReversionAttemptRow,
    ReversionBrokerPrincipalRow,
    ReversionJobRow,
)
from markweave.persistence.sql import managed_database_engine, standalone_database_url

settings = Settings.load()
if settings.storage_profile is StorageProfile.STANDALONE:
    url = standalone_database_url(settings.standalone_data_directory)
else:
    url = settings.distributed_database_url.get_secret_value()
now = datetime.now(UTC)
attempt_number = settings.reversion_worker_max_lease_recoveries + 1
attempt_id = str(uuid4())
lease_token = str(uuid4())
worker_id = "abandoned-e2e-reverse-worker"
# A restarted worker may hold an incomplete reconciliation lease on the
# principal; a pre-intent attempt never reaches the broker, so reconciliation
# completes around it exactly as after a real crash before the create intent.
principal_filter = (
    ()
    if settings.reversion_broker_principal_id is None
    else (
        ReversionBrokerPrincipalRow.principal_id
        == str(settings.reversion_broker_principal_id),
    )
)
with managed_database_engine(url) as engine, engine.begin() as connection:
    principals = connection.execute(
        select(
            ReversionBrokerPrincipalRow.principal_id,
            ReversionBrokerPrincipalRow.create_sequence_high_water,
        )
        .where(*principal_filter)
        .with_for_update()
    ).all()
    if len(principals) != 1:
        raise SystemExit("reverse lease cap fixture needs one persisted principal")
    principal_id, high_water = principals[0]
    sequence = high_water + 1
    connection.execute(
        update(ReversionBrokerPrincipalRow)
        .where(ReversionBrokerPrincipalRow.principal_id == principal_id)
        .values(create_sequence_high_water=sequence)
    )
    changed = connection.execute(
        update(ReversionJobRow)
        .where(
            ReversionJobRow.id == sys.argv[1],
            ReversionJobRow.state == "queued",
            ReversionJobRow.source_ready.is_(True),
            ReversionJobRow.attempt == 0,
        )
        .values(
            state="running",
            step="isolating",
            updated_at=now,
            attempt=attempt_number,
            lease_owner=worker_id,
            lease_token=lease_token,
            heartbeat_at=now - timedelta(seconds=2),
            lease_expires_at=now - timedelta(seconds=1),
            current_attempt_id=attempt_id,
        )
    )
    if changed.rowcount != 1:
        raise SystemExit("reverse lease cap fixture was unexpectedly claimed")
    # The final attempt crashed before reserving a create intent, so recovery
    # needs no termination proof (T70/T71).
    connection.execute(
        insert(ReversionAttemptRow).values(
            attempt_id=attempt_id,
            job_id=sys.argv[1],
            attempt_number=attempt_number,
            worker_id=worker_id,
            lease_token=lease_token,
            leased_at=now - timedelta(seconds=3),
            heartbeat_at=now - timedelta(seconds=2),
            lease_expires_at=now - timedelta(seconds=1),
            principal_id=principal_id,
            create_sequence=sequence,
        )
    )
print(attempt_number)
"""


def _submit_reverse_lease_cap(
    owner: ServiceClient, idempotency_key: str
) -> dict[str, Any]:
    body, content_type = multipart(
        [], [("source", "lease-cap.rtf", _REVERSE_LEASE_CAP_SOURCE)]
    )
    response = owner.request(
        "POST",
        "/api/v1/reversions",
        body=body,
        content_type=content_type,
        mutate=True,
        headers={"Idempotency-Key": idempotency_key},
    )
    expect(response, 202, "reverse lease cap submission")
    return decode_object(response, "reverse lease cap submission")


def prepare_reverse_lease_recovery_cap(arguments: argparse.Namespace) -> None:
    """Seed one final pre-intent reverse attempt while execution is held (T201)."""
    if not arguments.application_container:
        raise WorkflowFailure("reverse lease cap: an application container is required")
    admin = ServiceClient(arguments.base_url)
    admin.login(arguments.admin_username, arguments.admin_password)
    owner_name = f"reverse-lease-cap-{uuid.uuid4().hex[:12]}"
    create_user(admin, owner_name, _LEASE_CAP_PASSWORD)
    create_user(admin, f"{owner_name}-other", _LEASE_CAP_PASSWORD)
    owner = ServiceClient(arguments.base_url)
    owner.login(owner_name, _LEASE_CAP_PASSWORD)
    job = _submit_reverse_lease_cap(owner, owner_name)
    if job.get("state") != "queued":
        raise WorkflowFailure("reverse lease cap: submission was not held in queue")
    seeded = subprocess.run(
        [
            "podman",
            "exec",
            "-i",
            arguments.application_container,
            "python",
            "-",
            str(uuid.UUID(str(job["id"]))),
        ],
        input=_REVERSE_LEASE_CAP_SEED,
        text=True,
        check=True,
        capture_output=True,
        timeout=30,
    )
    attempt = seeded.stdout.strip()
    if not attempt.isdecimal():
        raise WorkflowFailure("reverse lease cap: seeded attempt is invalid")
    write_state(
        arguments.state_file,
        {
            "owner": owner_name,
            "location": f"/api/v1/reversions/{job['id']}",
            "attempt": attempt,
        },
    )


_REVERSE_LEASE_CAP_MESSAGE = (
    "Reverse conversion could not resume after repeated interruptions."
)


@dataclass(frozen=True)
class ExhaustionLog:
    """The job-scoped log record a worker writes when it exhausts a job."""

    label: str
    event: str
    operation: str


FORWARD_EXHAUSTION_LOG = ExhaustionLog(
    "lease cap", "job_processing_failed", "lease_recovery"
)
REVERSE_EXHAUSTION_LOG = ExhaustionLog(
    "reverse lease cap", "reversion_job_processing_failed", "reversion_recovery"
)


def exhaustion_records(
    evidence: ExhaustionLog,
    containers: Sequence[str],
    job_id: str,
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[dict[str, Any]]:
    """Return the job-scoped failure records across every recovering runtime."""
    records = []
    for container in containers:
        completed = run(
            ["podman", "logs", container],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        for line in f"{completed.stdout}\n{completed.stderr}".splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if (
                isinstance(record, dict)
                and record.get("event") == evidence.event
                and record.get("job_id") == job_id
            ):
                records.append(record)
    return records


def wait_for_exhaustion_log(  # noqa: PLR0913 - injectable E2E seams
    evidence: ExhaustionLog,
    containers: Sequence[str],
    job_id: str,
    *,
    timeout_seconds: float,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Require exactly one exhaustion record, which outlives retention cleanup.

    Requeues never emit a job-scoped failure, so this record distinguishes
    ``lease_recovery_exhausted`` from a requeue even after the job expired.
    Several runtimes may recover forward jobs, so the count spans all of them.
    """
    deadline = clock() + timeout_seconds
    records = exhaustion_records(evidence, containers, job_id, run=run)
    while not records:
        if clock() >= deadline:
            raise WorkflowFailure(
                f"{evidence.label}: no worker logged exhaustion; the container log "
                "may have been rotated or truncated"
            )
        sleep(0.5)
        records = exhaustion_records(evidence, containers, job_id, run=run)
    if (
        len(records) != 1
        or records[0].get("error_code") != "lease_recovery_exhausted"
        or records[0].get("operation") != evidence.operation
    ):
        raise WorkflowFailure(f"{evidence.label}: worker log does not prove exhaustion")


def require_exhausted_outcome(
    evidence: ExhaustionLog,
    job: dict[str, Any],
    *,
    seeded_attempt: int,
    message: str,
) -> None:
    """Accept the retained failure, or its expiry once cleanup cleared it."""
    if job.get("attempt") != seeded_attempt:
        raise WorkflowFailure(f"{evidence.label}: exhausted job was claimed again")
    if job.get("state") == "failed":
        if (
            job.get("error_code") != "lease_recovery_exhausted"
            or job.get("error_message") != message
        ):
            raise WorkflowFailure(
                f"{evidence.label}: owner did not receive the stable failure"
            )
    elif job.get("state") != "expired":
        raise WorkflowFailure(f"{evidence.label}: job did not end as failed")


def require_unchanged_replay(
    evidence: ExhaustionLog, job: dict[str, Any], replay: dict[str, Any]
) -> None:
    """Idempotent replay must return the same exhausted job, never a new attempt."""
    if (
        replay.get("id") != job.get("id")
        or replay.get("attempt") != job.get("attempt")
        or replay.get("state") not in {"failed", "expired"}
        or (job.get("state") == "expired" and replay.get("state") != "expired")
    ):
        raise WorkflowFailure(
            f"{evidence.label}: idempotent submission changed the failed job"
        )


def verify_reverse_lease_recovery_cap(arguments: argparse.Namespace) -> None:
    """Prove reverse exhaustion independently of the short failed-job retention.

    Cleanup may already have expired the failed job and cleared its error before
    the first read. The unchanged attempt number and the worker's job-scoped
    exhaustion log outlive cleanup, so they are required in every case; the
    owner-visible failure is checked whenever it is still retained.
    """
    state = json.loads(arguments.state_file.read_text(encoding="utf-8"))
    owner = ServiceClient(arguments.base_url)
    owner.login(state["owner"], _LEASE_CAP_PASSWORD)
    location = state["location"]
    job_id = location.rsplit("/", 1)[-1]
    job = wait_for_job(owner, location, timeout_seconds=arguments.timeout_seconds)
    require_exhausted_outcome(
        REVERSE_EXHAUSTION_LOG,
        job,
        seeded_attempt=int(state["attempt"]),
        message=_REVERSE_LEASE_CAP_MESSAGE,
    )
    expect(
        owner.request("GET", f"{location}/result"),
        409,
        "reverse lease cap result denial",
    )
    replay = _submit_reverse_lease_cap(owner, state["owner"])
    require_unchanged_replay(REVERSE_EXHAUSTION_LOG, job | {"id": job_id}, replay)
    other = ServiceClient(arguments.base_url)
    other.login(f"{state['owner']}-other", _LEASE_CAP_PASSWORD)
    expect(other.request("GET", location), 404, "reverse lease cap ownership denial")
    wait_for_exhaustion_log(
        REVERSE_EXHAUSTION_LOG, arguments.log_containers, job_id, timeout_seconds=30
    )


def verify_login_origin(arguments: argparse.Namespace) -> None:
    """Exercise the browser-origin boundary without requiring valid credentials."""
    accepted = ServiceClient(arguments.base_url)
    accepted.login(
        "origin-probe",
        "invalid-origin-probe",
        origin=arguments.login_origin,
        expected=401,
    )
    hostile = ServiceClient(arguments.base_url)
    hostile_error = hostile.login(
        "origin-probe",
        "invalid-origin-probe",
        origin="https://attacker.invalid",
        expected=403,
    )
    if hostile_error.get("code") != "LOGIN_ORIGIN_INVALID":
        raise WorkflowFailure("hostile login: stable origin error missing")


def verify_disabled_login_origin(arguments: argparse.Namespace) -> None:
    """Prove the explicit insecure mode reaches authentication for any origin."""
    for origin in ("null", "https://attacker.invalid"):
        client = ServiceClient(arguments.base_url)
        error = client.login(
            "origin-probe",
            "invalid-origin-probe",
            origin=origin,
            expected=401,
        )
        if error.get("code") != "INVALID_CREDENTIALS":
            raise WorkflowFailure(f"disabled login origin ({origin}): auth not reached")


def verify_session_expiration(arguments: argparse.Namespace) -> None:
    """Prove real final-image absolute expiry in a short-lifetime deployment."""
    client = ServiceClient(arguments.base_url)
    client.login(arguments.admin_username, arguments.admin_password)
    expect(client.request("GET", "/api/v1/session"), 200, "short session baseline")
    time.sleep(3)
    expired = client.request("GET", "/api/v1/session")
    expect(expired, 401, "short absolute session expiration")
    if error_payload(expired).get("code") != "AUTHENTICATION_REQUIRED":
        raise WorkflowFailure("short absolute session expiration: stable error missing")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "exercise",
            "exercise-security-boundaries",
            "exercise-mermaid",
            "verify-login-origin",
            "verify-disabled-login-origin",
            "verify-session-expiration",
            "checkpoint",
            "verify-checkpoint",
            "submit-recovery",
            "verify-recovery",
            "prepare-lease-recovery-cap",
            "verify-lease-recovery-cap",
            "prepare-reverse-lease-recovery-cap",
            "verify-reverse-lease-recovery-cap",
            "verify-expiration",
            "seed-browser-prerequisites",
        ),
    )
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--login-origin")
    parser.add_argument(
        "--profile", required=True, choices=("standalone", "distributed")
    )
    parser.add_argument("--template", type=Path)
    parser.add_argument("--api-metrics-url")
    parser.add_argument("--application-container")
    parser.add_argument(
        "--log-container",
        action="append",
        dest="log_containers",
        help="Container whose logs record lease recovery decisions; repeatable.",
    )
    parser.add_argument("--worker-metrics-url", action="append")
    parser.add_argument("--state-file", type=Path)
    parser.add_argument("--expiration-state-file", type=Path)
    parser.add_argument("--artifact-dir", type=Path)
    parser.add_argument("--output", choices=("docx", "pdf", "both"), default="docx")
    parser.add_argument(
        "--quickstart-pdf",
        action="store_true",
        help="Use a multipage source and verify the quickstart PDF page range.",
    )
    parser.add_argument(
        "--policy-evidence",
        action="store_true",
        help="Persist T59 policy evidence in a source-built final-image checkpoint.",
    )
    parser.add_argument("--timeout-seconds", type=float, default=180.0)
    parser.add_argument(
        "--admin-username",
        default=os.getenv(
            "MARKWEAVE_E2E_ADMIN_USERNAME",
            os.getenv("T21_ADMIN_USERNAME", "e2e-admin"),
        ),
    )
    parser.add_argument(
        "--admin-password",
        default=os.getenv(
            "MARKWEAVE_E2E_ADMIN_PASSWORD",
            os.getenv("T21_ADMIN_PASSWORD", "e2e-admin-password"),
        ),
    )
    return parser


def validate_arguments(
    parser: argparse.ArgumentParser, arguments: argparse.Namespace
) -> None:
    if arguments.command in {
        "exercise",
        "exercise-security-boundaries",
        "exercise-mermaid",
        "checkpoint",
        "submit-recovery",
        "seed-browser-prerequisites",
    }:
        if arguments.template is None:
            parser.error("--template is required for this command")
        if not arguments.template.is_file():
            parser.error("--template must name a readable file")
    if (
        arguments.command
        in {
            "checkpoint",
            "verify-checkpoint",
            "submit-recovery",
            "verify-recovery",
            "prepare-lease-recovery-cap",
            "verify-lease-recovery-cap",
            "prepare-reverse-lease-recovery-cap",
            "verify-reverse-lease-recovery-cap",
            "verify-expiration",
            "seed-browser-prerequisites",
        }
        and arguments.state_file is None
    ):
        parser.error("--state-file is required for checkpoint and recovery commands")
    required = {
        "exercise": ("expiration_state_file", "--expiration-state-file"),
        "verify-lease-recovery-cap": ("log_containers", "--log-container"),
        "verify-reverse-lease-recovery-cap": ("log_containers", "--log-container"),
    }.get(arguments.command)
    if required is not None and not getattr(arguments, required[0]):
        parser.error(f"{required[1]} is required for {arguments.command}")
    if arguments.quickstart_pdf and (
        arguments.command != "checkpoint" or arguments.output == "docx"
    ):
        parser.error("--quickstart-pdf requires a checkpoint with PDF output")
    if arguments.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    if arguments.command == "verify-login-origin" and arguments.login_origin is None:
        parser.error("--login-origin is required for verify-login-origin")
    urls = [arguments.base_url]
    if arguments.login_origin is not None:
        urls.append(arguments.login_origin)
    if arguments.api_metrics_url is not None:
        urls.append(arguments.api_metrics_url)
    urls.extend(arguments.worker_metrics_url or ())
    for value in urls:
        try:
            ServiceClient(value)
        except ValueError as error:
            parser.error(f"service URL is invalid: {error}")


def write_failure_artifact(
    artifact_dir: Path | None, *, profile: str, message: str
) -> None:
    if artifact_dir is None:
        return
    artifact_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "t21-service-failure-v1",
        "profile": profile,
        "failed_at": datetime.now(UTC).isoformat(),
        "message": message[:300],
    }
    path = artifact_dir / "service-failure.json"
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    validate_arguments(parser, arguments)
    commands = {
        "exercise": exercise,
        "exercise-security-boundaries": exercise_security_boundaries,
        "exercise-mermaid": exercise_mermaid,
        "verify-login-origin": verify_login_origin,
        "verify-disabled-login-origin": verify_disabled_login_origin,
        "verify-session-expiration": verify_session_expiration,
        "checkpoint": checkpoint,
        "verify-checkpoint": verify_checkpoint,
        "submit-recovery": submit_recovery,
        "verify-recovery": verify_recovery,
        "prepare-lease-recovery-cap": prepare_lease_recovery_cap,
        "verify-lease-recovery-cap": verify_lease_recovery_cap,
        "prepare-reverse-lease-recovery-cap": prepare_reverse_lease_recovery_cap,
        "verify-reverse-lease-recovery-cap": verify_reverse_lease_recovery_cap,
        "verify-expiration": verify_expiration,
        "seed-browser-prerequisites": seed_browser_prerequisites,
    }
    try:
        commands[arguments.command](arguments)
    except WorkflowFailure as error:
        message = str(error)
        write_failure_artifact(
            arguments.artifact_dir, profile=arguments.profile, message=message
        )
        print(f"service E2E failed: {message}", file=sys.stderr)
        return 1
    except Exception as error:
        message = f"unexpected {type(error).__name__}"
        write_failure_artifact(
            arguments.artifact_dir, profile=arguments.profile, message=message
        )
        print(f"service E2E failed: {message}", file=sys.stderr)
        return 1
    print(f"service E2E {arguments.command} passed for {arguments.profile}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
