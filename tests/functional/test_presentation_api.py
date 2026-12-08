"""PowerPoint admission, planning and durable worker contracts."""

import io
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
from threading import Barrier
from time import perf_counter

import pytest
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from markweave.app import create_app
from markweave.config import Settings
from markweave.conversion import markdown_blockquote
from markweave.conversion.processor import build_production_processor
from markweave.malware import TrustingUploadScanner
from markweave.presentations.preview import PreviewProcesses, plan_preview
from tests.blockquote_corpus import quoted_document
from tests.http_client import fastapi_app
from tests.settings import template_settings

pytestmark = [pytest.mark.functional, pytest.mark.light_coverage]


def settings_for(tmp_path: Path, *, pandoc: str = "/bin/true") -> Settings:
    return Settings(
        **template_settings(template_pandoc_executable=pandoc),
        initial_admin_username="admin",
        initial_admin_password="test-" + "password",
        argon2_memory_cost=8,
        argon2_time_cost=1,
        storage_profile="standalone",
        standalone_data_directory=tmp_path,
        conversion_upload_max_bytes=1_000_000,
        conversion_request_max_bytes=1_100_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3600,
    )


def client_for(tmp_path: Path, *, pandoc: str = "/bin/true") -> TestClient:
    return TestClient(
        create_app(
            settings_for(tmp_path, pandoc=pandoc), scanner=TrustingUploadScanner()
        ),
        base_url="https://testserver",
    )


@pytest.fixture
def previews_in_api_threads(mocker):
    """Plan previews on API threads so a test can observe patched internals."""

    async def plan(_self, request, *, disconnected=None):
        return await run_in_threadpool(plan_preview, request)

    mocker.patch.object(PreviewProcesses, "plan", plan)


