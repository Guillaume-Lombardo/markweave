"""Real-engine coverage of ``markweave convert --local --to pptx`` (D22).

The installed console executable runs the real isolation launcher, version probes,
the service's presentation planning, Mermaid rendering, and the Pandoc PPTX writer.
"""

from __future__ import annotations

import io
import json
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest

from tests.integration.document_engines.test_local_conversion_cli import (
    TEMPLATE,
    _environment,
    _error,
    _fake_engine,
    _inputs,
    _run,
)

pytestmark = pytest.mark.integration

DRAWING = "http://schemas.openxmlformats.org/drawingml/2006/main"
MARP_DECK = (
    "---\nmarp: true\npaginate: true\n---\n# First slide\n\nVisible text\n\n"
    "<!-- Speaker note -->\n\n---\n\n# Second slide\n\n- Bullet\n"
)
_PANDOC = {
    "actual_version": "3.10.2",
    "approved_version": "3.10.2",
    "name": "pandoc",
    "status": "pinned",
}


def _texts(archive: zipfile.ZipFile, part: str) -> list[str | None]:
    root = ElementTree.fromstring(archive.read(part))  # noqa: S314 - generated output
    return [node.text for node in root.iter(f"{{{DRAWING}}}t")]


def _default_reference() -> bytes:
    return subprocess.run(
        ["pandoc", "--print-default-data-file=reference.pptx"],
        check=True,
        capture_output=True,
    ).stdout


def _rewrite(package: bytes, member: str, old: bytes, new: bytes) -> bytes:
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(package)) as source,
        zipfile.ZipFile(output, "w") as target,
    ):
        for info in source.infolist():
            content = source.read(info)
            if info.filename.startswith(member):
                content = content.replace(old, new)
            target.writestr(info, content)
    return output.getvalue()


