"""Presentation dialect boundaries, safe preprocessing, and immutable options."""

from dataclasses import replace
from pathlib import PurePosixPath
from time import monotonic

import pytest

from markweave.conversion.archive import ApprovedDocument
from markweave.conversion.errors import ConversionError
from markweave.presentations.models import PresentationDialect, PresentationOptions
from markweave.presentations.preparation import (
    plan_presentation,
    prepare_source,
    presentation_images,
)
from tests.unit.conversion.test_archive import (
    IMAGE_LIMITS,
    LIMITS,
    archive_bytes,
    png_bytes,
)

pytestmark = pytest.mark.unit


def plan(text: str, **options):
    return plan_presentation(
        ApprovedDocument(text, PurePosixPath("document.md"), ()),
        PresentationOptions(**options),
    )


def test_plain_markdown_outline_preserves_content():
    result = plan("## First\n\n- Hello\n\n## Second\n\nWorld\n")
    assert result.titles == ("First", "Second")
    assert result.document.markdown == "## First\n\n- Hello\n\n## Second\n\nWorld\n"
    assert result.options.dialect is PresentationDialect.MARKDOWN


def test_long_non_div_line_remains_prose_without_excessive_backtracking():
    source = f"# Example\n\n:::a{' ' * 40_000}b\n"
    started = monotonic()
    result = plan(source)

    assert monotonic() - started < 2
    assert result.document.markdown == source


def test_marp_notes_and_explicit_breaks_with_style_warning():
    result = plan(
        "---\nmarp: true\ntheme: gaia\n---\n# One\n\n<!-- Presenter note -->\n\n---\n\n# Two\n\n<!-- _class: lead -->\n"
    )
    assert result.titles == ("One", "Two")
    assert result.explicit_breaks
    assert "::: notes\nPresenter note\n:::" in result.document.markdown
    assert "theme:" not in result.document.markdown
    assert any("Unsupported" in warning for warning in result.warnings)


def test_code_is_not_treated_as_marp_directives_or_slide_boundaries():
    source = "## Example\n\n```md\n---\n<!-- _class: lead -->\n::: executable\n```\n"
    result = plan(source, dialect=PresentationDialect.MARP)
    assert result.document.markdown == source
    assert not result.explicit_breaks
    assert result.titles == ("Example",)


def test_comments_are_removed_before_presentation_div_validation():
    result = plan("## Slide\n\n<!--\n::: ignored\n-->\n\nSlide body")
    assert "ignored" not in result.document.markdown


@pytest.mark.parametrize("opening", ["<div>", "<!-- comment --><div>"])
def test_divs_revealed_by_html_translation_are_unwrapped(opening: str):
    result = plan(f"## Slide\n\n{opening}::: unsupported\nSlide body\n:::\n</div>")
    assert "::: unsupported" not in result.document.markdown
    assert "Slide body" in result.document.markdown
    assert any(
        warning.startswith("[presentation_div at 3:") for warning in result.warnings
    )


@pytest.mark.parametrize(
    "source",
    [
        "<script>alert(1)</script>",
        '<img src="file:///etc/passwd">',
        "![remote](ftp://example.com/a.png)",
        "![escape](../a.png)",
        "---\n- not a mapping\n---\nText",
        "---\nmarp: false\n---\nText",
    ],
)
def test_unsafe_or_unsupported_input_fails_before_engine(source):
    with pytest.raises(ConversionError):
        plan(source, dialect=PresentationDialect.MARP)


@pytest.mark.parametrize("level", [0, 7, True, "2", 2.5])
def test_invalid_heading_level(level):
    with pytest.raises(ValueError):
        PresentationOptions(slide_level=level)


def test_options_are_canonical_and_closed():
    options = PresentationOptions(PresentationDialect.MARP, 3)
    assert PresentationOptions.from_json(options.canonical_json()) == options
    with pytest.raises(ValueError):
        PresentationOptions.from_json(
            '{"dialect":"auto","slide_level":2,"filter":"evil"}'
        )
    assert replace(options, slide_level=4).canonical_json() != options.canonical_json()


def test_long_slide_warns_without_truncating():
    text = "## Long\n\n" + "retained " * 200
    result = plan(text)
    assert result.document.markdown == text
    assert any("substantial" in warning for warning in result.warnings)


