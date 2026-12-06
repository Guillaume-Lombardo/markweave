"""Regression coverage for D18 contact links, badges, file links, and BOM handling."""

import codecs
import json

import ijson
import pytest

from markweave.conversion.errors import ConversionError
from markweave.conversion.source_format import decode_markdown
from markweave.conversion.validation import (
    ApprovedMarkdown,
    validate_markdown,
    validate_pandoc_ast,
)
from markweave.jobs.models import SourceKind, source_kind_for_filename

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "source",
    (
        r"[Shared folder](\\\\files.example.test\docs)",
        "[Shared folder](file://files.example.test/docs)",
        "[Shared folder](file:%2F%2Ffiles.example.test/docs)",
        r"[Shared folder](/\files.example.test/docs)",
        "[Shared folder](%2f%5cfiles.example.test/docs)",
        r'<a href="\\files.example.test\docs">Shared folder</a>',
        r'<a href="/\files.example.test/docs">Shared folder</a>',
        "[Shared folder][path]\n\n[path]: file://files.example.test/docs",
        r"[Shared folder][path]" "\n\n" r"[path]: \\files.example.test\docs",
        r"[Shared folder][path]" "\n\n" r"[path]: /\files.example.test/docs",
        "[Shared folder](../docs/index.html)",
    ),
)
def test_file_links_are_neutralized_before_pandoc(source: str) -> None:
    document = validate_markdown(source)
    label = document.text.splitlines()[0].replace("[]{.markweave-html-structure}", "")
    assert label == "Shared folder"
    assert document.warnings[0].startswith("file_link_removed")


@pytest.mark.parametrize(
    "source",
    (
        "<file://files.example.test/docs>",
        r"<file:/\files.example.test/docs>",
        "<//files.example.test/docs>",
        r"<\\files.example.test\docs>",
        r"</\files.example.test/docs>",
    ),
)
def test_share_autolinks_never_generate_a_pandoc_link(source: str) -> None:
    document = validate_markdown(source)
    assert document.text.encode() != b""
    from markweave.conversion.image_references import MARKDOWN, walk  # noqa: PLC0415

    assert not any(
        token.type == "link_open" for token in walk(MARKDOWN.parse(document.text))
    )


def test_d3_rejects_file_uri_html_anchors() -> None:
    with pytest.raises(ConversionError, match="html_active_attribute"):
        validate_markdown('<a href="file://files.example.test/docs">Shared folder</a>')


@pytest.mark.parametrize(
    "source",
    (
        "Email <docs+build@example.test>",
        "Email [Docs](mailto:docs+build@example.test)",
        "Email [Docs][contact]\n\n[contact]: mailto:docs@example.test",
        "Call <tel:+15550101010>",
        "Call [Docs](tel:+1-555-0101010)",
    ),
)
def test_contact_links_pass_source_validation(source: str) -> None:
    assert validate_markdown(source).text == source


@pytest.mark.parametrize(
    "destination",
    (
        "mailto:docs@example.test?subject=Header",
        "mailto:missing-domain",
        "mailto:a@example.test,b@example.test",
        "tel:letters",
        "tel:+1555%0a1234",
        "tel://1555",
        "tel:+1555;ext=1",
        "https://-invalid.example.test",
    ),
)
def test_contact_and_web_link_policy_rejects_invalid_values(destination: str) -> None:
    with pytest.raises(ConversionError, match="remote resource"):
        validate_markdown(f"[Contact]({destination})")


def test_remote_images_keep_alt_text_and_only_approved_https_links() -> None:
    source = (
        "> ![Build **passing**](http://example.test/badge.svg)\n"
        "> [![Coverage][coverage]](https://example.test/report)\n"
        '> <img src="https://invalid:port/badge.svg" alt="Status">\n'
        "> `![Literal](http://example.test/keep.png)`\n\n"
        "[coverage]: https://example.test/coverage.svg\n"
    )
    document = validate_markdown(source)
    assert "[Build passing](<https://example.test/badge.svg>)" in document.text
    assert "[Coverage](https://example.test/report)" in document.text
    assert "> Status\n" in document.text
    assert "`![Literal](http://example.test/keep.png)`" in document.text
    assert document.warnings == (
        "remote_image_omitted at 1:3: Remote image replaced with its description.",
    )
    with pytest.raises(ConversionError, match="remote_image_omitted"):
        validate_markdown(source, strict=True)


