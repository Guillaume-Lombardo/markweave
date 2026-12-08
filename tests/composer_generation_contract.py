"""Shared failure contract for the two real Composer storage profiles."""

import base64
import hashlib
import io
import os
import zipfile
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from pytest_mock import MockerFixture

from markweave.app import create_app
from markweave.config import Settings
from markweave.conversion.processor import build_production_processor
from markweave.http.components import AppComponents
from markweave.malware import TrustingUploadScanner
from markweave.storage import ObjectKey, ObjectScope
from tests.template_records import publish_template_pair

FAILURES = {
    "raw_html": (
        "validation",
        "Markdown input contains raw HTML. [html_active_markup at 3:1]",
    ),
    "invalid_pandoc_ast": (
        "validation",
        "[pandoc_ast] Pandoc produced an invalid document structure.",
    ),
    "template_required_styles": (
        "template_integrity",
        "[required_styles] Word template is missing required paragraph style 'Normal'."
        " Choose another template or ask its owner to update it.",
    ),
    "template_font_contract": (
        "template_integrity",
        "[font_contract] Template font contract is invalid."
        " Choose another template or ask its owner to update it.",
    ),
}


def _login(client: TestClient, username: str, password: str) -> dict:
    client.cookies.clear()
    login = client.post(
        "/api/v1/login", json={"username": username, "password": password}
    )
    assert login.status_code == 200, login.text
    return login.json()


def _stage_template(
    components: AppComponents, owner_id: UUID, detail: str
) -> dict[str, str]:
    reference = Path("examples/quickstart-template.docx.base64").read_bytes()
    before, after = (
        (b'w:val="Normal"', b'w:val="Confidential Style"')
        if detail == "template_required_styles"
        else (b"<w:rFonts ", b'<w:rFonts w:ascii="Confidential Font" ')
    )
    buffer = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(base64.b64decode(reference))) as source,
        zipfile.ZipFile(buffer, "w") as candidate,
    ):
        for member in source.infolist():
            contents = source.read(member)
            if member.filename == "word/styles.xml":
                assert before in contents
                contents = contents.replace(before, after, 1)
            candidate.writestr(member, contents)
    contents = buffer.getvalue()
    # Simulate a reference published under earlier validation rules. The
    # content still matches the immutable metadata consulted by the worker.
    template_id, version_id = uuid4(), uuid4()
    publish_template_pair(
        components.owned_engines[0],
        owner_id,
        template_id,
        version_id,
        sha256=hashlib.sha256(contents).hexdigest(),
        size=len(contents),
    )
    components.object_store.put(
        ObjectKey(ObjectScope.TEMPLATE_VERSION, owner_id, version_id), contents
    )
    return {"template_id": str(template_id), "template_version_id": str(version_id)}


def _supply_malformed_pandoc_output(mocker: MockerFixture) -> None:
    def start(arguments, _workspace, *, stdout):
        assert "--to=json" in arguments
        read_end, write_end = os.pipe()
        with os.fdopen(write_end, "wb") as stream:
            stream.write(b"Confidential invalid Pandoc JSON")
        return mocker.Mock(stdout=os.fdopen(read_end, "rb"), poll=lambda: 0)

    mocker.patch(
        "markweave.conversion.pandoc.PandocDocxConverter._start", side_effect=start
    )


def assert_generation_validation_failure(
    settings: Settings, detail: str, mocker: MockerFixture
) -> None:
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
        owner_id = UUID(login["user"]["id"])
        markdown = "# Draft\n"
        selection = {}
        if detail == "raw_html":
            markdown += "\n<iframe></iframe>\n"
        elif detail == "invalid_pandoc_ast":
            _supply_malformed_pandoc_output(mocker)
        else:
            selection = _stage_template(components, owner_id, detail)
        draft = store.create_draft_with_source(
            owner_id,
            markdown.encode(),
            "test-scanned-source",
            title="Job validation",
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
            json={"output": "docx", **selection},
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
        expected_code, expected_message = FAILURES[detail]
        assert failed["error_code"] == expected_code
        assert failed["error_message"] == expected_message
        assert failed["error_detail"] == detail
        assert "Confidential" not in response.text
        job = client.get(f"/api/v1/conversions/{failed['job_id']}")
        assert job.status_code == 200, job.text
        assert {
            key: job.json()[key]
            for key in ("error_code", "error_message", "error_detail")
        } == {
            key: failed[key] for key in ("error_code", "error_message", "error_detail")
        }
        generations = client.get(f"{base}/generations")
        assert "Confidential" not in job.text + generations.text
        assert generations.json()["generations"] == [failed]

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