def authenticate(client):
    response = client.post(
        "/api/v1/login", json={"username": "admin", "password": "test-password"}
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


@pytest.mark.light_coverage
def test_presentation_plan_admission_idempotency_and_cancellation(tmp_path):
    with client_for(tmp_path) as client:
        files = {
            "source": ("slides.md", b"## One\n\nText\n\n## Two\n\nEnd", "text/markdown")
        }
        assert client.post("/api/v1/presentation-plan", files=files).status_code == 401
        headers = authenticate(client)
        assert client.post("/api/v1/presentation-plan", files=files).status_code == 403
        plan = client.post("/api/v1/presentation-plan", headers=headers, files=files)
        assert plan.status_code == 200, plan.text
        assert plan.json()["titles"] == ["One", "Two"]
        assert client.get("/api/v1/templates?kind=pptx").json()["items"] == []
        assert (
            client.get("/api/v1/conversion-options?template_kind=pptx").json()[
                "selection_source"
            ]
            == "pandoc_default"
        )
        headers["Idempotency-Key"] = "presentation-request"
        data = {"output": "pptx", "slide_level": "3", "presentation_dialect": "marp"}
        job = client.post(
            "/api/v1/conversions", headers=headers, files=files, data=data
        )
        assert job.status_code == 202, job.text
        assert job.json()["source_filename"] == "slides.md"
        assert (
            client.get("/api/v1/conversions").json()["items"][0]["source_filename"]
            == "slides.md"
        )
        assert job.json()["template_mode"] == "pandoc-default"
        assert job.json()["presentation_options"] == {
            "dialect": "marp",
            "slide_level": 3,
        }
        replay = client.post(
            "/api/v1/conversions", headers=headers, files=files, data=data
        )
        assert replay.json()["id"] == job.json()["id"]
        changed = client.post(
            "/api/v1/conversions",
            headers=headers,
            files=files,
            data={**data, "slide_level": "2"},
        )
        assert changed.status_code == 409
        assert (
            client.post(
                "/api/v1/conversions",
                headers=headers,
                files=files,
                data={**data, "output": "docx"},
            ).status_code
            == 422
        )
        assert (
            client.delete(
                f"/api/v1/conversions/{job.json()['id']}", headers=headers
            ).json()["state"]
            == "cancelled"
        )


@pytest.mark.parametrize(
    "source",
    [
        b"<script>alert(1)</script>",
        b"![bad](ftp://example.com/image.png)",
        b"---\n- invalid\n---\n",
        b"\xff",
    ],
)
@pytest.mark.light_coverage
def test_presentation_plan_rejects_unsafe_or_invalid_input(tmp_path, source):
    with client_for(tmp_path) as client:
        response = client.post(
            "/api/v1/presentation-plan",
            headers=authenticate(client),
            files={"source": ("slides.md", source)},
        )
        assert response.status_code == 422


@pytest.mark.light_coverage
@pytest.mark.parametrize("archive_input", [False, True])
def test_worker_source_bundle_and_default_reference_boundary(
    tmp_path, mocker, archive_input
):
    """Exercise durable publication with a substituted engine, never launching Pandoc."""
    converted = mocker.patch(
        "markweave.presentations.pandoc.PandocPptxConverter.convert",
        return_value=b"engine-output",
    )

    def write_reference(*args, stdout, **kwargs):
        os.write(stdout, b"native-reference")

    mocker.patch("markweave.presentations.runtime._run", side_effect=write_reference)
    with client_for(tmp_path) as client:
        headers = authenticate(client)
        reference = client.get("/api/v1/presentation-reference")
        assert reference.status_code == 200
        assert reference.content == b"native-reference"
        source = b"# First\n\n::: {.ignored}\nText\n:::\n\n::: {.page-break}\n:::\n\n# Second\n"
        filename = "slides.md"
        if archive_input:
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("document.md", source)
            source = buffer.getvalue()
            filename = "slides.zip"
        created = client.post(
            "/api/v1/conversions",
            headers=headers,
            files={"source": (filename, source)},
            data={"output": "pptx-bundle"},
        )
        assert created.status_code == 202
        components = fastapi_app(client).state.components
        worker = components.build_conversion_worker(
            worker_id="bounded-presentation",
            processor=build_production_processor(
                settings_for(tmp_path), components.object_store
            ),
        )
        assert worker.run_once()
        status = client.get(f"/api/v1/conversions/{created.json()['id']}").json()
        assert any(
            warning.startswith("[presentation_div at 3:1]")
            for warning in status["warnings"]
        )
        result = client.get(f"/api/v1/conversions/{created.json()['id']}/result")
        assert result.status_code == 200
        with zipfile.ZipFile(io.BytesIO(result.content)) as bundle:
            assert bundle.read("presentation.pptx") == b"engine-output"
            assert (
                bundle.read(
                    "source/source.zip" if archive_input else "source/document.md"
                )
                == source
            )
            assert (
                json.loads(bundle.read("generation.json"))["template_mode"]
                == "pandoc-default"
            )
        assert converted.call_args.args[1] is None
        assert callable(converted.call_args.kwargs["cancellation_requested"])


@pytest.mark.slow
def test_large_quoted_document_previews_and_converts_with_default_limits(
    tmp_path, mocker
) -> None:
    docx = mocker.patch(
        "markweave.conversion.pandoc.PandocDocxConverter.convert",
        return_value=b"docx-output",
    )
    pptx = mocker.patch(
        "markweave.presentations.pandoc.PandocPptxConverter.convert",
        return_value=b"pptx-output",
    )
    content = quoted_document("mixed", 1_000_000)
    with client_for(tmp_path) as client:
        headers = authenticate(client)
        files = {"source": ("handover.md", content)}
        preview = client.post("/api/v1/presentation-plan", headers=headers, files=files)
        assert preview.status_code == 200, preview.text

        components = fastapi_app(client).state.components
        worker = components.build_conversion_worker(
            worker_id="quoted-document",
            processor=build_production_processor(
                settings_for(tmp_path), components.object_store
            ),
        )
        for output in ("docx", "pptx"):
            created = client.post(
                "/api/v1/conversions",
                headers=headers,
                files=files,
                data={"output": output},
            )
            assert created.status_code == 202, created.text
            assert worker.run_once()
            status = client.get(created.headers["location"]).json()
            assert status["state"] == "succeeded", status.get("error_message")
    docx.assert_called_once()
    pptx.assert_called_once()


@pytest.mark.slow
def test_concurrent_quote_rich_previews_succeed_at_default_capacity(tmp_path) -> None:
    count = 4
    ready = Barrier(count, timeout=10)
    source = quoted_document("technical", 150_000)
    # One user sends every preview here, so only the per-user cap is raised.
    settings = settings_for(tmp_path).model_copy(
        update={"presentation_preview_max_per_user": count}
    )
    with (
        TestClient(
            create_app(settings, scanner=TrustingUploadScanner()),
            base_url="https://testserver",
        ) as client,
        ThreadPoolExecutor(max_workers=count) as pool,
    ):
        headers = authenticate(client)

        def preview(_: int) -> int:
            ready.wait()
            response = client.post(
                "/api/v1/presentation-plan",
                headers=headers,
                files={"source": ("handover.md", source)},
            )
            return response.status_code

        assert list(pool.map(preview, range(count))) == [200] * count


@pytest.mark.parametrize("format_name", ["GIF", "WEBP"])
@pytest.mark.parametrize("ceiling", ["width", "decode_pixels"])
@pytest.mark.usefixtures("previews_in_api_threads")
def test_plan_rejects_oversized_raster_before_pillow_open(
    tmp_path, mocker, format_name, ceiling
):
    from PIL import Image  # noqa: PLC0415

    image = io.BytesIO()
    dimensions = (2_001, 1) if ceiling == "width" else (20, 10)
    Image.new("RGB", dimensions, "blue").save(image, format=format_name)
    filename = f"picture.{format_name.lower()}"
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("document.md", f"![Picture]({filename})")
        archive.writestr(filename, image.getvalue())
    settings = settings_for(tmp_path)
    if ceiling == "width":
        settings = settings.model_copy(
            update={"conversion_image_oversize_policy": "reject"}
        )
    if ceiling == "decode_pixels":
        settings = settings.model_copy(
            update={"conversion_image_decode_max_pixels": 100}
        )
    with TestClient(
        create_app(settings, scanner=TrustingUploadScanner()),
        base_url="https://testserver",
    ) as client:
        headers = authenticate(client)
        open_image = mocker.patch.object(Image, "open")
        response = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("slides.zip", source.getvalue())},
        )
        assert response.status_code == 422
        open_image.assert_not_called()


