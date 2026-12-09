"""Qualify HTML translation through the real pinned document writers."""

import io
import os
import re
import subprocess
import zipfile
from pathlib import Path, PurePosixPath
from time import perf_counter, thread_time

import ijson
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
from markweave.conversion.validation import (
    PANDOC_READER,
    ApprovedMarkdown,
    validate_markdown,
    validate_pandoc_ast,
)
from markweave.presentations.models import PresentationDialect, PresentationOptions
from markweave.presentations.pandoc import PandocPptxConverter
from markweave.presentations.preparation import plan_presentation
from tests.blockquote_corpus import alternating_fence_quotes
from tests.golden.html_block_boundaries import (
    BOUNDARY_CASES,
    LAZY_CONTINUATIONS,
    BoundaryCase,
    assert_boundary_docx,
)
from tests.golden.html_policy import (
    HTML_POLICY_SOURCE,
    UNFINISHED_ACTIVE_TEXT,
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
from tests.markdown_image_references import LIST_MARKER_DIVERGENCES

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


def _boundary_ast(source: str) -> bytes:
    return subprocess.run(
        ["pandoc", "+RTS", "-M200m", "-RTS", "--from", PANDOC_READER, "--to", "json"],
        input=source.encode(),
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case.name)
def test_block_boundary_corpus_has_no_raw_nodes_and_renders_in_word(
    tmp_path: Path, case: BoundaryCase
) -> None:
    source = case.source()
    before = _boundary_ast(source)
    for node in {case.pandoc, case.raw_node}:
        assert f'"{node}"'.encode() in before
    with pytest.raises(ConversionError, match="raw HTML"):
        validate_pandoc_ast(
            ijson.basic_parse(io.BytesIO(before)), ApprovedMarkdown("x")
        )

    approved = validate_markdown(source)
    after = _boundary_ast(approved.text)
    assert b'"RawBlock"' not in after
    assert b'"RawInline"' not in after
    validate_pandoc_ast(ijson.basic_parse(io.BytesIO(after)), approved)

    warnings: list[str] = []
    docx = _service(tmp_path).convert(source, None, warnings=warnings)
    assert_boundary_docx(docx, (case,))
    if case.plain:
        _, line, column = case.unsafe_source()
        assert warnings == [
            f"html_literal at {line}:{column}: Tag-like text rendered literally."
        ]


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda case: case.name)
def test_block_boundary_corpus_rejects_complete_active_tags(
    tmp_path: Path, case: BoundaryCase
) -> None:
    source, line, column = case.unsafe_source()
    with pytest.raises(
        ConversionError, match=rf"html_active_attribute at {line}:{column}"
    ):
        _service(tmp_path).convert(source, None)


@pytest.mark.parametrize(("source", "expected"), LAZY_CONTINUATIONS)
def test_lazy_continuations_reach_pandoc_without_raw_nodes(
    source: str, expected: str
) -> None:
    # Unsanitized, the reader keeps raw HTML that the AST guard would refuse.
    assert re.search(rb'"t":"Raw(?:Inline|Block)"', _boundary_ast(source))
    approved = validate_markdown(source)
    assert approved.text == expected
    after = _boundary_ast(approved.text)
    assert b'"RawBlock"' not in after
    assert b'"RawInline"' not in after
    validate_pandoc_ast(ijson.basic_parse(io.BytesIO(after)), approved)


# Known residual (T231): the lazy-line guard measures from the parent of the
# innermost list, but CommonMark measures from the last container the line
# reaches. Under a list nested in an item whose content starts at column 5 or
# more, a line indented from 4 columns up to that column reaches neither item,
# so markdown-it starts a quote that Pandoc reads as lazy paragraph text. The
# sanitizer then reads the HTML as indented code. These documents must fail
# closed at the AST guard; a fix would let them convert instead.
WIDE_ITEM_LAZY_LINES = (
    "10.  x\n     - y\n\t> <b>z</b>\n",
    "-    x\n     - y\n    > <b>z</b>\n",
    "1.   x\n     - y\n    > <img src=x onerror=y>\n",
    "10.  x\n     - y\n\t> <img src=x onerror=y>\n",
)


