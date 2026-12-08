"""Unit tests for the self-contained HTML output adapter and validator."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from markweave.conversion import html_output
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.engine_launcher import isolated_engine_command
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.html_output import (
    CONTENT_SECURITY_POLICY,
    HTML_ATTRIBUTES_WARNING,
    PandocHtmlConverter,
    validate_html_output,
)
from markweave.conversion.pandoc import PandocConfig
from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import ApprovedMarkdown
from tests.unit.conversion.test_pandoc import _mock_pandoc

FIXTURE = Path("tests/fixtures/html_output/pandoc-sample.html")
_CSP = CONTENT_SECURITY_POLICY.replace("'", "&#39;")
_HEAD = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8" />'
    f'<meta http-equiv="Content-Security-Policy" content="{_CSP}" />'
    "<title>T</title><style>p { margin: 0; }</style></head>"
)


def _document(body: str, head: str = _HEAD) -> bytes:
    return f"{head}<body>{body}</body></html>".encode()


def _invalid(content: bytes) -> None:
    with pytest.raises(ConversionError) as captured:
        validate_html_output(content)
    assert captured.value.code is ConversionErrorCode.INVALID_HTML
    assert str(captured.value) == (
        "Pandoc produced HTML outside the self-contained output policy."
    )


@pytest.mark.unit
def test_validator_accepts_representative_pandoc_output() -> None:
    validate_html_output(FIXTURE.read_bytes())


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        '<p><a href="#fn1" class="footnote-ref">1</a></p>',
        '<p><a href="https://example.com/x" title="t">x</a></p>',
        '<p><a href="mailto:person@example.com">mail</a></p>',
        '<ul class="task-list"><li><label><input type="checkbox" checked="" '
        "disabled />done</label></li></ul>",
        '<div data-custom-style="Sound" data-wrapper="1"><p>x</p></div>',
        '<h1 lang="en-US" dir="ltr">Heading</h1><span lang="fr" dir="auto">x</span>',
        '<table><colgroup><col style="width: 50%" /></colgroup>'
        '<tr><td colspan="2" style="text-align: left;">1</td></tr></table>',
        '<ol start="3" type="a" reversed><li value="3">x</li></ol>',
        "<!-- inert comment --><p>x<br />y</p>",
        '<p><img src="data:image/jpeg;base64,AAAA" alt="a" width="10" /></p>',
    ],
)
def test_validator_accepts_allowlisted_markup(body: str) -> None:
    validate_html_output(_document(body))


@pytest.mark.unit
@pytest.mark.parametrize(
    "body",
    [
        "<script>alert(1)</script>",
        '<p onclick="alert(1)">x</p>',
        '<a href="javascript:alert(1)">x</a>',
        '<a href="file:///etc/passwd">x</a>',
        "<a href>x</a>",
        '<img src="https://example.com/x.png" />',
        '<img src="data:image/svg+xml;base64,AAAA" />',
        "<img src />",
        '<p style="background:url(https://example.com)">x</p>',
        "<p style>x</p>",
        "<p style=\"x:'y'\">x</p>",
        "<iframe></iframe>",
        "<form></form>",
        "<p>x</bogus>",
        '<p class="a" class="b">x</p>',
        '<input type="text" />',
        '<input type="checkbox" type="text" />',
        '<input disabled="" />',
        '<p target="_blank">x</p>',
        '<meta http-equiv="refresh" content="0;url=https://example.com" />',
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}" />',
        "<style>p { color: red; }</style>",
        "<!--[if IE]><p>x</p><![endif]-->",
        "<?php echo 1; ?>",
        "<![CDATA[x]]>",
        "<!DOCTYPE html>",
    ],
)
def test_validator_rejects_active_remote_or_unexpected_markup(body: str) -> None:
    _invalid(_document(body))


@pytest.mark.unit
@pytest.mark.parametrize(
    "head",
    [
        "<html><head><title>T</title></head>",
        '<!DOCTYPE html><html><head><meta charset="utf-8" /></head>',
        _HEAD.replace("&#39;none&#39;; img-src", "&#39;none&#39;; script-src *; img"),
        _HEAD.replace("<!DOCTYPE html>", "<!DOCTYPE svg>"),
        _HEAD.replace("<style>", '<style media="all">'),
        _HEAD.replace("p { margin: 0; }", "@import 'https://example.com/x.css';"),
        _HEAD.replace("p { margin: 0; }", "p { background: URL(x) }"),
        _HEAD.replace("p { margin: 0; }", "p { color: \\72 ed }"),
        _HEAD.replace("p { margin: 0; }", "p::before { content: '<b>' }"),
        _HEAD.replace("p { margin: 0; }", "p { margin: 0; } <!-- x -->"),
        _HEAD.replace("p { margin: 0; }", "p { background: image-set('x.png' 1x) }"),
        _HEAD.replace("p { margin: 0; }", "p { background: -webkit-image-set(a 1x) }"),
        _HEAD.replace("p { margin: 0; }", "p { background: image('x.png') }"),
        _HEAD.replace("p { margin: 0; }", "p { background: cross-fade(a, b) }"),
        _HEAD.replace("p { margin: 0; }", "p { background: element(#x) }"),
        _HEAD.replace("p { margin: 0; }", "@font-face { font-family: x; }"),
        _HEAD.replace("p { margin: 0; }", "p { background: src('x.png') }"),
        _HEAD.replace('<meta charset="utf-8" />', '<meta charset="latin1" />'),
        _HEAD.replace('<meta charset="utf-8" />', '<meta name="author" content="x" />'),
        _HEAD.replace("</style>", ""),
    ],
)
def test_validator_requires_the_fixed_inert_head(head: str) -> None:
    _invalid(_document("<p>x</p>", head))


@pytest.mark.unit
def test_validator_rejects_non_utf8_and_accepts_allowed_meta_names() -> None:
    _invalid(b"\xff" + _document("<p>x</p>"))
    validate_html_output(
        _document(
            "<p>x</p>",
            _HEAD.replace(
                "<title>",
                '<meta name="viewport" content="width=device-width" />'
                '<meta name="referrer" content="no-referrer" /><title>',
            ),
        )
    )


@pytest.mark.unit
def test_validator_checks_progress_before_each_chunk(mocker) -> None:
    mocker.patch.object(html_output, "_VALIDATION_CHUNK_CHARACTERS", 64)
    content = _document("<p>" + "x" * 200 + "</p>")
    progress = mocker.Mock()
    validate_html_output(content, progress)
    assert progress.call_count == -(-len(content.decode()) // 64)

    progress.side_effect = RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        validate_html_output(content, progress)


def _converter(tmp_path: Path, limit: int = 1_000_000) -> PandocHtmlConverter:
    return PandocHtmlConverter(
        PandocConfig("pandoc", 5.0, 0.5, tmp_path),
        {"PATH": "/approved/bin"},
        max_output_bytes=limit,
    )


@pytest.mark.unit
def test_html_adapter_uses_inert_template_and_final_attribute_filter(
    tmp_path: Path, mocker
) -> None:
    output = FIXTURE.read_bytes()
    process = mocker.Mock()
    process.wait.return_value = 0
    source = Path("src/markweave/conversion").resolve()

    def start(arguments, **options):
        workspace = options["cwd"]
        if "--to=json" in arguments:
            return process
        assert arguments == isolated_engine_command(
            [
                "pandoc",
                "+RTS",
                "-M384m",
                "-RTS",
                "--RTS",
                "--from=json",
                "--to=html5",
                f"--resource-path={workspace / 'package'}",
                f"--output={workspace / 'output.html5'}",
                "--embed-resources",
                "--standalone",
                f"--template={source / 'html_document.html5'}",
                f"--lua-filter={source / 'html_formatting.lua'}",
                f"--lua-filter={source / 'cross_references.lua'}",
                "--toc",
                "--toc-depth=3",
                "--number-sections",
                f"--lua-filter={source / 'html_attributes.lua'}",
                str(workspace / "document.json"),
            ]
        )
        assert options["stdout"] is subprocess.DEVNULL
        (workspace / "html-attributes-removed").write_bytes(b"")
        (workspace / "unresolved-cross-references").write_bytes(b"")
        (workspace / "output.html5").write_bytes(output)
        return process

    _mock_pandoc(mocker, start)
    warnings: list[str] = []
    result = _converter(tmp_path).convert(
        ApprovedMarkdown("# Safe", document_options=DocumentOptions(True, 3, True)),
        None,
        warnings=warnings,
    )
    assert result == output
    assert warnings == [
        "Some cross-references could not be resolved.",
        HTML_ATTRIBUTES_WARNING,
    ]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
def test_html_template_uses_a_fixed_table_of_contents_id() -> None:
    template = html_output._TEMPLATE.read_text(encoding="utf-8")
    assert '<nav id="TOC" role="doc-toc">' in template
    assert "$idprefix$" not in template


@pytest.mark.unit
@pytest.mark.parametrize(
    ("content", "limit", "code"),
    [
        (b"", 100, ConversionErrorCode.INVALID_HTML),
        (b"<script>alert(1)</script>", 100, ConversionErrorCode.INVALID_HTML),
        (b"x" * 101, 100, ConversionErrorCode.HTML_LIMIT_EXCEEDED),
    ],
)
def test_html_adapter_fails_closed_on_empty_unsafe_or_oversized_output(
    tmp_path: Path, mocker, content: bytes, limit: int, code: ConversionErrorCode
) -> None:
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments, **options):
        if "--to=json" not in arguments:
            (options["cwd"] / "output.html5").write_bytes(content)
        return process

    _mock_pandoc(mocker, start)
    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path, limit).convert(ApprovedMarkdown("# Safe"), None)
    assert captured.value.code is code
    assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_html_adapter_rejects_invalid_output_limits(tmp_path: Path, limit) -> None:
    with pytest.raises(ValueError, match="HTML output limit must be positive"):
        _converter(tmp_path, limit)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("strict", "warning", "expected"),
    [
        (True, HTML_ATTRIBUTES_WARNING, ConversionErrorCode.VALIDATION),
        (False, HTML_ATTRIBUTES_WARNING, None),
        (True, "[image_resize] Image resized.", None),
    ],
)
def test_strict_service_rejects_html_with_removed_attributes(
    mocker, strict: bool, warning: str, expected: ConversionErrorCode | None
) -> None:
    converter = mocker.Mock()

    def convert(*_args, warnings, **_kwargs):
        warnings.append(warning)
        return b"<html>"

    converter.convert.side_effect = convert
    service = DocxConversionService(converter)
    if expected is None:
        assert service.convert("# Safe", None, strict=strict, warnings=[]) == b"<html>"
        return
    with pytest.raises(ConversionError) as captured:
        service.convert("# Safe", None, strict=strict)
    assert captured.value.code is expected
    assert str(captured.value) == (
        "[html_attributes_removed] Markdown attributes are not supported in HTML "
        "output."
    )
