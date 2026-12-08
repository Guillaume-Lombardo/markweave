"""Unit tests for editable PPTX output of the serverless local pipeline (D22)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any

import pytest

from markweave.conversion import local as local_module
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError
from markweave.conversion.local import (
    POWERPOINT_TEMPLATE_FOR_DOCUMENTS,
    WORD_TEMPLATE_FOR_PPTX,
    LocalConversionError,
    LocalConverter,
    LocalOutput,
)
from markweave.conversion.processor import build_document_engines
from markweave.jobs.models import SourceKind
from markweave.presentations.models import PresentationDialect, PresentationOptions
from markweave.presentations.preparation import PresentationPlan
from markweave.templates.models import TemplateKind
from tests.settings import local_conversion_settings
from tests.unit.conversion.test_archive import png_bytes
from tests.unit.conversion.test_local_conversion import (
    MERMAID,
    TEMPLATE,
    FakePdf,
    FakeProbe,
    archive,
    request,
)
from tests.unit.conversion.test_local_html_odt import WarningDocx

pytestmark = pytest.mark.unit
_SHARED_WARNING = "[image_resized] One image was resized."
_LAYOUT = (
    "[slide_layout] Layout overflow is not measured automatically. "
    "Review the generated slides before presenting."
)
MARP = (
    b"---\nmarp: true\npaginate: true\n---\n# First\n\nVisible\n\n"
    b"<!-- Speaker note -->\n\n---\n\n# Second\n"
)


class FakePresentations:
    """Plan with the real service policy and replace only the Pandoc writer."""

    def __init__(self, real: Any, *, cancel: Any = None) -> None:
        self.real = real
        self.cancel = cancel
        self.plans: list[tuple[PresentationOptions, dict[str, Any]]] = []
        self.renders: list[tuple[PresentationPlan, bytes | None, dict[str, Any]]] = []

    def plan(
        self, source: bytes, options: PresentationOptions, **policy: Any
    ) -> PresentationPlan:
        self.plans.append((options, policy))
        return self.real.plan(source, options, **policy)

    def render(
        self, plan: PresentationPlan, reference: bytes | None, **options: Any
    ) -> bytes:
        self.renders.append((plan, reference, options))
        options["warnings"].append(_SHARED_WARNING)
        if self.cancel is not None:
            self.cancel()
        return b"pptx-bytes"


@pytest.fixture
def engines(mocker):
    docx, pdf = WarningDocx(), FakePdf()
    created: list[FakePresentations] = []

    def build(settings, **options):
        built = build_document_engines(settings, **options)
        presentations = FakePresentations(built.presentations)
        created.append(presentations)
        return replace(built, docx=docx, pdf=pdf, presentations=presentations)

    mocker.patch.object(local_module, "build_document_engines", side_effect=build)
    return docx, pdf, created


def convert(local_request, probe: FakeProbe | None = None, **options: Any):
    return LocalConverter(
        local_conversion_settings(), {}, probe=probe or FakeProbe()
    ).convert(local_request, **options)


def test_pptx_only_uses_the_presentation_pipeline_without_word_or_libreoffice(
    engines,
) -> None:
    docx, pdf, created = engines
    probe = FakeProbe()
    result = convert(request(b"# Deck\n\nText\n", outputs=(LocalOutput.PPTX,)), probe)

    assert probe.calls == [("pandoc", "pandoc")]
    assert docx.calls == []
    assert pdf.contexts == []
    (presentations,) = created
    assert presentations.plans == [
        (
            PresentationOptions(),
            {
                "archive": False,
                "large_archive_confirmed": False,
                "strict": False,
                "discover_images": None,
            },
        )
    ]
    plan, reference, options = presentations.renders[0]
    assert reference is None
    assert plan.document.markdown == "# Deck\n\nText\n"
    assert options["deadline_monotonic"] is None
    assert callable(options["cancelled"])
    assert result.outputs == {LocalOutput.PPTX: b"pptx-bytes"}
    assert result.warnings == (_LAYOUT, _SHARED_WARNING)
    manifest = json.loads(result.manifest)
    assert manifest["outputs"] == [
        {
            "bytes": 10,
            "format": "pptx",
            "sha256": hashlib.sha256(b"pptx-bytes").hexdigest(),
        }
    ]
    assert manifest["presentation"] == {
        "dialect": "markdown",
        "explicit_breaks": False,
        "slide_level": 2,
    }
    assert manifest["template"] == {"mode": "pandoc-default"}
    assert manifest["pdf"] is None
    assert "document_options" not in manifest


def test_presentation_options_and_marp_notes_follow_the_service_plan(
    engines,
) -> None:
    _, _, created = engines
    options = PresentationOptions(PresentationDialect.MARP, 1)
    result = convert(
        request(MARP, outputs=(LocalOutput.PPTX,), presentation_options=options)
    )
    plan = created[0].renders[0][0]
    assert plan.explicit_breaks is True
    assert plan.titles == ("First", "Second")
    assert json.loads(result.manifest)["presentation"] == {
        "dialect": "marp",
        "explicit_breaks": True,
        "slide_level": 1,
    }
    assert result.warnings[0] == (
        "[presentation_metadata at 3:1] Unsupported metadata or styling is not "
        "applied; the PowerPoint template controls appearance."
    )


def test_combined_outputs_share_validation_and_report_each_warning_once(
    engines,
) -> None:
    docx, pdf, created = engines
    probe = FakeProbe()
    result = convert(
        request(
            outputs=(LocalOutput.PPTX, LocalOutput.PDF, LocalOutput.DOCX),
            document_options=DocumentOptions(True, 2, False),
        ),
        probe,
    )
    assert probe.calls == [("pandoc", "pandoc"), ("libreoffice", "soffice")]
    assert len(docx.calls) == 1
    assert len(pdf.contexts) == 1
    assert len(created[0].renders) == 1
    assert list(result.outputs) == [LocalOutput.DOCX, LocalOutput.PDF, LocalOutput.PPTX]
    assert result.warnings == (_SHARED_WARNING, _LAYOUT)
    manifest = json.loads(result.manifest)
    assert [output["format"] for output in manifest["outputs"]] == [
        "docx",
        "pdf",
        "pptx",
    ]
    assert manifest["document_options"]["toc"] is True
    assert manifest["presentation"]["slide_level"] == 2


@pytest.mark.parametrize("reason", ["cancelled", "timeout"])
def test_combined_archive_stops_before_presentation_preparation(
    engines, mocker, reason: str
) -> None:
    prepare_archive = local_module.prepare_archive
    document_prepared = False

    def prepare_document(*args, **kwargs):
        nonlocal document_prepared
        document = prepare_archive(*args, **kwargs)
        document_prepared = True
        return document

    mocker.patch.object(local_module, "prepare_archive", side_effect=prepare_document)
    if reason == "timeout":
        mocker.patch.object(local_module, "time").monotonic.side_effect = lambda: (
            2.0 if document_prepared else 0.0
        )
    docx, _, created = engines
    with pytest.raises(LocalConversionError) as captured:
        convert(
            request(
                archive(b"# Deck\n"),
                SourceKind.ARCHIVE,
                (LocalOutput.DOCX, LocalOutput.PPTX),
            ),
            deadline_monotonic=1.0 if reason == "timeout" else None,
            cancellation_requested=lambda: reason == "cancelled" and document_prepared,
        )

    assert captured.value.code == f"conversion_{reason}"
    assert document_prepared
    assert created[0].plans == []
    assert docx.calls == []


def test_powerpoint_template_is_validated_and_styles_the_presentation(
    engines, mocker
) -> None:
    _, _, created = engines
    validated = local_module.ValidatedTemplate(
        "a" * 64,
        (),
        (),
        (),
        (),
        kind=TemplateKind.PPTX,
        engine_content=b"clean reference",
        warnings=("[template_notice] Removed one relationship.",),
    )
    validate = mocker.patch.object(
        local_module, "validate_template", return_value=validated
    )
    result = convert(
        request(outputs=(LocalOutput.PPTX,), template=b"PK\x03\x04reference")
    )
    assert validate.call_args.args[0] == b"PK\x03\x04reference"
    assert created[0].renders[0][1] == b"clean reference"
    assert result.warnings[0] == "[template_notice] Removed one relationship."
    assert json.loads(result.manifest)["template"] == {
        "kind": "pptx",
        "mode": "local-file",
        "sha256": "a" * 64,
    }


def test_word_template_is_refused_for_pptx_before_any_engine_runs(engines) -> None:
    probe = FakeProbe()
    for outputs in ((LocalOutput.PPTX,), (LocalOutput.DOCX, LocalOutput.PPTX)):
        with pytest.raises(LocalConversionError) as captured:
            convert(request(outputs=outputs, template=TEMPLATE), probe)
        assert (captured.value.code, captured.value.message) == (
            "template_type_invalid",
            WORD_TEMPLATE_FOR_PPTX,
        )
    assert probe.calls == []


@pytest.mark.parametrize(
    "outputs",
    [(LocalOutput.DOCX,), (LocalOutput.HTML,), (LocalOutput.PPTX, LocalOutput.PDF)],
)
def test_powerpoint_template_is_refused_for_document_outputs(
    engines, mocker, outputs
) -> None:
    validated = local_module.ValidatedTemplate(
        "b" * 64, (), (), (), (), kind=TemplateKind.PPTX
    )
    mocker.patch.object(local_module, "validate_template", return_value=validated)
    with pytest.raises(LocalConversionError) as captured:
        convert(request(outputs=outputs, template=b"PK\x03\x04deck"))
    assert (captured.value.code, captured.value.message) == (
        "template_type_invalid",
        POWERPOINT_TEMPLATE_FOR_DOCUMENTS,
    )


def test_mermaid_in_a_presentation_requires_the_diagram_engines(engines) -> None:
    probe = FakeProbe()
    convert(request(MERMAID, outputs=(LocalOutput.PPTX,)), probe)
    assert probe.calls == [
        ("pandoc", "pandoc"),
        ("mermaid-cli", "mmdc"),
        ("chromium", "/usr/bin/google-chrome-stable"),
    ]


def test_archive_presentations_honor_the_large_archive_confirmation(engines) -> None:
    _, _, created = engines
    convert(
        request(
            archive(b"# Packaged\n"),
            SourceKind.ARCHIVE,
            (LocalOutput.PPTX,),
            allow_large_archive=True,
        )
    )
    assert created[0].plans[0][1] == {
        "archive": True,
        "large_archive_confirmed": True,
        "strict": False,
        "discover_images": None,
    }
    assert created[0].renders[0][0].document.markdown == "# Packaged\n"


@pytest.mark.parametrize(
    ("source", "category"),
    [
        (b"# A\n\n<script>alert(1)</script>\n", "[html_active_markup at 3:1]"),
        (b"---\ntitle: [\n---\n# A\n", "[yaml_front_matter at 2:9]"),
    ],
)
def test_presentation_validation_errors_keep_their_category_and_location(
    engines, source: bytes, category: str
) -> None:
    probe = FakeProbe()
    with pytest.raises(ConversionError) as captured:
        convert(request(source, outputs=(LocalOutput.PPTX,)), probe)
    assert captured.value.code.value == "validation"
    assert category in str(captured.value)
    assert engines[2][0].renders == []


def test_presentation_sources_keep_the_shared_bounds(engines) -> None:
    with pytest.raises(LocalConversionError) as captured:
        convert(request(b"", outputs=(LocalOutput.PPTX,)))
    assert captured.value.code == "source_empty"
    with pytest.raises(LocalConversionError) as captured:
        convert(request(b"#" * 70_000_000, outputs=(LocalOutput.PPTX,)))
    assert captured.value.code == "source_too_large"
    with pytest.raises(ConversionError, match="Markdown input is invalid"):
        convert(request(archive(b"# A\n"), outputs=(LocalOutput.PPTX,)))
    with pytest.raises(ConversionError, match="Document archive is invalid"):
        convert(request(b"# A\n", SourceKind.ARCHIVE, (LocalOutput.PPTX,)))
    assert engines[2] and all(not item.plans for item in engines[2])


def test_require_pinned_applies_to_presentations(engines) -> None:
    with pytest.raises(LocalConversionError) as captured:
        convert(
            request(outputs=(LocalOutput.PPTX,), require_pinned=True),
            FakeProbe(pandoc="3.1.0"),
        )
    assert captured.value.code == "engine_version_unpinned"
    assert engines[2][0].renders == []


def test_cancellation_after_the_presentation_writer_is_reported(
    engines, mocker
) -> None:
    cancelled = {"value": False}

    def build(settings, **options):
        built = build_document_engines(settings, **options)
        presentations = FakePresentations(
            built.presentations, cancel=lambda: cancelled.update(value=True)
        )
        return replace(built, presentations=presentations)

    mocker.patch.object(local_module, "build_document_engines", side_effect=build)
    with pytest.raises(LocalConversionError) as captured:
        convert(
            request(outputs=(LocalOutput.PPTX,)),
            cancellation_requested=lambda: cancelled["value"],
        )
    assert captured.value.code == "conversion_cancelled"


def test_requests_bind_options_to_the_matching_outputs() -> None:
    with pytest.raises(ValueError, match="Presentation options require PPTX"):
        request(presentation_options=PresentationOptions())
    with pytest.raises(ValueError, match="Document options require a document"):
        request(
            outputs=(LocalOutput.PPTX,),
            document_options=DocumentOptions(True, None, None),
        )


def test_strict_combined_archive_keeps_images_read_only_by_speaker_notes(
    engines,
) -> None:
    docx, _, created = engines
    source = archive(
        b"---\nmarp: true\n---\n# Deck\n\n<!-- ![Note](note.png) -->\n",
        **{"note.png": png_bytes()},
    )
    result = convert(
        request(
            source,
            SourceKind.ARCHIVE,
            (LocalOutput.DOCX, LocalOutput.PPTX),
            strict=True,
        )
    )
    assert list(result.outputs) == [LocalOutput.DOCX, LocalOutput.PPTX]
    # The Word writer applies --strict to these archive warnings.
    ((_, document, _),) = docx.calls
    assert document.warnings == ()
    assert [str(item.path) for item in document.resources] == ["note.png"]
    assert len(created[0].renders) == 1


def test_strict_combined_archive_keeps_images_read_only_by_documents(
    engines,
) -> None:
    docx, _, created = engines
    source = archive(
        b'---\nabstract: "![Logo](logo.png)"\n---\n# Deck\n\nBody\n',
        **{"logo.png": png_bytes()},
    )
    result = convert(
        request(
            source,
            SourceKind.ARCHIVE,
            (LocalOutput.DOCX, LocalOutput.PPTX),
            strict=True,
        )
    )
    assert list(result.outputs) == [LocalOutput.DOCX, LocalOutput.PPTX]
    ((_, document, _),) = docx.calls
    ((plan, _, _),) = created[0].renders
    assert document.warnings == plan.document.warnings == ()
    assert [str(item.path) for item in plan.document.resources] == ["logo.png"]
