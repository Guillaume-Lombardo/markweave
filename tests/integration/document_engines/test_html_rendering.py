"""Qualify HTML translation through the real pinned document writers."""

import io
import os
import zipfile
from pathlib import Path, PurePosixPath
from time import perf_counter, thread_time

import pytest
from defusedxml.ElementTree import fromstring
from PIL import Image

from markweave.conversion import markdown_blockquote
from markweave.conversion.archive import (
    ApprovedDocument,
    ApprovedResource,
    ArchiveLimits,
    prepare_archive,
)
from markweave.conversion.errors import ConversionError, ConversionErrorDetail
from markweave.conversion.images import ImageLimits, normalize_image
from markweave.conversion.markdown_blockquote import (
    DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
    blockquote_limits,
)
from markweave.conversion.pandoc import PandocConfig, PandocDocxConverter
from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import validate_markdown
from markweave.presentations.models import PresentationOptions
from markweave.presentations.pandoc import PandocPptxConverter
from markweave.presentations.preparation import plan_presentation
from tests.blockquote_corpus import NESTED_QUOTATION
from tests.golden.html_policy import (
    HTML_POLICY_SOURCE,
    assert_html_docx,
    assert_html_pdf,
    assert_html_pptx,
    html_source_package,
)
from tests.integration.document_engines.test_libreoffice_pdf import (
    _converter,
    _reference_docx,
    _trace,
    _workspace,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_pandoc]

_IMAGE_LIMITS = ImageLimits(100_000, 256, 256, 65_536, 1_000, 64)


def _html_document() -> ApprovedDocument:
    return prepare_archive(
        html_source_package(Path()),
        ArchiveLimits(100_000, 10, 100_000, 200_000, 100, 100_000, 10),
        _IMAGE_LIMITS,
    )


def _service(workspace: Path) -> DocxConversionService:
    return DocxConversionService(
        PandocDocxConverter(PandocConfig("pandoc", 30.0, 2.0, workspace), os.environ)
    )


def test_html_docx_golden(tmp_path: Path) -> None:
    warnings: list[str] = []
    content = _service(tmp_path).convert_document(
        _html_document(), None, warnings=warnings
    )
    assert_html_docx(content)
    assert [warning.split()[0] for warning in warnings] == [
        "html_unwrapped",
        "html_literal",
    ]


def test_blockquote_budget_and_pandoc_conversion(tmp_path: Path, mocker) -> None:
    service = _service(tmp_path)
    source = "> > <strong>Quoted example</strong>\n>\n> A second paragraph.\n"
    started = perf_counter()
    clock = mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=[0] + [DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS] * 3,
    )
    with pytest.raises(ConversionError) as raised:
        service.convert(source, None)
    mocker.stop(clock)
    assert perf_counter() - started < 3
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert not list(tmp_path.iterdir())

    result = service.convert(source, None)
    with zipfile.ZipFile(io.BytesIO(result)) as docx:
        root = fromstring(docx.read("word/document.xml"))
    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    assert {node.text for node in root.iter(word + "t")} >= {
        "Quoted example",
        "A second paragraph.",
    }


def test_raised_blockquote_work_allowance_reaches_pandoc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    source = "> > <strong>Quoted example</strong>\n"
    # Calibrate the work allowance for an ordinary nested quotation.
    monkeypatch.setattr(markdown_blockquote, "_MAX_SCAN_FACTOR", 1)
    monkeypatch.setattr(markdown_blockquote, "_MIN_SCAN_BUDGET", 0)
    started = perf_counter()
    with pytest.raises(ConversionError) as raised:
        service.convert(source, None)
    assert perf_counter() - started < DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert not list(tmp_path.iterdir())

    with blockquote_limits(512, DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS):
        result = service.convert(source, None)
    with zipfile.ZipFile(io.BytesIO(result)) as docx:
        assert b"Quoted example" in docx.read("word/document.xml")