def test_metadata_cover_and_notes_do_not_create_false_slide_breaks():
    result = plan(
        "---\ntitle: My deck\n---\n## One\n\n::: notes\n## Hidden\n\n---\n\nMore notes\n:::\n\n## Two\n"
    )
    assert not result.explicit_breaks
    assert result.titles == ("My deck", "One", "Two")


def test_unsupported_divs_unwrap_and_page_breaks_keep_their_content():
    result = plan(
        "# One\n\n:::: {.private}\n::: {.page-break .other}\n:::\n\n# Two\n\nRetained\n::::\n"
    )
    assert result.titles == ("One", "Two")
    assert result.explicit_breaks
    assert ".private" not in result.document.markdown
    assert ".page-break" not in result.document.markdown
    assert "Retained" in result.document.markdown
    assert result.warnings[0].startswith("[presentation_div at 3:1]")
    assert ".private" not in result.warnings[0]


def test_validation_reason_points_to_original_location_after_div_edit():
    with pytest.raises(ConversionError, match=r"\[html_active_markup at 7:1\]"):
        plan(
            "# Slide\n\n::: {.page-break .other}\n:::\n\n# Next\n<script>private</script>\n"
        )


def test_nested_divs_keep_list_quote_and_ordinary_colon_prose():
    result = plan(
        "## A\n\n::: This is ordinary prose\n\n"
        "> ::: {.box}\n> Quoted\n> :::\n\n"
        "- ::: {.box}\n  Item\n  :::\n"
    )
    assert "::: This is ordinary prose" in result.document.markdown
    assert "> Quoted" in result.document.markdown
    assert "- \n  Item\n" in result.document.markdown
    assert "::: {.box}" not in result.document.markdown
    assert [warning.split("]")[0] for warning in result.warnings[:2]] == [
        "[presentation_div at 5:3",
        "[presentation_div at 9:3",
    ]


def test_empty_explicit_slide_segments_are_not_listed():
    div = "::: {.page-break}\n:::\n\n"
    result = plan(div + "# A\n\nContents\n\n" + div * 2)
    assert result.explicit_breaks
    assert result.titles == ("A",)


def test_page_break_requires_a_class_and_preserves_a_list_marker():
    result = plan(
        "# One\n\n::: {#section.page-break}\nOrdinary block\n:::\n\n"
        "::: {.page-break.extra}\nAlso retained\n:::\n\n"
        "- ::: {.page-break}\n\n  Still a bullet\n  :::\n"
    )
    assert result.document.markdown.count("---") == 1
    assert "Ordinary block" in result.document.markdown
    assert "Also retained" in result.document.markdown
    assert "- \n  Still a bullet\n" in result.document.markdown
    assert result.titles == ("One", "Untitled slide")


def test_presentation_outline_keeps_note_only_and_column_slides():
    result = plan(
        "# First\n\n---\n\n::: notes\n## Hidden\n:::\n\n---\n\n"
        ":::: columns\n::: column\n## Left\n:::\n::: column\nRight\n:::\n::::\n"
        "\n# Last\n\nText\n"
    )
    assert result.titles == ("First", "Untitled slide", "Untitled slide", "Last")


def test_empty_page_break_inside_a_list_does_not_create_an_empty_list():
    result = plan("# One\n\n- ::: {.page-break}\n  :::\n")
    assert result.titles == ("One",)
    assert not any(
        line.strip() == "-" for line in result.document.markdown.splitlines()
    )


def test_page_break_at_start_of_list_item_keeps_content_after_the_div():
    result = plan("# One\n\n- ::: {.page-break}\n  :::\n\n  Still a bullet\n")
    assert result.titles == ("One", "Untitled slide")
    assert "- \n  Still a bullet\n" in result.document.markdown


def test_consecutive_nested_page_breaks_do_not_create_empty_slides():
    prefix = "# One\n\n- ::: {.page-break}\n  :::\n  ::: {.page-break}\n  :::\n"
    assert plan(prefix).titles == ("One",)
    result = plan(prefix + "  Bullet after both breaks\n")
    assert result.titles == ("One", "Untitled slide")
    assert result.document.markdown.count("- \n  Bullet after both breaks") == 1


def test_nested_list_marker_is_retained_when_its_div_is_unwrapped():
    result = plan(
        "# One\n\n- ::: {.page-break}\n"
        "  - ::: {.unsupported}\n    Inner bullet\n    :::\n  :::\n"
    )
    assert result.titles == ("One", "Untitled slide")
    assert "- \n  - \n    Inner bullet\n" in result.document.markdown