@pytest.mark.requires_pandoc
def test_real_pandoc_local_pptx_keeps_marp_slides_notes_and_pins(
    tmp_path: Path,
) -> None:
    source, output = _inputs(tmp_path, MARP_DECK)

    completed = _run(
        _environment(tmp_path),
        "convert",
        str(source),
        "--local",
        "--to",
        "pptx",
        "--require-pinned",
        "-o",
        str(output),
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["engines"] == [_PANDOC]
    assert result["outputs"] == [
        {
            "bytes": (output / "document.pptx").stat().st_size,
            "file": "document.pptx",
            "format": "pptx",
        }
    ]
    assert result["warnings"][0] == (
        "[presentation_metadata at 3:1] Unsupported metadata or styling is not "
        "applied; the PowerPoint template controls appearance."
    )
    assert sorted(path.name for path in output.iterdir()) == [
        "document.pptx",
        "document.traceability.json",
    ]
    with zipfile.ZipFile(output / "document.pptx") as archive:
        assert "Visible text" in _texts(archive, "ppt/slides/slide1.xml")
        assert "Bullet" in _texts(archive, "ppt/slides/slide2.xml")
        assert "Speaker note" in _texts(archive, "ppt/notesSlides/notesSlide1.xml")
        assert "Speaker note" not in _texts(archive, "ppt/slides/slide1.xml")
    manifest = json.loads((output / "document.traceability.json").read_bytes())
    assert manifest["engines"] == [_PANDOC]
    assert manifest["engines_pinned"] is True
    assert manifest["require_pinned"] is True
    assert manifest["presentation"] == {
        "dialect": "marp",
        "explicit_breaks": True,
        "slide_level": 2,
    }
    assert manifest["template"] == {"mode": "pandoc-default"}
    assert [item["format"] for item in manifest["outputs"]] == ["pptx"]
    assert str(tmp_path) not in json.dumps(manifest)
    assert list((tmp_path / "engine-workspace").iterdir()) == []


@pytest.mark.requires_pandoc
def test_real_pandoc_local_pptx_applies_a_validated_powerpoint_template(
    tmp_path: Path,
) -> None:
    source, output = _inputs(tmp_path, "# Deck\n\n## Styled\n\nEditable\n")
    reference = _rewrite(
        _default_reference(), "ppt/theme/theme1.xml", b'val="4F81BD"', b'val="13579B"'
    )
    template = tmp_path / "brand.pptx"
    template.write_bytes(reference)

    completed = _run(
        _environment(tmp_path),
        "convert",
        str(source),
        "--local",
        "--to",
        "pptx",
        "--slide-level",
        "2",
        "--template",
        str(template),
        "-o",
        str(output),
    )

    assert completed.returncode == 0, completed.stderr
    with zipfile.ZipFile(output / "document.pptx") as archive:
        assert b'val="13579B"' in archive.read("ppt/theme/theme1.xml")
    manifest = json.loads((output / "document.traceability.json").read_bytes())
    assert manifest["template"]["kind"] == "pptx"
    assert manifest["template"]["mode"] == "local-file"


@pytest.mark.requires_pandoc
def test_real_pandoc_local_pptx_refuses_invalid_and_word_templates(
    tmp_path: Path,
) -> None:
    source, output = _inputs(tmp_path, "# Deck\n")
    incomplete = tmp_path / "incomplete.pptx"
    incomplete.write_bytes(
        _rewrite(
            _default_reference(),
            "ppt/slideLayouts/",
            b'name="Title Slide"',
            b'name="Unrecognized"',
        )
    )
    word = tmp_path / "word.docx"
    word.write_bytes(TEMPLATE)
    environment = _environment(tmp_path)
    command = ("convert", str(source), "--local", "--to", "pptx", "-o", str(output))

    error = _error(_run(environment, *command, "--template", str(incomplete)))
    assert error["code"] == "template_required_styles"
    assert "Title Slide" in error["message"]
    error = _error(_run(environment, *command, "--template", str(word)))
    assert error["code"] == "template_type_invalid"
    assert error["message"].startswith("A Word (.docx) template cannot style PPTX")
    assert list(output.iterdir()) == []


def test_local_pptx_reports_external_template_relationship_before_publication(
    tmp_path: Path,
) -> None:
    source, output = _inputs(tmp_path, "# Deck\n")
    reference = Path("toolchain/anydoc/corpus/pptx/pres.pptx").read_bytes()
    template = tmp_path / "linked.pptx"
    template.write_bytes(
        _rewrite(
            reference,
            "ppt/_rels/presentation.xml.rels",
            b"</Relationships>",
            b'<Relationship Id="linked" TargetMode="External" '
            b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            b'Target="https://example.test/image.png"/></Relationships>',
        )
    )

    error = _error(
        _run(
            _environment(tmp_path),
            "convert",
            str(source),
            "--local",
            "--to",
            "pptx",
            "--template",
            str(template),
            "-o",
            str(output),
        )
    )

    assert error["code"] == "template_external_relationship"
    assert error["message"] == "Template contains an external relationship."
    assert list(output.iterdir()) == []


@pytest.mark.requires_pandoc
@pytest.mark.parametrize(
    ("markdown", "message"),
    [
        (
            "# Deck\n\n<script>alert(1)</script>\n",
            "Markdown input contains raw HTML. [html_active_markup at 3:1]",
        ),
        ("# Deck\n\n![Local](missing.png)\n", "missing.png"),
    ],
)
def test_real_pandoc_local_pptx_rejects_invalid_input_before_publication(
    tmp_path: Path, markdown: str, message: str
) -> None:
    source, output = _inputs(tmp_path, markdown)
    error = _error(
        _run(
            _environment(tmp_path),
            "convert",
            str(source),
            "--local",
            "--to",
            "pptx",
            "-o",
            str(output),
        )
    )
    assert error["code"] == "validation"
    assert message in error["message"]
    assert list(output.iterdir()) == []


@pytest.mark.requires_pandoc
def test_real_pandoc_local_pptx_enforces_archive_limits(tmp_path: Path) -> None:
    package = tmp_path / "deck.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("document.md", "# Deck\n")
        for index in range(3):
            archive.writestr(f"notes-{index}.txt", "extra")
    output = tmp_path / "out"
    output.mkdir()
    completed = _run(
        _environment(tmp_path, MARKWEAVE_CONVERSION_MAX_FILES="2"),
        "convert",
        str(package),
        "--local",
        "--to",
        "pptx",
        "-o",
        str(output),
    )
    assert completed.returncode == 1, completed.stdout
    assert json.loads(completed.stderr)["error"]["code"] in {
        "conversion_size_limit_exceeded",
        "validation",
    }
    assert list(output.iterdir()) == []


@pytest.mark.requires_pandoc
def test_real_pandoc_local_pptx_with_documents_and_batch(tmp_path: Path) -> None:
    root = tmp_path / "decks"
    root.mkdir()
    (root / "first.md").write_text("## First\n\nOne\n", encoding="utf-8")
    (root / "second.md").write_text("## Second\n\nTwo\n", encoding="utf-8")
    output = tmp_path / "out"
    output.mkdir()

    completed = _run(
        _environment(tmp_path),
        "convert",
        str(root),
        "--local",
        "--batch",
        "--to",
        "docx,pptx",
        "-o",
        str(output),
    )

    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert (report["succeeded"], report["failed"]) == (2, 0)
    assert sorted(path.name for path in output.iterdir()) == [
        "first.docx",
        "first.pptx",
        "first.traceability.json",
        "second.docx",
        "second.pptx",
        "second.traceability.json",
    ]
    with zipfile.ZipFile(output / "second.pptx") as archive:
        assert "Two" in _texts(archive, "ppt/slides/slide1.xml")
    manifest = json.loads((output / "first.traceability.json").read_bytes())
    assert [item["format"] for item in manifest["outputs"]] == ["docx", "pptx"]


def test_local_pptx_require_pinned_refuses_a_different_pandoc(tmp_path: Path) -> None:
    pandoc = _fake_engine(
        tmp_path,
        "old-pandoc",
        'if [ "$1" = --version ]; then echo "pandoc 3.1.0"; exit 0; fi\nexit 9',
    )
    source, output = _inputs(tmp_path, "# Deck\n")
    error = _error(
        _run(
            _environment(tmp_path, MARKWEAVE_TEMPLATE_PANDOC_EXECUTABLE=str(pandoc)),
            "convert",
            str(source),
            "--local",
            "--to",
            "pptx",
            "--require-pinned",
            "-o",
            str(output),
        )
    )
    assert error["code"] == "engine_version_unpinned"
    assert "3.1.0" in error["message"]
    assert list(output.iterdir()) == []


@pytest.mark.requires_mermaid
def test_real_mermaid_local_pptx_embeds_diagrams_and_enforces_their_limit(
    tmp_path: Path,
) -> None:
    diagram = "```mermaid\nflowchart LR\n  A --> B\n```\n"
    source, output = _inputs(tmp_path, f"# Diagram\n\n{diagram}")
    command = ("convert", str(source), "--local", "--to", "pptx", "-o", str(output))
    # Keep the system temporary root: sandboxed Chromium cannot traverse pytest's
    # owner-only directories.
    completed = _run(_environment(tmp_path, private_workspace=False), *command)

    assert completed.returncode == 0, completed.stderr
    with zipfile.ZipFile(output / "document.pptx") as archive:
        assert any(name.startswith("ppt/media/") for name in archive.namelist())
    manifest = json.loads((output / "document.traceability.json").read_bytes())
    engines = {engine["name"]: engine for engine in manifest["engines"]}
    assert set(engines) == {"pandoc", "mermaid-cli", "chromium"}
    assert all(engine["actual_version"] for engine in engines.values())

    source.write_text(f"# Diagrams\n\n{diagram}\n{diagram}", encoding="utf-8")
    error = _error(
        _run(
            _environment(
                tmp_path, private_workspace=False, MARKWEAVE_CONVERSION_MAX_DIAGRAMS="1"
            ),
            *command,
            "--overwrite",
        )
    )
    assert error["code"] == "validation"
    assert "Mermaid limits" in error["message"]