@pytest.mark.parametrize("source", WIDE_ITEM_LAZY_LINES)
def test_lazy_lines_under_wide_nested_items_fail_closed(
    tmp_path: Path, source: str
) -> None:
    assert re.search(rb'"t":"Raw(?:Inline|Block)"', _boundary_ast(source))
    with pytest.raises(ConversionError, match=r"^Markdown input contains raw HTML\.$"):
        _service(tmp_path).convert(source, None, warnings=[])


@pytest.mark.parametrize(
    ("character", "side"),
    sorted(LIST_MARKER_DIVERGENCES.items()),
    ids=lambda value: f"U+{ord(value):04X}" if len(value) == 1 else value,
)
def test_pandoc_reads_divergent_list_markers_like_the_service(
    character: str, side: str
) -> None:
    """T231: on letters whose case differs between Unicode versions, Pandoc
    agrees with the service's reading, which the parity fixture records."""
    ast = _boundary_ast(f"{character}) item\n")
    assert (b'"OrderedList"' in ast) is (side == "service")


def test_joined_block_boundary_corpus_renders_in_word(tmp_path: Path) -> None:
    # The rootless service workflow submits the corpus as one document.
    source = "\n\n".join(case.source().rstrip() for case in BOUNDARY_CASES)
    approved = validate_markdown(source)
    after = _boundary_ast(approved.text)
    assert b'"RawBlock"' not in after
    assert b'"RawInline"' not in after

    warnings: list[str] = []
    docx = _service(tmp_path).convert(source, None, warnings=warnings)
    assert_boundary_docx(docx, BOUNDARY_CASES)
    assert {"html_unwrapped", "html_literal"} <= {
        warning.split()[0] for warning in warnings
    }


def test_html_image_in_spaced_list_continuation_is_discovered_and_rendered(
    tmp_path: Path,
) -> None:
    package = io.BytesIO()
    image = io.BytesIO()
    Image.new("RGB", (4, 3), "blue").save(image, format="PNG")
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "document.md", '- - -\n\n    <img src="figure.png" alt="Figure">'
        )
        archive.writestr("figure.png", image.getvalue())
    document = prepare_archive(
        package.getvalue(),
        ArchiveLimits(100_000, 10, 100_000, 200_000, 100, 100_000, 10),
        _IMAGE_LIMITS,
    )

    content = _service(tmp_path).convert_document(document, None)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        assert b"<w:drawing>" in archive.read("word/document.xml")
        assert any(name.startswith("word/media/") for name in archive.namelist())


@pytest.mark.parametrize(
    ("source", "block"),
    [
        ("Setext title\n---\n\n    <script>code</script>", b'"Header"'),
        ("> Quote\n---\n\n    <script>code</script>", b'"HorizontalRule"'),
    ],
)
def test_setext_and_thematic_break_leave_indented_code_literal(
    tmp_path: Path, source: str, block: bytes
) -> None:
    raw_ast = _boundary_ast(source)
    assert block in raw_ast and b'"CodeBlock"' in raw_ast
    content = _service(tmp_path).convert(source, None, strict=True)
    assert "<script>code</script>" in _word_texts(content)


def test_unfinished_active_html_is_only_text_in_docx(tmp_path: Path) -> None:
    content = _service(tmp_path).convert("\n\n".join(UNFINISHED_ACTIVE_TEXT), None)

    assert set(UNFINISHED_ACTIVE_TEXT) <= set(_word_texts(content))
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml")
        for fragment in UNFINISHED_ACTIVE_TEXT:
            assert fragment.replace("<", "&lt;").encode() in xml
        assert b":altChunk" not in xml
        assert not any(name.endswith((".html", ".htm")) for name in archive.namelist())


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


def _word_texts(content: bytes) -> list[str | None]:
    with zipfile.ZipFile(io.BytesIO(content)) as docx:
        root = fromstring(docx.read("word/document.xml"))
    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    return [node.text for node in root.iter(word + "t")]


@pytest.mark.slow
@pytest.mark.parametrize("run_lines", [100, 200])
def test_default_blockquote_limits_refuse_a_megabyte_with_a_real_clock(
    tmp_path: Path, run_lines: int
) -> None:
    # The CPU deadline stops both shapes near the default 3 s budget.
    source = alternating_fence_quotes(run_lines, 1_000_000)
    started = thread_time()
    with pytest.raises(ConversionError) as raised:
        _service(tmp_path).convert(source, None)
    assert thread_time() - started < 2 * DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert not list(tmp_path.iterdir())