def test_consecutive_empty_page_breaks_inside_a_quote_do_not_add_slides():
    result = plan(
        "# One\n\n> - ::: {.page-break}\n>   :::\n>   ::: {.page-break}\n>   :::\n"
    )
    assert result.titles == ("One",)


def test_page_break_does_not_detach_a_following_paragraph_from_a_quoted_list_item():
    result = plan(
        "# One\n\n> - ::: {.page-break}\n"
        ">   First paragraph\n>   :::\n>   Second paragraph\n"
    )
    assert result.titles == ("One", "Untitled slide")
    assert (
        "> - \n>   First paragraph\n>   \n>   Second paragraph\n"
        in result.document.markdown
    )


def test_trailing_nested_break_does_not_leave_an_empty_quoted_slide():
    result = plan(
        "# One\n\n> :::: {.page-break}\n> Retained\n"
        "> ::: {.page-break}\n> :::\n> ::::\n"
    )
    assert result.titles == ("One", "Untitled slide")
    assert "> Retained" in result.document.markdown
    assert not result.document.markdown.rstrip().endswith(">")


def test_empty_slide_break_in_indented_quote_does_not_emit_a_code_block():
    result = plan("# One\n\n- List\n  - > ::: {.page-break}\n    > :::\n")
    assert result.titles == ("One",)
    assert result.document.markdown.rstrip().endswith("---")


def test_quote_continuation_does_not_render_as_literal_code_after_a_break():
    result = plan("# One\n\n> - List\n>   - > ::: {.page-break}\n>     > :::\n> Text\n")
    assert result.titles == ("One", "Untitled slide")
    assert result.document.markdown.rstrip().endswith("> Text")
    assert ">     >" not in result.document.markdown


def test_unwrapping_other_divs_does_not_loosen_the_enclosing_list():
    result = plan("# One\n\n- Before\n  > ::: {.box}\n  > :::\n- After\n")
    assert "- Before\n- After" in result.document.markdown
    assert result.titles == ("One",)


def test_closing_quote_from_an_outer_unsupported_div_leaves_no_slide():
    result = plan(
        "# One\n\n> :::: {.box}\n> Some text\n> ::: {.page-break}\n> :::\n> ::::\n"
    )
    assert result.titles == ("One",)
    assert "> Some text" in result.document.markdown
    assert result.document.markdown.rstrip().endswith("---")


def test_unwrapping_empty_quote_does_not_turn_a_slide_rule_into_a_heading():
    result = plan("# One\n\nSome text\n> ::: {.box}\n> :::\n---\n\n# Two\n")
    assert result.explicit_breaks
    assert result.titles == ("One", "Two")
    assert "Some text\n\n---" in result.document.markdown


@pytest.mark.parametrize(
    ("markup", "strict", "category"),
    [
        ("<script>private</script>", False, "html_active_markup"),
        ("<div>Body</div>", True, "html_unwrapped"),
    ],
)
def test_marp_html_diagnostics_use_lines_from_the_uploaded_source(
    markup, strict, category
):
    source = (
        "---\nmarp: true\ntheme: gaia\n---\n# Slide\n\n<!-- _footer: ignored -->\n"
        + markup
    )
    with pytest.raises(ConversionError, match=rf"{category} at 8:1"):
        plan_presentation(
            ApprovedDocument(source, PurePosixPath("slides.md"), ()),
            PresentationOptions(),
            strict=strict,
        )


def test_marp_notes_keep_referenced_archive_images() -> None:
    data = archive_bytes(
        [
            (
                "README.md",
                b"---\nmarp: true\n---\n\n# Slide\n\n<script\n\n<!-- notes: ![Logo](logo.png) -->",
            ),
            ("logo.png", png_bytes()),
        ]
    )
    document = prepare_source(
        data, archive=True, archive_limits=LIMITS, image_limits=IMAGE_LIMITS
    )
    prepared = plan_presentation(document, PresentationOptions())
    assert len(prepared.document.resources) == 1
    assert "::: notes\n![Logo](logo.png)\n:::" in prepared.document.markdown


@pytest.mark.parametrize("fragment", ["<script", "<?xml", "<!DOCTYPE", "<![CDATA["])
def test_unfinished_active_html_cannot_hide_marp_notes(fragment: str) -> None:
    source = f"---\nmarp: true\n---\n\n# Slide\n\n{fragment}\n\n<!-- Speaker note -->"
    result = plan(source)
    assert "::: notes\nSpeaker note\n:::" in result.document.markdown
    assert result.warnings[0].startswith("html_literal at 7:1")


