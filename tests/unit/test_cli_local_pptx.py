"""Unit coverage for PPTX output of ``markweave convert --local`` (D22)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from markweave.cli.commands import conversions, local_conversion
from markweave.cli.main import build_parser
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.local import (
    POWERPOINT_TEMPLATE_FOR_DOCUMENTS,
    WORD_TEMPLATE_FOR_PPTX,
    LocalConversionResult,
    LocalOutput,
)
from markweave.conversion.local_settings import LocalConversionSettings
from markweave.presentations.models import PresentationDialect, PresentationOptions
from tests.settings import local_conversion_settings
from tests.unit.test_cli_local_conversion import PANDOC, FakeConverter, local, run

pytestmark = pytest.mark.unit
__all__ = ["local"]
_DIV_WARNING = (
    "[presentation_div at 3:1] Unsupported fenced div was unwrapped. "
    "Its content was kept."
)


def test_pptx_alone_uses_default_presentation_options(local: Path, capsys) -> None:
    status, out, err = run(
        capsys,
        "convert",
        str(local / "doc.md"),
        "--local",
        "--to",
        "pptx",
        "-o",
        str(local / "out"),
    )
    assert (status, err) == (0, "")
    assert out == (
        "Converted locally to doc.pptx; traceability: doc.traceability.json.\n"
    )
    assert (local / "out" / "doc.pptx").read_bytes() == b"pptx-bytes"
    assert (local / "out" / "doc.pptx").stat().st_mode & 0o777 == 0o600
    request = FakeConverter.instances[0].requests[0]
    assert request.outputs == frozenset({LocalOutput.PPTX})
    assert request.presentation_options == PresentationOptions()
    assert request.document_options is None


def test_presentation_options_and_combined_outputs_are_forwarded(
    local: Path, capsys
) -> None:
    status, out, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--to",
        "pptx,docx,pdf",
        "--presentation-dialect",
        "marp",
        "--slide-level",
        "1",
        "--toc",
        "true",
        "-o",
        str(local / "out"),
    )
    assert (status, err) == (0, "")
    payload = json.loads(out)
    assert [item["file"] for item in payload["outputs"]] == [
        "doc.docx",
        "doc.pdf",
        "doc.pptx",
    ]
    request = FakeConverter.instances[0].requests[0]
    assert request.presentation_options == PresentationOptions(
        PresentationDialect.MARP, 1
    )
    assert request.document_options is not None
    assert request.document_options.toc is True


def test_located_presentation_warnings_reach_json_and_human_output(
    local: Path, capsys
) -> None:
    FakeConverter.outcome = LocalConversionResult(
        {LocalOutput.PPTX: b"p"}, b"{}", (PANDOC,), (_DIV_WARNING,)
    )
    arguments = ("convert", str(local / "doc.md"), "--local", "--to", "pptx")
    status, out, _ = run(
        capsys, "--json", *arguments, "-o", str(local / "out"), "--overwrite"
    )
    assert status == 0
    assert json.loads(out)["warnings"] == [_DIV_WARNING]
    status, _, err = run(capsys, *arguments, "-o", str(local / "out"), "--overwrite")
    assert (status, err) == (0, f"warning: {_DIV_WARNING}\n")


def test_presentation_validation_errors_keep_category_and_location(
    local: Path, capsys
) -> None:
    message = "Markdown input contains raw HTML. [html_active_markup at 5:1]"
    FakeConverter.outcome = ConversionError(ConversionErrorCode.VALIDATION, message)
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--to",
        "pptx",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"] == {"code": "validation", "message": message}
    assert list((local / "out").iterdir()) == []


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("--slide-level", "3"), "--slide-level requires --to pptx."),
        (
            ("--to", "docx", "--presentation-dialect", "marp"),
            "--presentation-dialect requires --to pptx.",
        ),
        (
            ("--to", "pptx", "--toc", "true"),
            "--toc applies to docx, pdf, html, and odt outputs, not pptx.",
        ),
        (
            ("--to", "pptx", "--pdf-profile", "standard"),
            "--pdf-profile applies to docx, pdf, html, and odt outputs, not pptx.",
        ),
    ],
)
def test_options_without_a_matching_output_are_usage_errors(
    local: Path, capsys, arguments: tuple[str, ...], message: str
) -> None:
    status, out, err = run(
        capsys, "convert", str(local / "doc.md"), "--local", *arguments
    )
    assert (status, out) == (2, "")
    assert message in err
    assert FakeConverter.instances == []


def test_remote_presentation_options_keep_the_http_handler() -> None:
    namespace = build_parser().parse_args(
        ("convert", "deck.md", "--output", "pptx", "--slide-level", "3")
    )
    assert namespace.command_handler is conversions._convert
    assert namespace.command_name.values["slide_level"] == 3


@pytest.mark.parametrize(
    ("template", "formats", "message"),
    [
        ("t.docx", "pptx", WORD_TEMPLATE_FOR_PPTX),
        ("t.DOCX", "docx,pptx", WORD_TEMPLATE_FOR_PPTX),
        ("deck.pptx", "docx", POWERPOINT_TEMPLATE_FOR_DOCUMENTS),
        ("deck.pptx", "pptx,html", POWERPOINT_TEMPLATE_FOR_DOCUMENTS),
        (
            "deck.potx",
            "pptx",
            "The local template must be a Word .docx or a PowerPoint .pptx file.",
        ),
    ],
)
def test_template_type_must_match_the_requested_outputs(
    local: Path, capsys, template: str, formats: str, message: str
) -> None:
    (local / template).write_bytes(b"PK\x03\x04template")
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--to",
        formats,
        "--template",
        str(local / template),
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"] == {
        "code": "template_type_invalid",
        "message": message,
    }
    assert FakeConverter.instances == []


def test_powerpoint_template_is_read_for_pptx_output(local: Path, capsys) -> None:
    (local / "deck.pptx").write_bytes(b"PK\x03\x04deck")
    status, _, err = run(
        capsys,
        "convert",
        str(local / "doc.md"),
        "--local",
        "--to",
        "pptx",
        "--template",
        str(local / "deck.pptx"),
        "-o",
        str(local / "out"),
    )
    assert (status, err) == (0, "")
    assert FakeConverter.instances[0].requests[0].template == b"PK\x03\x04deck"


def test_local_batch_converts_every_source_to_pptx(local: Path, capsys, mocker) -> None:
    mocker.patch.object(
        LocalConversionSettings, "load", return_value=local_conversion_settings()
    )
    (local / "decks").mkdir()
    (local / "decks" / "first.md").write_text("# First\n", encoding="utf-8")
    (local / "decks" / "second.md").write_text("# Second\n", encoding="utf-8")
    status, out, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "decks"),
        "--batch",
        "--local",
        "--to",
        "pptx",
        "--slide-level",
        "1",
        "-o",
        str(local / "out"),
    )
    assert (status, err) == (0, "")
    report = json.loads(out)
    assert (report["succeeded"], report["failed"]) == (2, 0)
    assert sorted(path.name for path in (local / "out").iterdir()) == [
        "first.pptx",
        "first.traceability.json",
        "second.pptx",
        "second.traceability.json",
    ]
    assert {
        instance.requests[0].presentation_options.slide_level
        for instance in FakeConverter.instances
    } == {1}


def test_formats_accept_pptx_in_stable_order() -> None:
    assert local_conversion._formats("pptx, docx") == ("docx", "pptx")
    assert local_conversion._formats("PPTX") == ("pptx",)


@pytest.mark.parametrize(
    ("formats", "expected"),
    [
        ("pptx", {"note.png"}),
        ("docx,pptx", {"note.png", "shown.png"}),
    ],
)
def test_local_batch_packages_images_the_presentation_reads(
    local: Path, capsys, mocker, formats: str, expected: set[str]
) -> None:
    mocker.patch.object(
        LocalConversionSettings, "load", return_value=local_conversion_settings()
    )
    (local / "decks").mkdir()
    (local / "decks" / "note.png").write_bytes(b"\x89PNG note")
    (local / "decks" / "shown.png").write_bytes(b"\x89PNG shown")
    markdown = "---\nmarp: true\n---\n# Deck\n\n<!-- ![Note](note.png) -->\n"
    if "docx" in formats:
        markdown += "\n![Shown](shown.png)\n"
    (local / "decks" / "deck.md").write_text(markdown, encoding="utf-8")

    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "decks"),
        "--batch",
        "--local",
        "--to",
        formats,
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    (converter,) = FakeConverter.instances
    with zipfile.ZipFile(io.BytesIO(converter.requests[0].source)) as archive:
        assert set(archive.namelist()) == {"document.md", *expected}


def test_single_pptx_conversion_never_overwrites_its_template(
    local: Path, capsys
) -> None:
    (local / "doc.pptx").write_bytes(b"PK\x03\x04deck")
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--to",
        "pptx",
        "--template",
        str(local / "doc.pptx"),
        "-o",
        str(local),
        "--overwrite",
    )
    assert status == 1
    assert json.loads(err)["error"] == {
        "code": "output_input_conflict",
        "message": "A local output would overwrite the template.",
    }
    assert (local / "doc.pptx").read_bytes() == b"PK\x03\x04deck"
    assert FakeConverter.instances == []