def test_raised_blockquote_limits_convert_a_refused_document(tmp_path: Path) -> None:
    service = _service(tmp_path)
    source = alternating_fence_quotes(100, 100_000)
    started = thread_time()
    with pytest.raises(ConversionError) as raised:
        service.convert(source, None)
    assert thread_time() - started < 2 * DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS
    assert raised.value.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
    assert not list(tmp_path.iterdir())

    with blockquote_limits(1_024, 20):
        result = service.convert(source, None)
    assert _word_texts(result).count("x") == source.count("\nx\n")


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


def test_unfinished_active_html_preserves_marp_speaker_notes(tmp_path: Path) -> None:
    body = "\n\n".join(UNFINISHED_ACTIVE_TEXT)
    source = f"---\nmarp: true\n---\n\n## Example\n\n{body}\n\n<!-- notes: Speaker says <iframe -->\n"
    plan = plan_presentation(
        ApprovedDocument(source, PurePosixPath("slides.md"), ()),
        PresentationOptions(dialect=PresentationDialect.AUTO),
    )
    assert [warning.split()[0] for warning in plan.warnings].count("html_literal") == 1
    converter = PandocPptxConverter(
        PandocConfig("pandoc", 30.0, 2.0, tmp_path), os.environ
    )
    content = DocxConversionService(converter).convert_document(plan.document, None)
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        slide = fromstring(archive.read("ppt/slides/slide1.xml"))
        notes = fromstring(archive.read("ppt/notesSlides/notesSlide1.xml"))
    slide_text = " ".join(node.text or "" for node in slide.iter(drawing + "t"))
    note_text = " ".join(node.text or "" for node in notes.iter(drawing + "t"))
    assert all(fragment in slide_text for fragment in UNFINISHED_ACTIVE_TEXT)
    assert "Speaker says <iframe" in note_text
    assert "Speaker says" not in slide_text


@pytest.mark.parametrize("fragment", ["<pre", "<pre>", "<!ELEMENT"])
def test_literal_html_block_preserves_marp_speaker_notes(
    tmp_path: Path, fragment: str
) -> None:
    source = (
        f"---\nmarp: true\n---\n\n## Example\n\nBefore {fragment}\n\n{fragment}\n\n"
        "<!-- Speaker says <pre> -->\n"
    )
    plan = plan_presentation(
        ApprovedDocument(source, PurePosixPath("slides.md"), ()),
        PresentationOptions(dialect=PresentationDialect.AUTO),
    )
    assert [warning.split()[0] for warning in plan.warnings].count("html_literal") == 1
    assert not any("marp_note_dropped" in warning for warning in plan.warnings)
    converter = PandocPptxConverter(
        PandocConfig("pandoc", 30.0, 2.0, tmp_path), os.environ
    )
    content = DocxConversionService(converter).convert_document(plan.document, None)
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        slide = fromstring(archive.read("ppt/slides/slide1.xml"))
        notes = fromstring(archive.read("ppt/notesSlides/notesSlide1.xml"))
    slide_text = [node.text or "" for node in slide.iter(drawing + "t")]
    note_text = " ".join(node.text or "" for node in notes.iter(drawing + "t"))
    assert f"Before {fragment}" in slide_text
    assert fragment in slide_text
    assert "Speaker says <pre>" in note_text
    assert "Speaker says" not in " ".join(slide_text)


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


_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@pytest.mark.parametrize(
    ("source", "equation"),
    [
        # T205: a removed comment-only line inside quoted math.
        ("> Compare $$a<b-\n> <!-- note -->\n> c$$.", "a<b\u2212c"),
        # A quote marker or a later block after the equation.
        ("> Compare $$a<<!-- note -->b- c$$\n> and more.", "a<b\u2212c"),
        ('Compare $$a<<!-- note -->b-1$$.\n\nAnswer =\n> \u00a0"yes"', "a<b\u22121"),
    ],
)
def test_projected_math_renders_without_escaping(
    tmp_path: Path, source: str, equation: str
) -> None:
    warnings: list[str] = []
    content = _service(tmp_path).convert(source, None, strict=True, warnings=warnings)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    assert [
        "".join(node.text or "" for node in found.iter(_MATH + "t"))
        for found in root.iter(_MATH + "oMath")
    ] == [equation]
    assert not warnings