@pytest.mark.parametrize(
    "fragment",
    ["<pre", "<pre>", "<pre>\ncode", "<PRE class=x>", "<!ELEMENT", "<!ELEMENT note"],
)
def test_literal_html_blocks_cannot_hide_marp_notes(fragment: str) -> None:
    source = f"---\nmarp: true\n---\n\n# Slide\n\n{fragment}\n\n<!-- Speaker note -->"
    result = plan(source)
    assert result.document.markdown.endswith("\n\n::: notes\nSpeaker note\n:::\n")
    assert result.document.markdown.count("&lt;") == 1
    assert result.warnings[0].startswith("html_literal at 7:1")
    assert not any("marp_note_dropped" in warning for warning in result.warnings)


def test_literal_html_view_keeps_note_lines_and_closed_pre_blocks() -> None:
    source = (
        "---\nmarp: true\n---\n\n# Slide\n\n<pre>\ncode\n</pre>\n\n"
        "> <!ELEMENT\n>\n> <!-- Quoted note -->\n\n<!-- Line\ntwo -->"
    )
    result = plan(source)
    assert result.document.markdown.endswith(
        "&lt;pre>\ncode\n&lt;/pre>\n\n> &lt;!ELEMENT\n>\n"
        "::: notes\nQuoted note\n:::\n\n::: notes\nLine\ntwo\n:::\n"
    )
    assert result.document.source_lines[-6:] == (13, 14, 15, 15, 16, 16)


def test_literal_html_fragments_still_hide_notes_from_plain_markdown() -> None:
    result = plan("# Slide\n\n<pre>\n\n<!-- Comment -->")
    assert "notes" not in result.document.markdown
    assert not any("marp_note_dropped" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    ("body", "location"),
    [
        ("<div>\n<!-- Hidden note -->\n</div>", "8:1"),
        ("Text <!-- Kept inline --> before\n\n<!-- a --> tail", "9:1"),
        ("- Item\n\n  <span>\n  <!-- Hidden note -->", "10:3"),
    ],
)
def test_marp_comment_sharing_an_html_block_is_named(body: str, location: str) -> None:
    source = f"---\nmarp: true\n---\n\n# Slide\n\n{body}\n"
    result = plan(source)
    assert "::: notes" not in result.document.markdown
    dropped = [w for w in result.warnings if "marp_note_dropped" in w]
    assert dropped == [
        f"[marp_note_dropped at {location}] HTML comment that shares an HTML block "
        "with other content is not used as a speaker note."
    ]


def test_marp_image_discovery_tolerates_html_that_validation_rejects() -> None:
    source = "<pre>\n\n<script>x</script>\n\n<!-- ![Logo](logo.png) -->"
    assert set(presentation_images(source, PresentationDialect.MARP)) == {"logo.png"}


def test_html_block_start_inside_inline_code_cannot_hide_marp_notes() -> None:
    source = "## Slide\n\nShow `sample\n<script\ncontinued`\n\n<!-- Speaker note -->"
    result = plan(source, dialect=PresentationDialect.MARP)
    assert "::: notes\nSpeaker note\n:::" in result.document.markdown


def test_presentation_plan_surfaces_an_omitted_badge() -> None:
    result = plan("## Slide\n\n![Ready](https://example.test/badge.svg)")
    assert "[Ready](<https://example.test/badge.svg>)" in result.document.markdown
    assert any(
        warning.startswith("remote_image_omitted") for warning in result.warnings
    )


@pytest.mark.parametrize("title", ["Title", "<b>Title</b>"])
def test_metadata_warning_points_to_original_scalar_after_sorting(title: str) -> None:
    source = f"---\ntitle: '{title}'\n\n\nauthor:    '[Jane](jane.md)'\n---\n\n# Slide"
    result = plan(source)
    assert "file_link_removed at 5:12: File link rendered as text." in result.warnings
    with pytest.raises(ConversionError) as error:
        plan_presentation(
            ApprovedDocument(source, PurePosixPath("slides.md"), ()),
            PresentationOptions(),
            strict=True,
        )
    assert error.value.category == "file_link_removed"
    assert error.value.location == (5, 12)