def test_resource_rewriting_preserves_table_and_yaml_content() -> None:
    document = validate_markdown(
        "---\ntitle: '[Guide](docs.md)'\n---\n\n"
        "| Status | Documentation |\n| --- | --- |\n"
        "| ![Ready](https://example.test/status.svg) | [Local guide](docs.md) |\n"
    )
    visible = document.text.replace("[]{.markweave-html-structure}", "")
    assert "title: 'Guide'" in visible
    assert "| [Ready](<https://example.test/status.svg>) | Local guide |" in visible


def test_html_and_resource_rewrites_keep_original_diagnostic_locations() -> None:
    badge = "<strong>Ready</strong> ![Badge](https://example.test/ci.svg)"
    assert (
        validate_markdown(badge).warnings[0].startswith("remote_image_omitted at 1:24")
    )
    with pytest.raises(ConversionError) as raised:
        validate_markdown(badge + "\n\n[Guide](docs.md) ![Local](missing.png)")
    assert raised.value.category == "markdown_image"
    assert raised.value.location == (3, 18)


def test_metadata_file_link_warning_preserves_location_in_strict_mode() -> None:
    source = "---\ntitle: '[Guide](docs.md)'\n---\n\nBody."
    assert validate_markdown(source).warnings == (
        "file_link_removed at 2:8: File link rendered as text.",
    )
    with pytest.raises(ConversionError) as error:
        validate_markdown(source, strict=True)
    assert error.value.category == "file_link_removed"
    assert error.value.location == (2, 8)


def test_html_metadata_rewrite_keeps_original_file_link_warning_location() -> None:
    source = "---\ntitle: '<b>Title</b>'\n\n\nauthor: '[Jane](jane.md)'\n---\n\nBody."
    assert validate_markdown(source).warnings == (
        "file_link_removed at 5:9: File link rendered as text.",
    )


@pytest.mark.parametrize(
    ("target", "allowed"),
    (
        (r"\\files.example.test\docs", False),
        ("file://files.example.test/docs", False),
        ("//files.example.test/docs", False),
        (r"/\files.example.test/docs", False),
        ("mailto:docs@example.test", True),
        ("tel:+15550101010", True),
        ("#intro", True),
    ),
)
def test_pandoc_ast_enforces_link_policy(target: str, allowed: bool) -> None:
    ast = {
        "pandoc-api-version": [1],
        "meta": {},
        "blocks": [{"t": "Link", "c": [[], [], [target, ""]]}],
    }
    events = ijson.basic_parse(json.dumps(ast).encode())
    if allowed:
        validate_pandoc_ast(events, ApprovedMarkdown("test"))
    else:
        with pytest.raises(ConversionError, match="unsafe file link"):
            validate_pandoc_ast(events, ApprovedMarkdown("test"))


@pytest.mark.parametrize(
    "encoding_prefix",
    (
        ("utf-8", b""),
        ("utf-8", codecs.BOM_UTF8),
        ("utf-16-le", codecs.BOM_UTF16_LE),
        ("utf-16-be", codecs.BOM_UTF16_BE),
    ),
)
def test_supported_markdown_encodings(encoding_prefix: tuple[str, bytes]) -> None:
    encoding, bom = encoding_prefix
    assert decode_markdown(bom + "# Café".encode(encoding)) == "# Café"


@pytest.mark.parametrize(
    "payload",
    ("# Title".encode("utf-32"), "# Title".encode("utf-16be"), b"\xe9", b"\xfe\xff\0"),
)
def test_other_markdown_encodings_are_rejected(payload: bytes) -> None:
    with pytest.raises(UnicodeError):
        decode_markdown(payload)


@pytest.mark.parametrize("name", ["readme.md", "readme.markdown", "readme.MKD"])
def test_markdown_filename_extensions(name: str) -> None:
    assert source_kind_for_filename(name) is SourceKind.MARKDOWN


@pytest.mark.parametrize(
    "source",
    (
        "[Guide](//files.example.test/docs)",
        "[Guide](%2F%2Ffiles.example.test/docs)",
        "[Guide](\uff0f\uff0ffiles.example.test/docs)",
        '<a href="//files.example.test/docs">Guide</a>',
        "[Guide][target]\n\n[target]: //files.example.test/docs",
    ),
)
def test_protocol_relative_link_targets_are_rejected(source: str) -> None:
    with pytest.raises(ConversionError, match="remote resource"):
        validate_markdown(source)