def test_math_comment_between_backticks_keeps_the_runs_apart(tmp_path: Path) -> None:
    # texmath cannot read backticks, so Pandoc keeps the TeX source as text.
    content = _service(tmp_path).convert(
        "Compare $$a<b-`x`<!-- note -->`y`$$.", None, strict=True
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    rendered = "".join(node.text or "" for node in root.iter(_WORD + "t"))
    assert "$$a<b-`x` `y`$$" in rendered


@pytest.mark.parametrize(
    ("source", "text"),
    [
        ("Use <b onclick=sample to bold.", "Use <b onclick=sample to bold."),
        ("> Use <img\n> onerror=sample here.", "Use <img onerror=sample here."),
        ("Use <b\n\nonclick=sample> later.", "onclick=sample> later."),
        ("[a](<img- <!-- note -->onclick=sample)", "[a](<img- onclick=sample)"),
        # The code span keeps the escape that the final validation needs.
        ("Use `b\n<div>c` here.", "b &lt;div>c"),
    ],
)
def test_unfinished_or_hidden_markup_renders_as_text(
    tmp_path: Path, source: str, text: str
) -> None:
    warnings: list[str] = []
    content = _service(tmp_path).convert(source, None, warnings=warnings)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    rendered = " ".join(node.text or "" for node in root.iter(_WORD + "t"))
    assert text in " ".join(rendered.split())
    assert [warning.split()[0] for warning in warnings] == ["html_literal"]


def test_a_no_break_space_in_an_unquoted_title_keeps_the_link(tmp_path: Path) -> None:
    content = _service(tmp_path).convert(
        '<a href="https://example.com/no-break" title=Read\u00a0only>guide</a>',
        None,
        strict=True,
    )
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml")
        relationships = archive.read("word/_rels/document.xml.rels")
    assert b"<w:hyperlink" in xml
    assert b"https://example.com/no-break" in relationships
    assert b"title=" not in xml


@pytest.mark.parametrize(
    "source",
    [
        "<b title=x\u00a0onclick=sample>t</b>",
        "> <b\n> onclick=sample>t</b>",
        '<b "x" onclick=sample>t</b>',
    ],
)
def test_completed_unsafe_markup_is_still_rejected(tmp_path: Path, source: str) -> None:
    with pytest.raises(ConversionError, match="html_active_attribute"):
        _service(tmp_path).convert(source, None)


@pytest.mark.parametrize(
    ("markdown", "node"),
    [
        ("x <b onclick=sample>t</b>\n", '"RawInline"'),
        ("<div onclick=sample>\nx\n</div>\n", '"RawBlock"'),
    ],
)
def test_the_reader_keeps_raw_html_and_the_ast_guard_refuses_it(
    markdown: str, node: str
) -> None:
    # Unsanitized input on purpose: the reader flag alone must not be trusted.
    ast = subprocess.run(
        ["pandoc", "--from", PANDOC_READER, "--to", "json"],
        input=markdown.encode(),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=30,
    ).stdout

    assert node.encode() in ast
    with pytest.raises(ConversionError, match="raw HTML"):
        validate_pandoc_ast(ijson.basic_parse(io.BytesIO(ast)), ApprovedMarkdown("x"))


@pytest.mark.parametrize(
    "lead",
    ["\x1c", "\x85", "\u00a0", "\u2028", "\u3000", "\v", "\f"],
)
def test_html_after_a_leading_space_line_renders_projected(
    tmp_path: Path, lead: str
) -> None:
    warnings: list[str] = []
    text = _rendered_text(
        tmp_path,
        f"{lead}\nA <i>slanted</i> word and an unfinished <b onclick=sample tag.\n",
        warnings,
    )

    assert "A slanted word and an unfinished <b onclick=sample tag." in text
    assert "&lt;" not in text
    assert [warning.split()[0] for warning in warnings] == ["html_literal"]


def test_html_block_lines_in_a_setext_heading_are_escaped(tmp_path: Path) -> None:
    warnings: list[str] = []
    text = _rendered_text(tmp_path, "Title `b\n<div>c`\n===\n", warnings)

    assert "b &lt;div>c" in text
    assert [warning.split()[0] for warning in warnings] == ["html_literal"]


def _rendered_text(tmp_path: Path, source: str, warnings: list[str]) -> str:
    content = _service(tmp_path).convert(source, None, warnings=warnings)
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = fromstring(archive.read("word/document.xml"))
    rendered = " ".join(node.text or "" for node in root.iter(_WORD + "t"))
    return " ".join(rendered.split())
