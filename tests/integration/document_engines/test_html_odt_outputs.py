"""Real-engine coverage for self-contained HTML and LibreOffice ODT outputs."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import zipfile
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest
from PIL import Image
from pytest_mock import MockerFixture

from markweave.conversion import libreoffice
from markweave.conversion.archive import ApprovedResource
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.html_output import (
    HTML_ATTRIBUTES_WARNING,
    PandocHtmlConverter,
    validate_html_output,
)
from markweave.conversion.images import normalize_image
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
from tests.golden.html_policy import UNFINISHED_ACTIVE_TEXT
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
def test_unfinished_active_html_renders_as_text_in_body_and_title(
    tmp_path: Path,
) -> None:
    title = " / ".join(UNFINISHED_ACTIVE_TEXT)
    body = "\n\n".join(UNFINISHED_ACTIVE_TEXT)
    warnings: list[str] = []
    content = DocxConversionService(_html_converter(_workspace(tmp_path))).convert(
        f"---\ntitle: '{title}'\n---\n\n{body}\n\n`<script>`\n",
        None,
        warnings=warnings,
    )

    validate_html_output(content)
    inventory = assert_self_contained_html(content)
    escaped = [
        fragment.replace("<", "&lt;").encode() for fragment in UNFINISHED_ACTIVE_TEXT
    ]
    assert b"<title>" + b" / ".join(escaped) + b"</title>" in content
    assert all(b"<p>" + fragment + b"</p>" in content for fragment in escaped)
    assert b"<code>&lt;script&gt;</code>" in content
    assert "script" not in inventory.tags
    assert len(warnings) == 1 and warnings[0].startswith("html_literal")


@pytest.mark.requires_libreoffice
@pytest.mark.requires_pandoc
def test_unfinished_active_html_renders_as_text_in_odt(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    docx = DocxConversionService(
        PandocDocxConverter(PandocConfig("pandoc", 30.0, 2.0, workspace), os.environ)
    ).convert("\n\n".join(UNFINISHED_ACTIVE_TEXT), None)
    text = odt_text(odt_parts(_converter(workspace).convert_odt(docx)))

    assert all(fragment in text for fragment in UNFINISHED_ACTIVE_TEXT)


@pytest.mark.requires_pandoc
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("lang", 'en" data-test="x'),
        ("lang", 'en" unsupported="x'),
        ("lang", "en--US"),
        ("lang", "englangxx"),
        ("lang", "en-examplexx"),
        ("dir", 'ltr" tabindex="1'),
        ("dir", "left"),
        ("idprefix", 'doc" data-test="x'),
        ("idprefix", "doc-"),
    ],
)
def test_real_pandoc_html_drops_unsafe_template_metadata(
    tmp_path: Path, key: str, value: str
) -> None:
    markdown = f"---\n{key}: '{value}'\n---\n\n# Overview\n"
    warnings: list[str] = []
    content = _html_converter(_workspace(tmp_path)).convert(
        ApprovedMarkdown(markdown, document_options=DocumentOptions(True, 2, False)),
        None,
        warnings=warnings,
    )

    assert_self_contained_html(content)
    root_tag = re.search(rb"<html[^>]*>", content)
    assert root_tag is not None
    assert root_tag[0] in {b"<html>", b'<html lang="en">'}
    assert b'<nav id="TOC" role="doc-toc">' in content
    assert b'href="#overview"' in content
    assert b'id="overview"' in content
    assert b"data-test" not in content
    assert warnings == [HTML_ATTRIBUTES_WARNING]


@pytest.mark.requires_pandoc
def test_real_pandoc_html_preserves_safe_language_direction_and_dimensions(
    tmp_path: Path,
) -> None:
    path = PurePosixPath("pixel.png")
    source = ApprovedMarkdown(
        "---\nlang: zh-Hant-TW\ndir: RtL\n---\n\n"
        "# Overview {lang=en-US dir=ltr}\n\n"
        "[Bonjour]{lang=fr dir=auto} [Hello]{lang=9en dir=up}\n\n"
        "![Pixel](pixel.png){width=1inch height=2in}\n",
        resources=(
            ApprovedResource(path, normalize_image(path, _png(), IMAGE_LIMITS)),
        ),
        image_limits=IMAGE_LIMITS,
    )
    warnings: list[str] = []
    converter = _html_converter(_workspace(tmp_path))

    content = converter.convert(source, None, warnings=warnings)

    assert_self_contained_html(content)
    assert b'<html lang="zh-Hant-TW" dir="RtL">' in content
    assert re.search(rb'<h1[^>]*lang="en-US"[^>]*>Overview</h1>', content)
    assert re.search(rb'<h1[^>]*dir="ltr"[^>]*>Overview</h1>', content)
    assert b'<span lang="fr" dir="auto">Bonjour</span>' in content or (
        b'<span dir="auto" lang="fr">Bonjour</span>' in content
    )
    assert b'lang="9en"' not in content
    assert b'dir="up"' not in content
    assert b'style="width:1in;height:2in"' in content
    assert warnings == [HTML_ATTRIBUTES_WARNING]

    warnings.clear()
    clean_source = replace(
        source, text=source.text.replace(" [Hello]{lang=9en dir=up}", "")
    )
    converter.convert(clean_source, None, warnings=warnings)
    assert warnings == []


@pytest.mark.requires_pandoc
def test_real_pandoc_html_ignores_highlighting_css_metadata(tmp_path: Path) -> None:
    markdown = (
        "---\nhighlighting-css: \"p { background: image-set('https://x.test/a.png' 1x) }\"\n"
        "---\n\n# Code\n\n```python\nprint(1)\n```\n"
    )
    warnings: list[str] = []
    content = _html_converter(_workspace(tmp_path)).convert(
        ApprovedMarkdown(markdown), None, warnings=warnings
    )

    assert_self_contained_html(content)
    assert b"x.test" not in content
    assert b"image-set" not in content
    assert warnings == [HTML_ATTRIBUTES_WARNING]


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
def test_real_libreoffice_odt_accepts_embedded_equations(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    docx = PandocDocxConverter(
        PandocConfig("pandoc", 30.0, 2.0, workspace), os.environ
    ).convert(ApprovedMarkdown("An inline equation $x^2$.\n\n$$y = x^2$$\n"), None)

    parts = odt_parts(_converter(workspace).convert_odt(docx))

    equations = [
        xml
        for name, xml in parts.items()
        if name.startswith("Object ") and name.endswith("/content.xml")
    ]
    assert len(equations) == 2
    assert all(b"http://www.w3.org/1998/Math/MathML" in xml for xml in equations)
    assert "manifest.rdf" in parts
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


_SVG_BLIP = (
    '<a:blip r:embed="{target}"><a:extLst>'
    '<a:ext uri="{{96DAC541-7B7A-43D3-8B79-37D633B846F1}}">'
    '<asvg:svgBlip xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main"'
    ' r:embed="rIdMarkweaveSvg"/></a:ext></a:extLst></a:blip>'
)
_ACTIVE_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
    b'<script>alert(1)</script><image href="https://x.test/a.png" width="8" '
    b'height="8"/><rect width="8" height="8" fill="red"/></svg>'
)


def _add_blip(document: str) -> tuple[str, int]:
    return re.subn(
        r'<a:blip r:embed="([^"]+)"\s*/>',
        lambda match: _SVG_BLIP.format(target=match.group(1)),
        document,
    )


def _add_relationship(relationships: str) -> tuple[str, int]:
    return re.subn(
        "</Relationships>",
        '<Relationship Id="rIdMarkweaveSvg" Type="http://schemas.openxmlformats.'
        'org/officeDocument/2006/relationships/image" Target="media/active.svg"/>'
        "</Relationships>",
        relationships,
    )


def _add_content_type(types: str) -> tuple[str, int]:
    return re.subn(
        "</Types>",
        '<Default Extension="svg" ContentType="image/svg+xml"/></Types>',
        types,
    )


_SVG_BLIP_EDITS = {
    "word/document.xml": _add_blip,
    "word/_rels/document.xml.rels": _add_relationship,
    "[Content_Types].xml": _add_content_type,
}


def _docx_with_svg_blip(tmp_path: Path) -> bytes:
    """Return a Pandoc DOCX whose PNG picture also carries a Word SVG blip."""

    path = PurePosixPath("pixel.png")
    docx = PandocDocxConverter(
        PandocConfig("pandoc", 30.0, 2.0, _workspace(tmp_path / "docx")), os.environ
    ).convert(
        ApprovedMarkdown(
            "# Picture\n\n![Pixel](pixel.png)\n",
            resources=(
                ApprovedResource(path, normalize_image(path, _png(), IMAGE_LIMITS)),
            ),
            image_limits=IMAGE_LIMITS,
        ),
        None,
    )
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(docx)) as source,
        zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for member in source.infolist():
            content = source.read(member)
            if member.filename in _SVG_BLIP_EDITS:
                text, count = _SVG_BLIP_EDITS[member.filename](content.decode("utf-8"))
                assert count == 1
                content = text.encode("utf-8")
            target.writestr(member, content)
        target.writestr("word/media/active.svg", _ACTIVE_SVG)
    return output.getvalue()


@pytest.mark.requires_pandoc
@pytest.mark.requires_libreoffice
@pytest.mark.parametrize("quote", ['"', "'"])
def test_real_libreoffice_odt_drops_word_svg_blips(
    mocker: MockerFixture, tmp_path: Path, quote: str
) -> None:
    workspace = _workspace(tmp_path)
    mocker.patch(
        f"{__name__}._SVG_BLIP",
        _SVG_BLIP.replace(
            'uri="{{96DAC541-7B7A-43D3-8B79-37D633B846F1}}"',
            f"uri={quote}{{{{96DAC541-7B7A-43D3-8B79-37D633B846F1}}}}{quote}",
        ),
    )
    warnings: list[str] = []

    content = _converter(workspace).convert_odt(
        _docx_with_svg_blip(tmp_path), warnings=warnings
    )

    assert warnings == [libreoffice.ODT_SVG_FALLBACK_WARNING]

    parts = odt_parts(content)
    # ODF uses svg:-prefixed attributes and elements; only an SVG document is active.
    assert not any(re.search(rb"<svg[\s>]", part, re.I) for part in parts.values())
    assert b"x.test" not in b"".join(parts.values())
    targets = odt_image_targets(parts)
    assert len(targets) == 1
    assert parts[targets[0]].startswith(b"\x89PNG")
    assert list(workspace.iterdir()) == []


@pytest.mark.requires_pandoc
@pytest.mark.requires_libreoffice
def test_real_odt_validation_rejects_an_exported_svg(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    mocker.patch.object(
        libreoffice, "_without_svg_blips", side_effect=lambda docx: docx
    )
    workspace = _workspace(tmp_path)

    with pytest.raises(ConversionError) as captured:
        _converter(workspace).convert_odt(_docx_with_svg_blip(tmp_path))

    assert captured.value.code is ConversionErrorCode.INVALID_ODT
    assert list(workspace.iterdir()) == []
