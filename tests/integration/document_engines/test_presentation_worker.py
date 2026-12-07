"""Real Pandoc worker publication for Markdown and image ZIP presentations."""

import io
import json
import zipfile

import pytest
from PIL import Image

from markweave.conversion.processor import build_production_processor
from tests.functional.test_presentation_api import (
    authenticate,
    client_for,
    settings_for,
)
from tests.http_client import fastapi_app


@pytest.mark.integration
@pytest.mark.requires_pandoc
@pytest.mark.parametrize("output", ["pptx", "pptx-bundle"])
@pytest.mark.parametrize("archive_input", [False, True])
def test_real_worker_generates_without_any_template(tmp_path, output, archive_input):
    with client_for(tmp_path, pandoc="pandoc") as client:
        headers = authenticate(client)
        app = fastapi_app(client)
        components = app.state.components
        # The application-owned settings are also the processor's actual configuration.
        settings = settings_for(tmp_path, pandoc="pandoc")
        worker = components.build_conversion_worker(
            worker_id="pptx-integration",
            processor=build_production_processor(settings, components.object_store),
        )
        reference = client.get("/api/v1/presentation-reference")
        assert reference.status_code == 200
        with zipfile.ZipFile(io.BytesIO(reference.content)) as package:
            assert "ppt/presentation.xml" in package.namelist()
        original = (
            b"::: {.page-break}\n:::\n\n"
            b"## First\n\n::: {.unsupported}\nEditable text\n:::\n\n"
            b"::: {.page-break}\n:::\n\n::: {.page-break}\n:::\n\n## Second\n\n- A bullet\n"
        )
        filename = "slides.md"
        if archive_input:
            image = io.BytesIO()
            Image.new("RGB", (10, 10), "blue").save(image, format="PNG")
            package = io.BytesIO()
            with zipfile.ZipFile(package, "w") as source_zip:
                source_zip.writestr(
                    "slides.md", original + b"\n![Local image](image.png)\n"
                )
                source_zip.writestr("image.png", image.getvalue())
            original = package.getvalue()
            filename = "slides.zip"
        preview = client.post(
            "/api/v1/presentation-plan",
            headers=headers,
            files={"source": (filename, original)},
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["titles"] == ["First", "Second"]
        created = client.post(
            "/api/v1/conversions",
            headers=headers,
            files={"source": (filename, original)},
            data={"output": output},
        )
        assert created.status_code == 202, created.text
        job_id = created.json()["id"]
        assert worker.run_once()
        finished = client.get(f"/api/v1/conversions/{job_id}").json()
        assert finished["state"] == "succeeded", finished
        assert any(
            warning.startswith("[presentation_div at 6:1]")
            for warning in finished["warnings"]
        )
        result = client.get(f"/api/v1/conversions/{job_id}/result")
        assert result.status_code == 200
        content = result.content
        if output == "pptx-bundle":
            with zipfile.ZipFile(io.BytesIO(content)) as bundle:
                assert (
                    bundle.read(
                        "source/source.zip" if archive_input else "source/document.md"
                    )
                    == original
                )
                assert (
                    json.loads(bundle.read("generation.json"))["template_mode"]
                    == "pandoc-default"
                )
                content = bundle.read("presentation.pptx")
        with zipfile.ZipFile(io.BytesIO(content)) as slides:
            assert sorted(
                name
                for name in slides.namelist()
                if name.startswith("ppt/slides/slide")
            ) == [
                "ppt/slides/slide1.xml",
                "ppt/slides/slide2.xml",
            ]
            if archive_input:
                assert any(name.startswith("ppt/media/") for name in slides.namelist())
            assert b"Editable text" in slides.read("ppt/slides/slide1.xml")
            assert b"A bullet" in slides.read("ppt/slides/slide2.xml")


@pytest.mark.integration
@pytest.mark.requires_pandoc
def test_real_pandoc_keeps_note_only_and_column_slides(tmp_path):
    source = (
        b"# First\n\n---\n\n::: notes\n## Hidden\n:::\n\n---\n\n"
        b":::: columns\n::: column\n## Left\n:::\n::: column\nRight\n:::\n::::\n"
        b"\n# Last\n\nText\n"
    )
    files = {"source": ("slides.md", source)}
    with client_for(tmp_path, pandoc="pandoc") as client:
        headers = authenticate(client)
        components = fastapi_app(client).state.components
        worker = components.build_conversion_worker(
            worker_id="pptx-block-integration",
            processor=build_production_processor(
                settings_for(tmp_path, pandoc="pandoc"), components.object_store
            ),
        )
        preview = client.post("/api/v1/presentation-plan", headers=headers, files=files)
        assert preview.status_code == 200
        assert preview.json()["titles"] == [
            "First",
            "Untitled slide",
            "Untitled slide",
            "Last",
        ]
        created = client.post(
            "/api/v1/conversions", headers=headers, files=files, data={"output": "pptx"}
        )
        assert created.status_code == 202
        assert worker.run_once()
        result = client.get(f"/api/v1/conversions/{created.json()['id']}/result")
        assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as slides:
        assert (
            len(
                [
                    name
                    for name in slides.namelist()
                    if name.startswith("ppt/slides/slide")
                ]
            )
            == 4
        )
        assert b"Last" in slides.read("ppt/slides/slide4.xml")
