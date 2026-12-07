"""Functional API coverage for self-contained HTML and ODT conversion outputs."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.config import Settings
from markweave.malware import TrustingUploadScanner
from markweave.persistence.jobs import SqlJobRepository
from markweave.persistence.sql import managed_database_engine, standalone_database_url
from markweave.storage import ObjectKey, ObjectScope
from tests.functional.test_conversion_api import login
from tests.settings import template_settings

pytestmark = pytest.mark.light_coverage


@pytest.mark.functional
def test_html_and_odt_jobs_are_document_outputs_with_inert_downloads(
    tmp_path: Path,
) -> None:
    admin_password = "admin-" + "password"
    settings = Settings(
        **template_settings(job_active_limit_per_user=10),
        initial_admin_username="admin",
        initial_admin_password=admin_password,
        argon2_memory_cost=8,
        argon2_time_cost=1,
        storage_profile="standalone",
        standalone_data_directory=tmp_path,
        conversion_upload_max_bytes=64,
        conversion_request_max_bytes=1_024,
        conversion_retry_after_seconds=2,
        job_result_retention_seconds=3_600,
    )
    app = create_app(settings, scanner=TrustingUploadScanner())
    with (
        managed_database_engine(standalone_database_url(tmp_path)) as auxiliary_engine,
        TestClient(app, base_url="https://testserver") as client,
    ):
        admin = login(client, "admin", admin_password)
        csrf = str(admin["csrf_token"])
        owner_id = UUID(admin["user"]["id"])
        submitted: dict[str, UUID] = {}
        for output in ("html", "odt"):
            response = client.post(
                "/api/v1/conversions",
                headers={"X-CSRF-Token": csrf},
                files={"source": ("report.md", b"# Report", "text/markdown")},
                data={"output": output, "toc": "true", "toc_depth": "2"},
            )
            assert response.status_code == 202, response.text
            assert response.json()["output"] == output
            submitted[output] = UUID(response.json()["id"])
        rejected = client.post(
            "/api/v1/conversions",
            headers={"X-CSRF-Token": csrf},
            files={"source": ("report.md", b"# Report", "text/markdown")},
            data={"output": "html", "slide_level": "2"},
        )
        assert rejected.status_code == 422

        history = client.get("/api/v1/conversions?output_family=document")
        assert history.status_code == 200
        assert {item["output"] for item in history.json()["items"]} == {
            "html",
            "odt",
        }
        presentations = client.get("/api/v1/conversions?output_family=presentation")
        assert presentations.json()["total"] == 0

        repository = SqlJobRepository(auxiliary_engine)
        for _ in submitted:
            now = datetime.now(UTC)
            claimed = repository.claim(
                "functional-worker", now, now + timedelta(seconds=30)
            )
            assert claimed is not None and claimed.lease_token is not None
            assert claimed.document_options is not None
            assert claimed.document_options.toc is True
            result_id = uuid4()
            content = f"{claimed.output.value}-result".encode()
            app.state.components.object_store.put(
                ObjectKey(ObjectScope.RESULT, owner_id, result_id), content
            )
            repository.succeed(
                claimed.id,
                "functional-worker",
                claimed.lease_token,
                result_id,
                now,
                now + timedelta(hours=1),
            )
            result = client.get(f"/api/v1/conversions/{claimed.id}/result")
            assert result.status_code == 200
            assert result.content == content
            assert result.headers["Content-Type"] == "application/octet-stream"
            assert result.headers["X-Content-Type-Options"] == "nosniff"
            assert result.headers["Content-Disposition"] == (
                f'attachment; filename="report.{claimed.output.value}"'
            )
        assert set(submitted.values()) == {
            UUID(item["id"]) for item in history.json()["items"]
        }
