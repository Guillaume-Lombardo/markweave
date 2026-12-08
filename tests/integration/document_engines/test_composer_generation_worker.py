"""Approved Composer Markdown crosses the real document worker and publication boundary."""

import hashlib
import io
import json
import zipfile
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.conversion.processor import build_production_processor
from markweave.malware import TrustingUploadScanner
from tests.composer_generation_contract import (
    FAILURES,
    assert_generation_validation_failure,
)
from tests.functional.test_presentation_api import settings_for


@pytest.mark.integration
@pytest.mark.light_coverage
@pytest.mark.parametrize("detail", FAILURES)
def test_generation_failure_in_standalone_profile(tmp_path, detail, mocker):
    assert_generation_validation_failure(settings_for(tmp_path), detail, mocker)


@pytest.mark.integration
@pytest.mark.requires_pandoc
@pytest.mark.parametrize(
    ("output", "nested_archive"),
    [
        ("docx", False),
        pytest.param("pdf", False, marks=pytest.mark.requires_libreoffice),
        ("pptx", False),
        ("docx", True),
        ("pptx", True),
    ],
)
def test_approved_markdown_generates_exact_native_preview_and_download(
    tmp_path, monkeypatch, output, nested_archive
):
    settings = settings_for(tmp_path, pandoc="pandoc").model_copy(
        update={
            "template_libreoffice_executable": "soffice",
            "composer_upload_max_bytes": 1_000_000,
            "composer_http_request_max_bytes": 1_100_000,
        }
    )
    app = create_app(settings, scanner=TrustingUploadScanner())
    with TestClient(app, base_url="https://testserver") as client:
        login = client.post(
            "/api/v1/login",
            json={"username": "admin", "password": "test-password"},
        )
        assert login.status_code == 200
        owner_id = UUID(login.json()["user"]["id"])
        csrf = login.json()["csrf_token"]
        store = app.state.components.composer_store
        assert store is not None
        markdown = "# Approved\n\nNative exact output at /opt/service/stacks/<stack>/settings.\n"
        source = b"# Original\n"
        source_type = "text/markdown"
        if nested_archive:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("chapter/notes.md", source)
            source = buffer.getvalue()
            source_type = "application/zip"
        draft = store.create_draft_with_source(
            owner_id,
            source,
            "test-scanned-source",
            title="Approved",
            content=markdown,
            media_type=source_type,
        )
        base = f"/api/v1/composer/drafts/{draft.id}"
        approved = client.post(
            f"{base}/revisions/from-draft",
            headers={
                "X-CSRF-Token": csrf,
                "If-Match": draft.etag,
                "Idempotency-Key": f"approve-{output}",
            },
        )
        assert approved.status_code == 201, approved.text
        components = app.state.components
        worker = components.build_conversion_worker(
            worker_id=f"composer-{output}",
            processor=build_production_processor(settings, components.object_store),
        )
        # Exercise the reservation path for an archive claimed as soon as the
        # conversion job is committed and before Composer records its job ID.
        before_attachment = nested_archive and output == "docx"
        if before_attachment:
            attach = type(store).attach_generation_job

            def attach_after_claim(repository, *args, **kwargs):
                assert worker.run_once()
                return attach(repository, *args, **kwargs)

            monkeypatch.setattr(
                type(store), "attach_generation_job", attach_after_claim
            )
        started = client.post(
            f"{base}/revisions/{approved.json()['id']}/generations",
            json={"output": output},
            headers={
                "X-CSRF-Token": csrf,
                "If-Match": approved.headers["ETag"],
                "Idempotency-Key": f"generate-{output}",
            },
        )
        assert started.status_code == 202, started.text
        if not before_attachment:
            assert worker.run_once()
        ready = client.get(f"{base}/generations/{started.json()['id']}")
        assert ready.json()["status"] == "succeeded", ready.text
        assert ready.json()["publishable"] is True
        job = client.get(f"/api/v1/conversions/{started.json()['job_id']}")
        assert job.status_code == 200
        assert any(
            warning.startswith("html_literal at 3:")
            for warning in job.json()["warnings"]
        )
        published = client.post(
            f"{base}/generations/{started.json()['id']}/publish",
            headers={
                "X-CSRF-Token": csrf,
                "If-Match": approved.headers["ETag"],
                "Idempotency-Key": f"publish-{output}",
            },
        )
        assert published.status_code == 201, published.text
        revision = published.json()
        preview = client.get(f"{base}/revisions/{revision['id']}/artifacts/preview")
        download = client.get(f"{base}/revisions/{revision['id']}/artifacts/download")
        result = client.get(f"/api/v1/conversions/{started.json()['job_id']}/result")
        assert preview.status_code == download.status_code == result.status_code == 200
        assert preview.content == download.content == result.content
        assert hashlib.sha256(preview.content).hexdigest() == next(
            item["sha256"]
            for item in revision["artifacts"]
            if item["kind"] == "preview"
        )
        assert json.loads(revision["approved_values"])["content"] == markdown