def test_link_revealed_by_div_unwrapping_updates_outline_and_strict_validation() -> (
    None
):
    source = "# [Guide][doc]\n\n::: {.page-break}\n[doc]: guide.md\n:::\n\n## End"
    result = plan(source)
    assert result.titles == ("Guide", "End")
    assert any(
        warning.startswith("file_link_removed at 1:3") for warning in result.warnings
    )
    assert "[Guide][doc]" not in result.document.markdown
    with pytest.raises(ConversionError) as error:
        plan_presentation(
            ApprovedDocument(source, PurePosixPath("slides.md"), ()),
            PresentationOptions(),
            strict=True,
        )
    assert error.value.category == "file_link_removed"
    assert error.value.location == (1, 3)


def test_archive_keeps_image_revealed_by_div_unwrapping() -> None:
    data = archive_bytes(
        [
            (
                "README.md",
                b"# Slide\n\n![Logo][pic]\n\n::: {.page-break}\n[pic]: logo.png\n:::",
            ),
            ("logo.png", png_bytes()),
        ]
    )
    document = prepare_source(
        data, archive=True, archive_limits=LIMITS, image_limits=IMAGE_LIMITS
    )
    prepared = plan_presentation(document, PresentationOptions())
    assert [resource.path for resource in prepared.document.resources] == [
        PurePosixPath("logo.png")
    ]


@pytest.mark.parametrize("label", ["---", "# Reference"])
def test_removed_file_link_label_stays_inline(label: str) -> None:
    result = plan(f"[{label}](docs.md)")
    assert not result.explicit_breaks
    assert result.titles == ("Untitled slide",)
    assert label in result.document.markdown
    assert any(warning.startswith("file_link_removed") for warning in result.warnings)


@pytest.mark.parametrize(
    "source",
    ("## [Guide](docs.md)", "---\ntitle: '[Guide](docs.md)'\n---\n\n# Slide"),
)
def test_outline_omits_internal_spans_from_neutralized_link_titles(source: str) -> None:
    result = plan(source)
    assert result.titles[0] == "Guide"
    assert "{.markweave-html-structure}" in result.document.markdown


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        ("## `[]{.markweave-html-structure}`", "`[]{.markweave-html-structure}`"),
        (
            "---\ntitle: '`[]{.markweave-html-structure}`'\n---\n\n# Slide",
            "`[]{.markweave-html-structure}`",
        ),
        (
            "## [`[]{.markweave-html-structure}`](docs.md)",
            "`[]{.markweave-html-structure}`",
        ),
        (r"## \[]{.markweave-html-structure}", r"\[]{.markweave-html-structure}"),
    ),
)
def test_outline_preserves_literal_structural_span_text(
    source: str, expected: str
) -> None:
    assert plan(source).titles[0] == expected


def test_outline_removes_structural_spans_at_offsets_inside_image_labels() -> None:
    data = archive_bytes(
        [
            (
                "README.md",
                b"Section ![Alt <!-- comment\nstill -->](pic.png) [Guide](docs.md)\n===\n",
            ),
            ("pic.png", png_bytes()),
        ]
    )
    document = prepare_source(
        data, archive=True, archive_limits=LIMITS, image_limits=IMAGE_LIMITS
    )
    prepared = plan_presentation(document, PresentationOptions())
    assert prepared.titles == ("Section ![Alt \n](pic.png) Guide",)


@pytest.mark.parametrize(
    ("source", "location", "message"),
    [
        pytest.param(
            "---\ntitle: &t Hello\nsubtitle: *t\n---\n\n## Slide\n",
            (2, 8),
            "must not use anchors or aliases",
            id="alias",
        ),
        pytest.param(
            '---\na: |\n  x\n  ---\nabstract: "a[^1]\\n\\n[^1]: b[^1]"\n---\n\nB\n',
            (4, 1),
            "Close YAML front matter",
            id="indented-close",
        ),
    ],
)
@pytest.mark.parametrize(
    "dialect", [PresentationDialect.AUTO, PresentationDialect.MARKDOWN]
)
def test_presentation_metadata_follows_document_validation(
    source: str, location: tuple[int, int], message: str, dialect
) -> None:
    with pytest.raises(ConversionError) as raised:
        plan(source, dialect=dialect)
    assert raised.value.category == "yaml_front_matter"
    assert raised.value.location == location
    assert message in str(raised.value)


def test_leading_thematic_break_does_not_hide_the_first_slide() -> None:
    prepared = plan("---\n\n## First slide\n\n---\n\n## Second slide\n")
    assert prepared.titles == ("First slide", "Second slide")
