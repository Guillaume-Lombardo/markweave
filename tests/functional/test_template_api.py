"""Functional ASGI coverage for the versioned template HTTP contract."""

import json
import stat
import sys
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from pytest_mock import MockerFixture

from markweave.app import create_app
from markweave.config import Settings
from markweave.conversion.archive import ArchiveLimits, read_archive_markdown
from markweave.malware import TrustingUploadScanner
from markweave.templates.errors import TemplateUnavailableError
from tests.golden.citations import citation_archive
from tests.settings import template_settings
from tests.unit.test_template_validation import _docx

pytestmark = [pytest.mark.functional, pytest.mark.light_coverage]


@pytest.fixture(autouse=True)
def launch_template_test_engine(mocker: MockerFixture) -> None:
    """Run the fixture engine without Linux isolation on other development hosts."""
    if sys.platform != "linux":
        mocker.patch(
            "markweave.templates.engines.isolated_engine_command",
            side_effect=lambda arguments: arguments,
        )


def _client(tmp_path: Path) -> TestClient:
    engine = tmp_path / "template-engine"
    probe = json.dumps(
        {
            "blocks": [
                {"t": "Cite", "c": [[], [{"t": "Str", "c": "Citation"}]]},
                {
                    "t": "Div",
                    "c": [
                        ["ref-sample", ["csl-entry"], []],
                        [{"t": "Str", "c": "Sample reference"}],
                    ],
                },
            ],
        }
    )
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib, shutil, sys\n"
        "args=sys.argv[1:]\n"
        "reference=next((x.split('=',1)[1] for x in args if x.startswith('--reference-doc=')), None)\n"
        "output=next((x.split('=',1)[1] for x in args if x.startswith('--output=')), None)\n"
        f"if '--citeproc' in args and output: pathlib.Path(output).write_text({probe!r})\n"
        "elif reference and output: shutil.copyfile(reference, output)\n"
        "elif '--outdir' in args:\n"
        " source=pathlib.Path(args[-1]); target=pathlib.Path(args[args.index('--outdir')+1])/source.name; shutil.copyfile(source,target)\n",
        encoding="utf-8",
    )
    engine.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    return TestClient(
        create_app(
            Settings(
                **template_settings(
                    template_pandoc_executable=str(engine),
                    template_libreoffice_executable=str(engine),
                ),
                initial_admin_username="Admin",
                initial_admin_password="admin-" + "password",
                argon2_memory_cost=8,
                argon2_time_cost=1,
                storage_profile="standalone",
                standalone_data_directory=tmp_path,
                conversion_upload_max_bytes=1_000_000,
                conversion_request_max_bytes=1_100_000,
                conversion_retry_after_seconds=1,
                job_result_retention_seconds=3_600,
            ),
            scanner=TrustingUploadScanner(),
        ),
        base_url="https://testserver",
    )