def test_blockquote_visit_settings_with_a_real_clock_and_pandoc(tmp_path: Path) -> None:
    service = _service(tmp_path)
    started = thread_time()
    with (
        blockquote_limits(16, DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS),
        pytest.raises(ConversionError) as raised,
    ):
        service.convert(NESTED_QUOTATION, None)
    assert thread_time() - started < DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert not list(tmp_path.iterdir())

    with blockquote_limits(512, 6):
        result = service.convert(NESTED_QUOTATION, None)
    with zipfile.ZipFile(io.BytesIO(result)) as docx:
        assert b"Private quotation" in docx.read("word/document.xml")


def test_html_pptx_golden(tmp_path: Path) -> None:
    plan = plan_presentation(_html_document(), PresentationOptions())
    assert not plan.explicit_breaks
    converter = PandocPptxConverter(
        PandocConfig("pandoc", 30.0, 2.0, tmp_path), os.environ
    )
    assert_html_pptx(
        DocxConversionService(converter).convert_document(plan.document, None)
    )
    assert tuple(
        warning.split()[0] for warning in plan.warnings if warning.startswith("html_")
    ) == (
        "html_unwrapped",
        "html_literal",
    )


def test_pptx_highlighting_continues_across_an_html_rule(tmp_path: Path) -> None:
    converter = PandocPptxConverter(
        PandocConfig("pandoc", 30.0, 2.0, tmp_path), os.environ
    )
    content = converter.convert(
        validate_markdown("## Example\n\n<mark>Start here<hr>Continue here</mark>."),
        None,
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("ppt/slides/slide1.xml"))
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    highlighted = {
        run.findtext(drawing + "t")
        for run in root.iter(drawing + "r")
        if run.find(f"{drawing}rPr/{drawing}highlight") is not None
    }
    assert {"Start here", "Continue here"} <= highlighted


@pytest.mark.parametrize(
    "source",
    [
        "> > 1. <details>\n> >   \t <summary>Deployment details</summary>\n> >    </details>",
        "-    <details>\n\t\t <summary>Deployment details</summary>\n     </details>",
        "-    <details>\n       <summary>Deployment details</summary>\n     </details>",
        "-    <details>\n       <!-- note --> <summary>Deployment details</summary>\n     </details>",
        "-    <details>\n       <!-- note\n       continued -->\n"
        "       <summary>Deployment details</summary>\n     </details>",
        "-    <details>\n       <div>\n\t\t <summary>Deployment details</summary>\n"
        "       </div>\n     </details>",
        "-    <details>\n       <!-- note\n\n       continued -->\n"
        "         <summary>Deployment details</summary>\n     </details>",
        "> -    <details>\n>        <!-- note\n>\n>        continued -->\n"
        ">          <summary>Deployment details</summary>\n>      </details>",
    ],
)
def test_html_summary_keeps_bold_format_inside_lists(
    tmp_path: Path, source: str
) -> None:
    docx = _service(tmp_path).convert(source, None)
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraph = next(
        paragraph
        for paragraph in root.iter(word + "p")
        if "".join(node.text or "" for node in paragraph.iter(word + "t")).strip()
        == "Deployment details"
    )
    assert paragraph.find(f"{word}pPr/{word}numPr") is not None
    run = next(
        run
        for run in paragraph.iter(word + "r")
        if run.findtext(word + "t") == "Deployment details"
    )
    assert run.find(f"{word}rPr/{word}b") is not None


@pytest.mark.parametrize(
    "source",
    [
        "> - Item\n>   <!-- note\n>\n>   continued --> <summary>Title</summary>\n"
        ">\n>       sample()",
        "> - <!-- note\n>\n>   continued --> <summary>Title</summary>\n"
        ">\n>       sample()",
        "> - Item\n>   <!-- note\n>\n>   - continued --> <summary>Title</summary>\n"
        ">\n>       sample()",
        "> - Item\n>   <!-- note\n>\n>   > continued --> <summary>Title</summary>\n"
        ">\n>       sample()",
    ],
)
def test_comment_closing_line_keeps_quoted_list_continuation(
    tmp_path: Path, source: str
) -> None:
    docx = _service(tmp_path).convert(source, None)
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    title = next(
        run for run in root.iter(word + "r") if run.findtext(word + "t") == "Title"
    )
    assert title.find(f"{word}rPr/{word}b") is not None
    assert any(node.text == "sample()" for node in root.iter(word + "t"))


