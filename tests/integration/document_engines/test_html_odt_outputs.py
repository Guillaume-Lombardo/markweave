"""Real-engine coverage for self-contained HTML and LibreOffice ODT outputs."""

from __future__ import annotations

import base64
import io
import json
import os
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.html_output import (
    HTML_ATTRIBUTES_WARNING,
    PandocHtmlConverter,
)
from markweave.conversion.mermaid import MermaidPreprocessingConverter
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import ApprovedMarkdown
from tests.golden.html_odt import (
    assert_self_contained_html,
    odt_heading_colors,
    odt_image_targets,
    odt_parts,
    odt_table_of_contents_entries,
    odt_text,
)
from tests.integration.document_engines.test_libreoffice_pdf import (
    _converter,
    _workspace,
)
from tests.integration.document_engines.test_local_conversion_cli import (
    _environment,
    _run,
)
from tests.integration.document_engines.test_mermaid_cli import (
    IMAGE_LIMITS,
    MERMAID_LIMITS,
    _renderer,
)

pytestmark = pytest.mark.integration

TEMPLATE = base64.b64decode(
    Path("examples/quickstart-template.docx.base64").read_bytes()
)
# The quickstart template colors its headings; ODT must keep that template style.
TEMPLATE_HEADING_COLOR = "#0f4761"
MARKDOWN = """# Overview

Intro with a [link](https://example.com/docs) and a note.[^1]

[Styled]{.note onclick="alert(1)" style="color: red" data-ok="yes"}

## Details

- [x] Done item

| A | B |
|---|---|
| 1 | 2 |

[^1]: Footnote text.
"""


def _html_converter(workspace: Path, limit: int = 5_000_000) -> PandocHtmlConverter:
    return PandocHtmlConverter(
        PandocConfig("pandoc", 30.0, 2.0, workspace),
        os.environ,
        max_output_bytes=limit,
    )


def _png() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (8, 8), (12, 34, 56)).save(output, format="PNG")
    return output.getvalue()


@pytest.mark.requires_pandoc
def test_real_pandoc_html_is_self_contained_and_neutralizes_attributes(
    tmp_path: Path,
) -> None:
    warnings: list[str] = []
    content = _html_converter(_workspace(tmp_path)).convert(
        ApprovedMarkdown(MARKDOWN, document_options=DocumentOptions(True, 2, True)),
        None,
        warnings=warnings,
    )

    inventory = assert_self_contained_html(content)
    html = content.decode("utf-8")
    assert warnings == [HTML_ATTRIBUTES_WARNING]
    assert "onclick" not in html
    assert "color: red" not in html
    assert 'data-ok="yes"' not in html
    assert '<nav id="TOC"' in html
    assert '<a href="https://example.com/docs">link</a>' in html
    assert {"table", "section", "nav"} <= inventory.tags
    text = " ".join(" ".join(inventory.text).split())
    assert "1 Overview" in text
    assert "Footnote text." in text


@pytest.mark.requires_pandoc
def test_real_pandoc_html_enforces_the_output_limit(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    with pytest.raises(ConversionError) as captured:
        _html_converter(workspace, 512).convert(ApprovedMarkdown(MARKDOWN), None)
    assert captured.value.code is ConversionErrorCode.HTML_LIMIT_EXCEEDED
    assert list(workspace.iterdir()) == []


@pytest.mark.requires_pandoc
@pytest.mark.requires_mermaid
def test_real_mermaid_diagram_is_embedded_as_a_data_image(tmp_path: Path) -> None:
    # Like the Mermaid adapter tests, keep the default system temporary root: the
    # sandboxed Chromium renderer cannot traverse pytest's owner-only directories.
    converter = MermaidPreprocessingConverter(
        _html_converter(_workspace(tmp_path)),
        _renderer(),
        MERMAID_LIMITS,
        IMAGE_LIMITS,
    )
    content = DocxConversionService(converter).convert(
        "# Diagram\n\n```mermaid\nflowchart LR\n  A --> B\n```\n", None
    )

    inventory = assert_self_contained_html(content)
    assert len(inventory.image_sources) == 1
    assert inventory.image_sources[0].startswith("data:image/png;base64,")


@pytest.mark.requires_pandoc
@pytest.mark.requires_libreoffice
def test_real_libreoffice_odt_keeps_template_styles_and_populates_indexes(
    tmp_path: Path,
) -> None:
    workspace = _workspace(tmp_path)
    options = DocumentOptions(True, 2, False)
    docx = PandocDocxConverter(
        PandocConfig("pandoc", 30.0, 2.0, workspace), os.environ
    ).convert(ApprovedMarkdown(MARKDOWN, document_options=options), TEMPLATE)

    content = _converter(workspace).convert_odt(docx, populate_indexes=True)

    parts = odt_parts(content)
    text = odt_text(parts)
    assert "Intro with a link" in text
    assert "Footnote text." in text
    assert odt_heading_colors(parts).get("Heading_20_1") == TEMPLATE_HEADING_COLOR
    entries = odt_table_of_contents_entries(parts)
    assert any(entry.startswith("Overview") for entry in entries)
    assert any(entry.startswith("Details") for entry in entries)
    assert list(workspace.iterdir()) == []


@pytest.mark.requires_pandoc
@pytest.mark.requires_libreoffice
def test_real_local_html_and_odt_outputs_embed_archive_images(
    tmp_path: Path,
) -> None:
    package = tmp_path / "bundle.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("document.md", "# Packaged\n\n![Pixel](assets/pixel.png)\n")
        archive.writestr("assets/pixel.png", _png())
    output = tmp_path / "out"
    output.mkdir()

    completed = _run(
        _environment(tmp_path),
        "convert",
        str(package),
        "--local",
        "--to",
        "html,odt",
        "--require-pinned",
        "-o",
        str(output),
    )

    assert completed.returncode == 0, completed.stderr
    assert sorted(path.name for path in output.iterdir()) == [
        "bundle.html",
        "bundle.odt",
        "bundle.traceability.json",
    ]
    inventory = assert_self_contained_html((output / "bundle.html").read_bytes())
    assert len(inventory.image_sources) == 1
    parts = odt_parts((output / "bundle.odt").read_bytes())
    targets = odt_image_targets(parts)
    assert len(targets) == 1
    assert targets[0].startswith("Pictures/")
    manifest = json.loads((output / "bundle.traceability.json").read_bytes())
    assert [item["format"] for item in manifest["outputs"]] == ["html", "odt"]
    assert [engine["name"] for engine in manifest["engines"]] == [
        "pandoc",
        "libreoffice",
    ]
    assert list((tmp_path / "engine-workspace").iterdir()) == []