def _login(client: TestClient, username: str, password: str) -> str:
    response = client.post(
        "/api/v1/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200
    return response.json()["csrf_token"]


def test_template_http_lifecycle_downloads_etags_and_authorization(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as admin:
        admin_csrf = _login(admin, "admin", "admin-password")
        created_user = admin.post(
            "/api/v1/admin/users",
            headers={"X-CSRF-Token": admin_csrf},
            json={"username": "Alice", "password": "alice-password"},
        )
        assert created_user.status_code == 201

        created = admin.post(
            "/api/v1/templates",
            headers={"X-CSRF-Token": admin_csrf},
            data={
                "name": "Finance",
                "description": "Quarterly",
                "expected_fonts": ["Calibri", "Cambria", "Courier New"],
            },
            files={
                "content": ("hostile-name.docx", _docx(), "application/octet-stream")
            },
        )
        assert created.status_code == 201
        template_id = created.json()["id"]
        first_version = created.json()["current_version_id"]
        etag = created.headers["etag"]

        listing = admin.get("/api/v1/templates?name=FINANCE")
        assert listing.json()["total"] == 1
        downloaded = admin.get(f"/api/v1/templates/{template_id}/content")
        assert downloaded.content == _docx()
        assert downloaded.headers["cache-control"] == "private, no-store"
        assert downloaded.headers["content-type"] == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert downloaded.headers["content-disposition"] == (
            f'attachment; filename="template-{template_id}-v1.docx"'
        )
        assert downloaded.headers["etag"].startswith('"sha256-')
        assert downloaded.headers["etag"].endswith('"')
        assert "hostile-name" not in downloaded.headers["content-disposition"]
        assert downloaded.headers["x-content-type-options"] == "nosniff"

        missing = admin.patch(
            f"/api/v1/templates/{template_id}",
            headers={"X-CSRF-Token": admin_csrf},
            json={"name": "Renamed", "description": "Updated"},
        )
        assert missing.status_code == 428
        renamed = admin.patch(
            f"/api/v1/templates/{template_id}",
            headers={"X-CSRF-Token": admin_csrf, "If-Match": etag},
            json={"name": "Renamed", "description": "Updated"},
        )
        assert renamed.status_code == 200
        stale = admin.patch(
            f"/api/v1/templates/{template_id}",
            headers={"X-CSRF-Token": admin_csrf, "If-Match": etag},
            json={"name": "Lost", "description": "Race"},
        )
        assert stale.status_code == 412

        replaced = admin.put(
            f"/api/v1/templates/{template_id}/content",
            headers={"X-CSRF-Token": admin_csrf, "If-Match": renamed.headers["etag"]},
            files={
                "content": ("replacement.docx", _docx(), "application/octet-stream")
            },
            data={"expected_fonts": ["Calibri", "Cambria", "Courier New"]},
        )
        assert replaced.status_code == 201
        versions = admin.get(f"/api/v1/templates/{template_id}/versions").json()
        assert [item["number"] for item in versions] == [2, 1]
        historical = admin.get(
            f"/api/v1/templates/{template_id}/versions/{first_version}/content"
        )
        assert historical.content == _docx()
        assert historical.headers["cache-control"] == "private, no-store"
        assert historical.headers["content-type"] == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert historical.headers["content-disposition"] == (
            f'attachment; filename="template-{template_id}-v1.docx"'
        )
        assert historical.headers["etag"] == downloaded.headers["etag"]
        assert historical.headers["x-content-type-options"] == "nosniff"

        restored = admin.post(
            f"/api/v1/templates/{template_id}/versions/{first_version}/restore",
            headers={"X-CSRF-Token": admin_csrf, "If-Match": replaced.headers["etag"]},
        )
        assert restored.status_code == 201
        assert restored.json()["restored_from_version_id"] == first_version

        with _client(tmp_path) as alice:
            alice_csrf = _login(alice, "alice", "alice-password")
            assert (
                alice.get(f"/api/v1/templates/{template_id}/content").status_code == 200
            )
            forbidden = alice.post(
                f"/api/v1/templates/{template_id}/archive",
                headers={
                    "X-CSRF-Token": alice_csrf,
                    "If-Match": restored.headers["etag"],
                },
            )
            assert forbidden.status_code == 403

        archived = admin.post(
            f"/api/v1/templates/{template_id}/archive",
            headers={"X-CSRF-Token": admin_csrf, "If-Match": restored.headers["etag"]},
        )
        assert archived.status_code == 200
        deleted = admin.delete(
            f"/api/v1/templates/{template_id}",
            headers={"X-CSRF-Token": admin_csrf, "If-Match": archived.headers["etag"]},
        )
        assert deleted.status_code == 204
        assert admin.get(f"/api/v1/templates/{template_id}").status_code == 404


def test_document_defaults_freeze_on_submission_and_replay(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        token = _login(client, "admin", "admin-password")
        headers = {"X-CSRF-Token": token}
        created = client.post(
            "/api/v1/templates",
            headers=headers,
            data={
                "name": "Report",
                "description": "Report structure",
                "expected_fonts": ["Calibri", "Cambria", "Courier New"],
                "toc": "true",
                "toc_depth": "2",
                "number_sections": "true",
                "pdf_profile": "pdf-a-2b",
            },
            files={"content": ("reference.docx", _docx())},
        )
        assert created.status_code == 201
        template = created.json()
        assert template["document_options"] == {
            "toc": True,
            "toc_depth": 2,
            "number_sections": True,
            "pdf_profile": "pdf-a-2b",
        }
        form = {
            "output": "both",
            "template_id": template["id"],
            "template_version_id": template["current_version_id"],
            "number_sections": "false",
        }

        def submit(options: dict[str, str], key: str) -> Response:
            return client.post(
                "/api/v1/conversions",
                data=options,
                files={"source": ("source.md", b"# Report")},
                headers={**headers, "Idempotency-Key": key},
            )

        first = submit(form, "original")
        assert first.status_code == 202
        assert first.json()["document_options"] == {
            "toc": True,
            "toc_depth": 2,
            "number_sections": False,
            "pdf_profile": "pdf-a-2b",
        }
        response = client.patch(
            f"/api/v1/templates/{template['id']}",
            json={
                "name": "Report",
                "description": "Changed defaults",
                "document_options": {"pdf_profile": "tagged"},
            },
            headers={**headers, "If-Match": created.headers["etag"]},
        )
        assert response.status_code == 200
        assert response.json()["current_version_id"] == template["current_version_id"]
        replay = submit(form, "original")
        assert replay.status_code == 202
        assert replay.json()["id"] == first.json()["id"]
        assert replay.json()["document_options"] == first.json()["document_options"]
        assert (
            submit({**form, "number_sections": "true"}, "original").status_code == 409
        )
        assert submit({**form, "toc_depth": "7"}, "invalid-depth").status_code == 422
        assert (
            submit({**form, "pdf_profile": "pdf-ua"}, "invalid-profile").status_code
            == 422
        )
        assert (
            submit({**form, "pdf_profile": "standard"}, "original").status_code == 409
        )
        overridden = submit({**form, "pdf_profile": "standard"}, "override")
        assert overridden.status_code == 202
        assert overridden.json()["document_options"]["pdf_profile"] == "standard"
        assert (
            client.delete(overridden.headers["location"], headers=headers).status_code
            == 200
        )
        fresh = submit(form, "new")
        assert fresh.status_code == 202
        assert fresh.json()["document_options"] == {
            "toc": False,
            "toc_depth": 3,
            "number_sections": False,
            "pdf_profile": "tagged",
        }


def test_invalid_template_is_sanitized_and_never_published(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        csrf = _login(client, "admin", "admin-password")
        response = client.post(
            "/api/v1/templates",
            headers={"X-CSRF-Token": csrf},
            data={
                "name": "Unsafe",
                "description": "Rejected",
                "expected_fonts": "Calibri",
            },
            files={
                "content": ("secret.docx", b"not-a-docx", "application/octet-stream")
            },
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "TEMPLATE_INVALID_PACKAGE"
        assert "secret.docx" not in response.text
        blank = client.post(
            "/api/v1/templates",
            headers={"X-CSRF-Token": csrf},
            data={
                "name": "   ",
                "description": "Rejected",
                "expected_fonts": "Calibri",
            },
            files={"content": ("safe.docx", _docx(), "application/octet-stream")},
        )
        assert blank.status_code == 422
        assert blank.json()["error"]["code"] == "TEMPLATE_REQUEST_INVALID"
        assert client.get("/api/v1/templates").json()["total"] == 0


def test_expected_font_empty_sentinel_clears_without_normalizing_invalid_values(
    tmp_path: Path,
) -> None:
    with _client(tmp_path) as client:
        csrf = _login(client, "admin", "admin-password")
        created = client.post(
            "/api/v1/templates",
            headers={"X-CSRF-Token": csrf},
            data={
                "name": "No declaration",
                "description": "Explicitly cleared",
                "expected_fonts": "",
            },
            files={"content": ("template.docx", _docx(), "application/octet-stream")},
        )
        assert created.status_code == 201
        template_id = created.json()["id"]
        versions = client.get(f"/api/v1/templates/{template_id}/versions")
        assert versions.status_code == 200
        assert versions.json()[0]["declared_fonts"] == []
        assert versions.json()[0]["resolved_fonts"] == []

        replaced = client.put(
            f"/api/v1/templates/{template_id}/content",
            headers={
                "X-CSRF-Token": csrf,
                "If-Match": created.headers["etag"],
            },
            data={"expected_fonts": ""},
            files={
                "content": ("replacement.docx", _docx(), "application/octet-stream")
            },
        )
        assert replaced.status_code == 201
        assert replaced.json()["declared_fonts"] == []
        assert replaced.json()["resolved_fonts"] == []

        for expected_fonts in (("   ",), ("Calibri", ""), ("", "Calibri")):
            invalid_create = client.post(
                "/api/v1/templates",
                headers={"X-CSRF-Token": csrf},
                data={
                    "name": "Invalid declaration",
                    "description": "Must not be normalized",
                    "expected_fonts": expected_fonts,
                },
                files={
                    "content": ("template.docx", _docx(), "application/octet-stream")
                },
            )
            assert invalid_create.status_code == 422
            assert invalid_create.json()["error"]["code"] == "TEMPLATE_FONT_CONTRACT"

            invalid_replace = client.put(
                f"/api/v1/templates/{template_id}/content",
                headers={
                    "X-CSRF-Token": csrf,
                    "If-Match": replaced.headers["etag"],
                },
                data={"expected_fonts": expected_fonts},
                files={
                    "content": (
                        "replacement.docx",
                        _docx(),
                        "application/octet-stream",
                    )
                },
            )
            assert invalid_replace.status_code == 422
            assert invalid_replace.json()["error"]["code"] == ("TEMPLATE_FONT_CONTRACT")

        final_versions = client.get(f"/api/v1/templates/{template_id}/versions")
        assert final_versions.status_code == 200
        assert len(final_versions.json()) == 2


def test_csl_template_catalogue_requires_admin_and_retains_each_version(
    tmp_path: Path,
) -> None:
    style_directory = Path("src/markweave/conversion/csl")
    original = (style_directory / "harvard-cite-them-right-1.csl").read_bytes()
    replacement = (style_directory / "ieee-1.csl").read_bytes()
    with _client(tmp_path) as client:
        csrf = _login(client, "admin", "admin-password")
        admin_headers = {"X-CSRF-Token": csrf}
        assert (
            client.post(
                "/api/v1/admin/users",
                headers=admin_headers,
                json={"username": "Alice", "password": "alice-password"},
            ).status_code
            == 201
        )
        create_fields = {
            "name": "Custom Harvard",
            "description": "Citations",
            "expected_fonts": [""],
        }
        created = client.post(
            "/api/v1/citation-styles",
            data=create_fields,
            headers=admin_headers,
            files={"content": ("style.csl", original)},
        )
        assert created.status_code == 201, created.text
        style = created.json()
        assert style["kind"] == "csl"
        path = f"/api/v1/citation-styles/{style['id']}"
        version = style["current_version_id"]
        replaced = client.put(
            f"{path}/content",
            headers={**admin_headers, "If-Match": created.headers["etag"]},
            data={"expected_fonts": [""]},
            files={"content": ("style.csl", replacement)},
        )
        assert replaced.status_code == 201, replaced.text
        assert replaced.json()["id"] != version
        assert replaced.json()["validation_trace"] == ["static_csl", "pandoc_citeproc"]
        assert client.get(f"{path}/content").content == replacement
        assert client.get("/api/v1/citation-styles").json()["total"] == 1
        assert client.get("/api/v1/templates").json()["total"] == 0
        assert isinstance(client.app, FastAPI)
        catalogue = client.app.state.components.templates
        assert catalogue.resolve_csl_style(UUID(style["id"]), UUID(version)) == original
        with pytest.raises(TemplateUnavailableError):
            catalogue.resolve_csl_style(UUID(int=0), UUID(version))
        assert client.put(f"{path}/preferred", headers=admin_headers).status_code == 404

        client.cookies.clear()
        alice_headers = {"X-CSRF-Token": _login(client, "alice", "alice-password")}
        downloaded = client.get(f"{path}/versions/{version}/content")
        assert downloaded.status_code == 200
        assert downloaded.content == original
        assert (
            downloaded.headers["content-type"]
            == "application/vnd.citationstyles.style+xml"
        )
        assert (
            client.post(
                "/api/v1/citation-styles",
                data=create_fields,
                headers=alice_headers,
                files={"content": ("style.csl", original)},
            ).status_code
            == 403
        )
        assert (
            client.put(
                f"{path}/content",
                headers={**alice_headers, "If-Match": replaced.headers["etag"]},
                data={"expected_fonts": [""]},
                files={"content": ("style.csl", original)},
            ).status_code
            == 403
        )

        source = citation_archive(style=f"{style['id']}/{version}")
        uploaded = client.post(
            "/api/v1/conversions",
            headers=alice_headers,
            data={"output": "docx"},
            files={"source": ("citations.zip", source)},
        )
        assert uploaded.status_code == 202, uploaded.text
        job = client.app.state.components.job_repository.get(
            UUID(uploaded.json()["id"])
        )
        assert job.citation_style_version_id == UUID(version)

        client.cookies.clear()
        admin_headers = {
            "X-CSRF-Token": _login(client, "admin", "admin-password"),
            "If-Match": replaced.headers["etag"],
        }
        archived = client.post(f"{path}/archive", headers=admin_headers)
        assert archived.status_code == 200
        assert catalogue.resolve_csl_style(UUID(style["id"]), UUID(version)) == original
        assert (
            client.delete(
                path,
                headers={**admin_headers, "If-Match": archived.headers["etag"]},
            ).status_code
            == 412
        )
        rejected = client.post(
            "/api/v1/conversions",
            headers={"X-CSRF-Token": admin_headers["X-CSRF-Token"]},
            data={"output": "docx"},
            files={"source": ("citations.zip", source)},
        )
        assert rejected.status_code == 422


def test_conversion_rechecks_session_after_citation_selection(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    with _client(tmp_path) as client:
        csrf = _login(client, "admin", "admin-password")
        token = client.cookies.get("md_converter_session")
        assert isinstance(client.app, FastAPI)
        auth = client.app.state.components.authentication

        def revoke_during_read(data: bytes, limits: ArchiveLimits) -> str:
            markdown = read_archive_markdown(data, limits)
            auth.logout(token)
            return markdown

        mocker.patch(
            "markweave.http.routers.conversions.read_archive_markdown",
            side_effect=revoke_during_read,
        )
        response = client.post(
            "/api/v1/conversions",
            headers={"X-CSRF-Token": csrf},
            data={"output": "docx"},
            files={"source": ("citations.zip", citation_archive())},
        )
        assert response.status_code == 401