@pytest.mark.usefixtures("previews_in_api_threads")
def test_plan_bounds_entry_count_before_zipfile(tmp_path, mocker):
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        for index in range(101):
            archive.writestr(f"{index}.md", "# Slide")
    with client_for(tmp_path) as client:
        headers = authenticate(client)
        open_archive = mocker.patch.object(zipfile, "ZipFile")
        response = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("slides.zip", source.getvalue())},
        )
        assert response.status_code == 422
        open_archive.assert_not_called()


def test_presentation_plan_uses_upload_confirmation_and_safe_reason(tmp_path):
    settings = settings_for(tmp_path).model_copy(
        update={
            "conversion_upload_max_bytes": 64,
            "conversion_upload_hard_max_bytes": 256,
        }
    )
    with TestClient(
        create_app(settings, scanner=TrustingUploadScanner()),
        base_url="https://testserver",
    ) as client:
        headers = authenticate(client)
        files = {"source": ("slides.md", b"# One\n\n" + b"word " * 20)}
        reply = client.post("/api/v1/presentation-plan", headers=headers, files=files)
        assert reply.status_code == 413
        assert reply.json()["error"]["code"] == "ARCHIVE_SIZE_CONFIRMATION_REQUIRED"
        reply = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files=files,
            data={"allow_large_archive": "true"},
        )
        assert reply.status_code == 200
        assert reply.json()["titles"] == ["One"]
        reply = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("slides.md", b"# One\n\n" + b"word " * 100)},
            data={"allow_large_archive": "true"},
        )
        assert reply.status_code == 413
        assert reply.json()["error"]["code"] == "CONVERSION_SIZE_LIMIT_EXCEEDED"
        reply = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("slides.md", b"---\ntitle: [private\n---\n# One")},
        )
        assert reply.status_code == 422
        error = reply.json()["error"]
        assert error["code"] == "CONVERSION_VALIDATION"
        assert error["message"].startswith("[yaml_front_matter at ")
        assert "private" not in error["message"]


