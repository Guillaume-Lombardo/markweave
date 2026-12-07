"""Shared failure contract for the two real Composer storage profiles."""

from uuid import UUID

from fastapi.testclient import TestClient

from markweave.app import create_app
from markweave.config import Settings
from markweave.conversion.processor import build_production_processor
from markweave.malware import TrustingUploadScanner


def _login(client: TestClient, username: str, password: str) -> dict:
    client.cookies.clear()
    login = client.post(
        "/api/v1/login", json={"username": username, "password": password}
    )
    assert login.status_code == 200, login.text
    return login.json()


def assert_generation_validation_failure(settings: Settings) -> None:
    settings = settings.model_copy(
        update={
            "composer_upload_max_bytes": 1_000_000,
            "composer_http_request_max_bytes": 1_100_000,
        }
    )
    app = create_app(settings, scanner=TrustingUploadScanner())
    with TestClient(app, base_url="https://testserver") as client:
        login = _login(client, "admin", "test-password")
        headers = {"X-CSRF-Token": login["csrf_token"]}
        components = app.state.components
        store = components.composer_store
        assert store is not None
        markdown = "# Draft\n\n<iframe></iframe>\n"
        draft = store.create_draft_with_source(
            UUID(login["user"]["id"]),
            markdown.encode(),
            "test-scanned-source",
            title="Raw HTML validation",
            content=markdown,
            media_type="text/markdown",
        )
        base = f"/api/v1/composer/drafts/{draft.id}"
        approved = client.post(
            f"{base}/revisions/from-draft",
            headers={**headers, "If-Match": draft.etag, "Idempotency-Key": "approve"},
        )
        assert approved.status_code == 201, approved.text
        started = client.post(
            f"{base}/revisions/{approved.json()['id']}/generations",
            json={"output": "docx"},
            headers={
                **headers,
                "If-Match": approved.headers["ETag"],
                "Idempotency-Key": "generate",
            },
        )
        assert started.status_code == 202, started.text
        worker = components.build_conversion_worker(
            worker_id="composer-validation",
            processor=build_production_processor(settings, components.object_store),
        )
        assert worker.run_once()
        generation_path = started.headers["Location"]
        response = client.get(generation_path)
        assert response.status_code == 200, response.text
        failed = response.json()
        assert failed["status"] == "failed"
        assert failed["publishable"] is False
        assert failed["error_code"] == "validation"
        assert failed["error_message"] == (
            "Markdown input contains raw HTML. [html_active_markup at 3:1]"
        )
        assert failed["error_detail"] == "raw_html"
        job = client.get(f"/api/v1/conversions/{failed['job_id']}")
        assert job.status_code == 200, job.text
        assert job.json()["error_code"] == failed["error_code"]
        assert job.json()["error_message"] == failed["error_message"]
        assert job.json()["error_detail"] == failed["error_detail"]
        assert client.get(f"{base}/generations").json()["generations"] == [failed]

        other_password = "other-test-" + "password"
        created = client.post(
            "/api/v1/admin/users",
            json={
                "username": "other-user",
                "password": other_password,
                "password_change_required": False,
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text
        _login(client, "other-user", other_password)
        for path in (generation_path, f"{base}/generations"):
            denied = client.get(path)
            assert denied.status_code == 404
            assert failed["error_message"] not in denied.text