@pytest.mark.requires_libreoffice
def test_html_pdf_golden(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    reference = _reference_docx()
    docx = _service(workspace).convert_document(_html_document(), reference)
    result = _converter(workspace).convert(docx, _trace(reference), lambda: False)
    assert_html_pdf(result.pdf)


def test_html_image_uses_the_same_approved_resource_as_markdown(tmp_path: Path) -> None:
    entrypoint = PurePosixPath("document.md")
    image_path = PurePosixPath("figure.png")
    limits = ImageLimits(100_000, 256, 256, 65_536, 1_000, 64)
    source_image = io.BytesIO()
    Image.new("RGB", (4, 3), "blue").save(source_image, format="PNG")
    image = normalize_image(image_path, source_image.getvalue(), limits)
    resources = (ApprovedResource(image_path, image),)
    service = _service(tmp_path)
    for source in (
        '<img src="figure.png" alt="Approved image" width="32" height="24">',
        "![Approved image](figure.png){width=32 height=24}",
        "`one`<span></span>``two`` ![Approved image](figure.png){width=32 height=24} "
        "```tail```\ncontinued",
        '`one`<span\nclass="hint"></span>``two`` ![Approved image](figure.png){width=32 height=24} '
        "```tail```\ncontinued",
    ):
        document = ApprovedDocument(source, entrypoint, resources, limits)
        content = service.convert_document(document, None)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            xml = archive.read("word/document.xml")
            assert b'cx="304800" cy="228600"' in xml
            assert b"Approved image" in xml
        rejected = ApprovedDocument(source, entrypoint, ())
        with pytest.raises(ConversionError, match="missing or unapproved"):
            service.convert_document(rejected, None)


@pytest.mark.parametrize("source", ["<script>sample</script>", "`sample`{=html}"])
def test_active_or_raw_input_is_rejected(tmp_path: Path, source: str) -> None:
    with pytest.raises(ConversionError, match="raw"):
        _service(tmp_path).convert(source, None)


def test_html_warnings_fail_strict_conversion(tmp_path: Path) -> None:
    with pytest.raises(ConversionError, match="html_unwrapped"):
        _service(tmp_path).convert(
            Path(HTML_POLICY_SOURCE).read_text(), None, strict=True
        )


def test_html_code_link_label_and_unclosed_comment_are_literal(tmp_path: Path) -> None:
    content = _service(tmp_path).convert(
        "<code>A *literal* [two](notes)  spaces <b> and <span></code>\n\n"
        '<a href="https://example.com">Open the [guide</a>\n\n'
        "<strong>Read [the guide]{#guide}</strong>\n\n"
        "<!-- unfinished",
        None,
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml")
        assert b"A *literal* [two](notes)  spaces &lt;b&gt; and &lt;span&gt;" in xml
        assert b"<w:hyperlink" in xml
        assert b"Open the [guide" in xml.split(b"<w:hyperlink", 1)[1]
        assert b"&lt;!-- unfinished" in xml
        assert b'w:name="guide"' in xml
        assert b">the guide</w:t>" in xml


def test_html_comment_removal_preserves_literal_comparison_in_docx(
    tmp_path: Path,
) -> None:
    warnings: list[str] = []
    content = _service(tmp_path).convert(
        "Limit <<!-- editor note -->threshold.", None, warnings=warnings
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert b"Limit &lt;threshold." in archive.read("word/document.xml")
    assert warnings == ["html_literal at 1:7: Tag-like text rendered literally."]


@pytest.mark.parametrize(
    "source",
    [
        "Compare $x<<!-- note -->2$.",
        "Compare $x<<!-- note -->y$.",
        "Compare $x<<!-- costs $5 -->y$.",
        "Compare $x<<!-- costs\n$5 -->y$.",
        "Compare $x<label$.",
        "Compare $x<total<!-- costs $5 -->$.",
        "Compare $x<y <!-- note -->$.",
        "Compare $<!-- note --> x<y$.",
        "$$\nx<index\n$$",
        "| Formula |\n| --- |\n| $x<<!-- note -->2$ |",
        "| Formula |\n| --- |\n| $x<<!-- note -->y$ |",
    ],
)
def test_html_comment_removal_preserves_math_comparison_in_docx(
    tmp_path: Path, source: str
) -> None:
    content = _service(tmp_path).convert(source, None, strict=True)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml")
        assert b"<m:oMath>" in xml
        assert b"<m:t>&lt;</m:t>" in xml
        assert b"markweave-html-structure" not in xml


def test_html_removal_preserves_display_math_contents(tmp_path: Path) -> None:
    content = _service(tmp_path).convert(
        "$$\nx\n<!-- note\nmore -->\n+y\n$$", None, strict=True
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    math = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
    equation = next(root.iter(math + "oMath"))
    assert "".join(node.text or "" for node in equation.iter(math + "t")) == "x+y"


@pytest.mark.parametrize(
    "source",
    ["> Compare $<!-- note -->\n> x<y$.", "> Compare $x<y\n> <!-- note -->$."],
)
def test_html_removal_preserves_quoted_math_contents(
    tmp_path: Path, source: str
) -> None:
    content = _service(tmp_path).convert(source, None, strict=True)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    math = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
    equation = next(root.iter(math + "oMath"))
    assert "".join(node.text or "" for node in equation.iter(math + "t")) == "x<y"


@pytest.mark.parametrize(
    "source",
    ["-   <!-- note -->  **Chart**", '-   <span\n title="note">  **Chart**</span>'],
)
def test_html_removal_preserves_list_item_content_in_docx(
    tmp_path: Path, source: str
) -> None:
    content = _service(tmp_path).convert(source, None)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    run = next(
        run for run in root.iter(word + "r") if run.findtext(word + "t") == "Chart"
    )
    assert run.find(f"{word}rPr/{word}b") is not None


def test_html_code_does_not_warn_for_literal_inner_tags_in_strict_mode(
    tmp_path: Path,
) -> None:
    assert _service(tmp_path).convert(
        "<code>Sample <span> syntax</code>", None, strict=True
    )


@pytest.mark.parametrize(
    ("source", "equation"),
    [
        ("Compare $a<c+ <!-- note -->onx$.", "a<c+onx"),
        ("Compare $$a<<!-- note -->b $$.", "a<b"),
        ("> Compare $$a<<!-- note -->b\n> $$.", "a<b"),
        ("Compare $x<input+1$.", "x<input+1"),
    ],
)
def test_math_comparisons_render_without_escaping(
    tmp_path: Path, source: str, equation: str
) -> None:
    warnings: list[str] = []
    content = _service(tmp_path).convert(source, None, strict=True, warnings=warnings)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    math = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
    assert [
        "".join(node.text or "" for node in found.iter(math + "t"))
        for found in root.iter(math + "oMath")
    ] == [equation]
    assert not warnings


def test_html_link_continued_on_a_blockquote_line_renders(tmp_path: Path) -> None:
    content = _service(tmp_path).convert(
        '> > Read <a href="https://example.com/quoted"\n'
        '> > title="Quoted guide">the quoted\n> > guide</a>.',
        None,
        strict=True,
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml")
        relationships = archive.read("word/_rels/document.xml.rels")
    assert b"<w:hyperlink" in xml
    assert b"https://example.com/quoted" in relationships
    assert b"title=" not in xml


@pytest.mark.parametrize(
    "source",
    [
        '> <img src="figure.png"\n> onerror="sample">',
        '> <a\n> href="javascript:sample">link</a>',
        "$a<c+ <img src=x onerror=sample>$",
    ],
)
def test_unsafe_quoted_or_math_markup_is_rejected(tmp_path: Path, source: str) -> None:
    with pytest.raises(ConversionError, match="html_active_attribute"):
        _service(tmp_path).convert(source, None)