@pytest.mark.parametrize("limit", ["line_visits", "timeout"])
@pytest.mark.usefixtures("previews_in_api_threads")
def test_blockquote_limit_reaches_admission_and_preview_threads(
    tmp_path, mocker, limit
):
    if limit == "timeout":
        mocker.patch.object(markdown_blockquote, "thread_time", side_effect=count())
        overrides = {"conversion_blockquote_timeout_seconds": 0.5}
    else:
        overrides = {"conversion_blockquote_max_line_visits": 1}
    settings = settings_for(tmp_path).model_copy(update=overrides)
    content = b"---\ntitle: Notes\n---\n\n> > Private quotation\n"
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("document.md", content)
    with TestClient(
        create_app(settings, scanner=TrustingUploadScanner()),
        base_url="https://testserver",
    ) as client:
        headers = authenticate(client)
        started = perf_counter()
        conversion = client.post(
            "/api/v1/conversions",
            headers=headers,
            files={"source": ("notes.zip", package.getvalue())},
            data={"output": "docx"},
        )
        preview = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("notes.md", content)},
        )
        assert perf_counter() - started < 5
        for reply in (conversion, preview):
            assert reply.status_code == 422, reply.text
            error = reply.json()["error"]
            assert error["code"] == "CONVERSION_VALIDATION"
            assert error["message"].startswith("[markdown_blockquote_complexity at 5]")
            assert "Private quotation" not in error["message"]
        assert client.get("/api/v1/conversions").json()["items"] == []
        recovered = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("notes.md", b"## Next slide\n\nPlain text.")},
        )
        assert recovered.status_code == 200
        assert recovered.json()["titles"] == ["Next slide"]


def test_footnote_expansion_budget_reaches_admission_and_preview(tmp_path) -> None:
    settings = settings_for(tmp_path).model_copy(
        update={
            "conversion_upload_max_bytes": 2_000,
            "conversion_request_max_bytes": 100_000,
            "conversion_large_archive_override": False,
            "conversion_max_decompressed_bytes": 2_000,
        }
    )
    content = b"# Notes\n\na" + b"[^1]" * 20 + b"\n\n[^1]: Private " + b"x" * 90
    with TestClient(
        create_app(settings, scanner=TrustingUploadScanner()),
        base_url="https://testserver",
    ) as client:
        headers = authenticate(client)
        preview = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("notes.md", content)},
        )
        assert preview.status_code == 422, preview.text
        error = preview.json()["error"]
        assert error["code"] == "CONVERSION_VALIDATION"
        assert error["message"].startswith("[footnote_expansion] ")
        assert "Private" not in error["message"]
        nested = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": ("notes.md", b"# Notes\n\na[^1]\n\n[^1]: b[^1]\n")},
        )
        assert nested.status_code == 200, nested.text


@pytest.mark.light_coverage
def test_plan_formats_badges_and_file_link_titles(tmp_path) -> None:
    with client_for(tmp_path) as client:
        response = client.post(
            "/api/v1/presentation-plan",
            headers=authenticate(client),
            files={
                "source": (
                    "slides.mkd",
                    b"## [Ready](guide.md)\n\n![CI](https://example.test/ci.svg)",
                )
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["titles"] == ["Ready"]
        assert any(
            warning.startswith("remote_image_omitted")
            for warning in response.json()["warnings"]
        )
