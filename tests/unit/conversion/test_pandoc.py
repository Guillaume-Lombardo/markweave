"""Unit tests for the isolated Pandoc adapter."""

from __future__ import annotations

import io
import json
import os
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from uuid import UUID

import pytest
from PIL import Image

from markweave.conversion.archive import ApprovedResource
from markweave.conversion.bibliography import bibliography_normalization_limit
from markweave.conversion.citations import CitationInputs
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.engine_launcher import (
    ENGINE_UNAVAILABLE_EXIT_STATUS,
    isolated_engine_command,
)
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorCode,
    ConversionErrorDetail,
)
from markweave.conversion.images import ImageLimits, normalize_image
from markweave.conversion.pandoc import (
    _AST_MAX_DEPTH,
    GHC_HEAP_EXHAUSTED_STATUSES,
    MIB,
    PandocConfig,
    PandocDocxConverter,
    _AstBounds,
    _citation_ast_limit_error,
    pandoc_heap_arguments,
)
from markweave.conversion.validation import PANDOC_READER, ApprovedMarkdown
from tests.golden.citations import LINKS_WARNING, MISSING_WARNING

EMPTY_PANDOC_AST = b'{"pandoc-api-version":[1,23,1],"meta":{},"blocks":[]}'

IMAGE_LIMITS = ImageLimits(100_000, 256, 256, 65_536, 1_000, 64)


def _mock_pandoc(
    mocker, start, *, ast: bytes | Callable[[list[str]], bytes] = EMPTY_PANDOC_AST
):
    def launch(arguments, **options):
        process = start(arguments, **options)
        if options["stdout"] == subprocess.PIPE:
            read_end, write_end = os.pipe()
            with os.fdopen(write_end, "wb") as stream:
                stream.write(ast if isinstance(ast, bytes) else ast(arguments))
            process.stdout = os.fdopen(read_end, "rb")
        return process

    return mocker.patch(
        "markweave.conversion.pandoc.subprocess.Popen", side_effect=launch
    )


@pytest.mark.unit
@pytest.mark.parametrize("bibtex", [True, False])
@pytest.mark.parametrize(
    ("output_inline", "error"),
    [
        ({"t": "RawInline", "c": ["openxml", "<active/>"]}, "HTML"),
        ({"t": "Div", "c": []}, "invalid document structure"),
        (
            {"t": "Link", "c": [["", [], []], [], ["file://example.test/ref", ""]]},
            "unsafe file link",
        ),
        (
            {
                "t": "Cite",
                "c": [
                    [],
                    [
                        {
                            "t": "Link",
                            "c": [["", [], []], [], ["file://example.test/ref", ""]],
                        }
                    ],
                ],
            },
            None,
        ),
        ({"t": "Str", "c": "(missing?)"}, None),
    ],
)
def test_citeproc_receives_only_local_inputs_and_writer_rechecks_its_ast(
    tmp_path: Path, mocker, bibtex: bool, output_inline: dict, error: str | None
) -> None:
    marker = UUID(int=1)
    mocker.patch("markweave.conversion.citations.uuid4", return_value=marker)
    parsed = {
        "pandoc-api-version": [1, 23, 1],
        "meta": {
            "title": {"t": "MetaString", "c": "Saved title"},
            "csl": {"t": "MetaString", "c": "user selector"},
            "citation-abbreviations": {"t": "MetaString", "c": "https://example.test/"},
        },
        "blocks": [
            {
                "t": "Para",
                "c": [
                    {
                        "t": "Span",
                        "c": [[f"mw-cite-{marker.hex}-0", [], []], [{"t": "Space"}]],
                    }
                ],
            }
        ],
    }
    references = b'[{"id":"other","type":"book","title":"Other study"}]'
    checked = {
        **parsed,
        "meta": {},
        "blocks": [{"t": "Para", "c": [output_inline]}],
    }
    result = minimal_docx()
    process = mocker.Mock()
    process.wait.return_value = 0

    def ast(arguments):
        if "--to=csljson" in arguments:
            return references
        return json.dumps(checked if "--citeproc" in arguments else parsed).encode()

    def start(arguments, **options):
        workspace = options["cwd"]
        if "--to=csljson" in arguments:
            assert arguments[-8:] == [
                "+RTS",
                "-M128m",
                "-RTS",
                "--RTS",
                "--from=bibtex",
                "--to=csljson",
                "--sandbox",
                "references.bib",
            ]
        if "--citeproc" in arguments:
            assert arguments[-7:] == [
                "--from=json",
                "--to=json",
                "--sandbox",
                "--citeproc",
                "--bibliography=references.json",
                "--csl=style.csl",
                "document.json",
            ]
            assert (workspace / "style.csl").read_bytes() == b"approved style"
            assert json.loads(
                (workspace / "references.json").read_bytes()
            ) == json.loads(references)
            citeproc_input = json.loads((workspace / "document.json").read_bytes())
            assert citeproc_input["meta"] == {}
            assert citeproc_input["blocks"][0]["c"][0]["t"] == "Cite"
        if "--to=docx" in arguments:
            assert error is None
            assert "--citeproc" not in arguments
            rendered = json.loads((workspace / "cited.json").read_bytes())
            assert rendered["meta"]["title"]["c"] == "Saved title"
            assert "csl" not in rendered["meta"]
            assert "citation-abbreviations" not in rendered["meta"]
            (workspace / "output.docx").write_bytes(result)
        return process

    _mock_pandoc(mocker, start, ast=ast)
    approved = ApprovedMarkdown(
        "Text [@missing].",
        citations=CitationInputs(
            b"@book{other,title={Other study}}" if bibtex else references,
            bibtex,
            b"approved style",
        ),
    )
    warnings: list[str] = []
    if error is not None:
        with pytest.raises(ConversionError, match=error) as caught:
            converter(tmp_path).convert(approved, None, warnings=warnings)
        if output_inline["t"] == "Div":
            assert caught.value.code is ConversionErrorCode.PANDOC_FAILURE
            assert caught.value.detail is ConversionErrorDetail.INVALID_PANDOC_AST
        assert warnings == []
    else:
        assert converter(tmp_path).convert(approved, None, warnings=warnings) == result
        unlinked = output_inline["t"] == "Cite"
        assert warnings == (
            [LINKS_WARNING, MISSING_WARNING] if unlinked else [MISSING_WARNING]
        )
    assert not list(tmp_path.iterdir())


def minimal_docx() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("_rels/.rels", "<Relationships/>")
        archive.writestr("word/document.xml", "<document/>")
    return output.getvalue()


def converter(tmp_path: Path) -> PandocDocxConverter:
    return PandocDocxConverter(
        PandocConfig("pandoc", 5.0, 0.5, tmp_path),
        {
            "LANG": "host-dependent",
            "LC_ALL": "host-dependent",
            "PATH": "/approved/bin",
            "TZ": "host-dependent",
            "SECRET_VALUE": "must-not-pass",
        },
    )


@pytest.mark.unit
def test_adapter_uses_fixed_arguments_isolated_workspace_and_allowlisted_environment(
    tmp_path: Path, mocker
) -> None:
    reference = minimal_docx()
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments, **options):
        workspace = options["cwd"]
        assert isinstance(workspace, Path)

        (workspace / "output.docx").write_bytes(reference)
        if "--to=json" in arguments:
            assert options["stdout"] == subprocess.PIPE
            assert arguments == isolated_engine_command(
                [
                    "pandoc",
                    "+RTS",
                    "-M384m",
                    "-RTS",
                    "--RTS",
                    f"--from={PANDOC_READER}",
                    "--to=json",
                    "--sandbox",
                    str(workspace / "package/input.md"),
                ]
            )
            return process
        (workspace / "unresolved-cross-references").write_text("private-label")
        assert arguments == isolated_engine_command(
            [
                "pandoc",
                "+RTS",
                "-M384m",
                "-RTS",
                "--RTS",
                "--from=json",
                "--to=docx",
                f"--reference-doc={workspace / 'reference.docx'}",
                f"--resource-path={workspace / 'package'}",
                f"--output={workspace / 'output.docx'}",
                f"--lua-filter={Path('src/markweave/conversion/html_formatting.lua').resolve()}",
                f"--lua-filter={Path('src/markweave/conversion/cross_references.lua').resolve()}",
                f"--lua-filter={Path('src/markweave/conversion/page_breaks.lua').resolve()}",
                "--toc",
                "--toc-depth=2",
                "--number-sections",
                str(workspace / "document.json"),
            ]
        )
        assert options["shell"] is False
        assert options["start_new_session"] is True
        assert options["close_fds"] is True
        assert options["stdin"] is subprocess.DEVNULL
        assert options["stdout"] is subprocess.DEVNULL
        assert options["stderr"] is subprocess.DEVNULL
        assert set(options["env"]) == {
            "HOME",
            "LANG",
            "LC_ALL",
            "PATH",
            "TMPDIR",
            "TZ",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
        }
        assert "SECRET_VALUE" not in options["env"]
        assert options["env"]["LANG"] == "C.UTF-8"
        assert options["env"]["LC_ALL"] == "C.UTF-8"
        assert options["env"]["TZ"] == "UTC"
        return process

    popen = _mock_pandoc(mocker, start)
    warnings: list[str] = []
    result = converter(tmp_path).convert(
        ApprovedMarkdown("# Safe", document_options=DocumentOptions(True, 2, True)),
        reference,
        warnings=warnings,
    )
    assert warnings == ["Some cross-references could not be resolved."]
    assert result == reference
    assert popen.call_count == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
def test_adapter_uses_pandoc_default_when_reference_is_omitted(
    tmp_path: Path, mocker
) -> None:
    output = minimal_docx()
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments, **options):
        workspace = options["cwd"]
        assert not (workspace / "reference.docx").exists()
        assert not any(
            argument.startswith("--reference-doc=") for argument in arguments
        )

        (workspace / "output.docx").write_bytes(output)
        return process

    _mock_pandoc(mocker, start)
    assert converter(tmp_path).convert(ApprovedMarkdown("# Default"), None) == output


@pytest.mark.unit
def test_each_conversion_uses_a_distinct_cleaned_workspace(
    tmp_path: Path, mocker
) -> None:
    reference = minimal_docx()
    workspaces: list[Path] = []
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(_arguments, **options):
        workspace = options["cwd"]
        workspaces.append(workspace)

        (workspace / "output.docx").write_bytes(reference)
        return process

    _mock_pandoc(mocker, start)
    adapter = converter(tmp_path)
    adapter.convert(ApprovedMarkdown("# First"), reference)
    adapter.convert(ApprovedMarkdown("# Second"), reference)
    assert len(set(workspaces)) == 2
    assert all(not workspace.exists() for workspace in workspaces)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
def test_adapter_materializes_only_approved_package_resources(
    tmp_path: Path, mocker
) -> None:
    reference = minimal_docx()
    source = io.BytesIO()
    Image.new("RGB", (2, 2), "blue").save(source, format="PNG")
    png = normalize_image(PurePosixPath("image.png"), source.getvalue(), IMAGE_LIMITS)
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments, **options):
        workspace = options["cwd"]
        assert (workspace / "package/docs/readme.md").read_text() == (
            "![safe](<markweave-images/image-1.png>)"
        )
        assert (
            workspace / "package/docs/markweave-images/image-1.png"
        ).read_bytes() == png
        assert not (workspace / "package/assets/image.svg").exists()
        if "--to=json" in arguments:
            assert arguments[-1] == str(workspace / "package/docs/readme.md")
        else:
            assert f"--resource-path={workspace / 'package/docs'}" in arguments
            assert arguments[-1] == str(workspace / "document.json")

        (workspace / "output.docx").write_bytes(reference)
        return process

    _mock_pandoc(mocker, start)
    approved = ApprovedMarkdown(
        "![safe](../assets/image.svg)",
        entrypoint=PurePosixPath("docs/readme.md"),
        resources=(ApprovedResource(PurePosixPath("assets/image.svg"), png),),
        image_limits=IMAGE_LIMITS,
    )
    assert converter(tmp_path).convert(approved, reference) == reference
    assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
def test_reference_document_is_opaque_to_pandoc_adapter(tmp_path: Path, mocker) -> None:
    process = mocker.Mock()
    process.wait.return_value = 2

    def start(_arguments, **options):
        assert (options["cwd"] / "reference.docx").read_bytes() == b"opaque-reference"
        return process

    popen = _mock_pandoc(mocker, start)
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), b"opaque-reference")
    assert captured.value.code is ConversionErrorCode.PANDOC_FAILURE
    popen.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize("source", ["<script>bad()</script>", "Line one<br>Line two"])
def test_adapter_revalidates_approved_type_before_subprocess(
    tmp_path: Path, mocker, source: str
) -> None:
    popen = mocker.patch("markweave.conversion.pandoc.subprocess.Popen")
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown(source), b"opaque")
    assert captured.value.code is ConversionErrorCode.VALIDATION
    popen.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("ast", "detail"),
    [
        (b"secret invalid JSON", ConversionErrorDetail.INVALID_PANDOC_AST),
        (b"[]", ConversionErrorDetail.INVALID_PANDOC_AST),
        (b'{"blocks":{}}', ConversionErrorDetail.INVALID_PANDOC_AST),
        (b'{"blocks":[]}', ConversionErrorDetail.INVALID_PANDOC_AST),
        (b"]", ConversionErrorDetail.INVALID_PANDOC_AST),
        (b'{"blocks": []}}', ConversionErrorDetail.INVALID_PANDOC_AST),
        (
            b'{"pandoc-api-version":[],"meta":{},"blocks":[{"t":"Para","t":"Para"}]}',
            ConversionErrorDetail.INVALID_PANDOC_AST,
        ),
        (
            b'{"pandoc-api-version":[],"meta":{},"blocks":[{"t":"Link","c":[]}]}',
            ConversionErrorDetail.INVALID_PANDOC_AST,
        ),
        (
            b'{"pandoc-api-version":[],"meta":{},"blocks":[{"t":"RawBlock","c":["html","sample"]}]}',
            ConversionErrorDetail.RAW_HTML,
        ),
    ],
)
def test_adapter_rejects_reader_violations_before_invoking_writer(
    tmp_path: Path, mocker, ast: bytes, detail: ConversionErrorDetail
) -> None:
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments, **options):
        assert "--to=json" in arguments

        return process

    popen = _mock_pandoc(mocker, start, ast=ast)
    with pytest.raises(ConversionError) as caught:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), None)
    # Raw HTML comes from the source; a malformed AST is an engine fault.
    assert caught.value.code is (
        ConversionErrorCode.VALIDATION
        if detail is ConversionErrorDetail.RAW_HTML
        else ConversionErrorCode.PANDOC_FAILURE
    )
    assert caught.value.detail is detail
    assert "secret" not in str(caught.value)
    popen.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("ast", "limit"),
    [(EMPTY_PANDOC_AST, 16), (b"[" * 300, 2048)],
    ids=["size", "depth"],
)
def test_adapter_bounds_ast_read_before_invoking_writer(
    tmp_path: Path, mocker, ast: bytes, limit: int
) -> None:
    process = mocker.Mock(pid=4321)
    process.wait.return_value = 0
    process.poll.return_value = None

    def start(arguments, **options):
        assert "--to=json" in arguments

        return process

    popen = _mock_pandoc(mocker, start, ast=ast)
    killpg = mocker.patch("markweave.conversion.pandoc.os.killpg")
    adapter = PandocDocxConverter(
        PandocConfig("pandoc", 5.0, 0.5, tmp_path, ast_max_bytes=limit), {}
    )
    with pytest.raises(ConversionError, match="configured conversion limits") as caught:
        adapter.convert(ApprovedMarkdown("# Safe"), None)
    assert caught.value.code is ConversionErrorCode.VALIDATION
    assert caught.value.detail is None
    popen.assert_called_once()
    killpg.assert_called_once_with(4321, 15)


@pytest.mark.unit
@pytest.mark.parametrize("bibtex", [True, False])
def test_citation_capture_limits_report_the_affected_stage(
    tmp_path: Path, mocker, bibtex: bool
) -> None:
    mocker.patch("markweave.conversion.pandoc.MAX_NORMALIZED_BIBLIOGRAPHY_BYTES", 8)
    process = mocker.Mock(pid=4321)
    process.wait.return_value = 0
    process.poll.return_value = None
    _mock_pandoc(mocker, lambda *_args, **_options: process)
    killpg = mocker.patch("markweave.conversion.pandoc.os.killpg")
    adapter = PandocDocxConverter(
        PandocConfig(
            "pandoc", 5.0, 0.5, tmp_path, citation_ast_max_bytes=1024 if bibtex else 8
        ),
        {},
    )
    with pytest.raises(
        ConversionError,
        match="normalized BibTeX bibliography"
        if bibtex
        else "citation rendering limits",
    ) as captured:
        adapter.convert(
            ApprovedMarkdown(
                "See [@river].", citations=CitationInputs(b"", bibtex, b"")
            ),
            None,
        )
    assert captured.value.category == ("bibliography" if bibtex else "citations")
    killpg.assert_called_once_with(4321, 15)


@pytest.mark.unit
def test_citation_marking_checks_cancellation_before_pandoc(
    tmp_path: Path, mocker
) -> None:
    launch = mocker.patch("markweave.conversion.pandoc.subprocess.Popen")
    with pytest.raises(ConversionError, match="Pandoc conversion was interrupted"):
        converter(tmp_path).convert(
            ApprovedMarkdown(
                "See [@river].", citations=CitationInputs(b"[]", False, b"")
            ),
            None,
            cancellation_requested=lambda: True,
        )
    launch.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("citations", "message"),
    [(False, "configured conversion limits"), (True, "citation rendering limits")],
    ids=["reader", "citeproc"],
)
def test_ast_bounds_tell_malformed_output_from_depth_overrun(
    citations: bool, message: str
) -> None:
    def bounds() -> _AstBounds:
        if citations:
            return _AstBounds(8192, _citation_ast_limit_error)
        return _AstBounds(8192)

    deepest = bounds()
    deepest.consume(b"[" * _AST_MAX_DEPTH)
    with pytest.raises(ConversionError, match=message) as overrun:
        deepest.consume(b"[")
    assert overrun.value.code is ConversionErrorCode.VALIDATION
    assert overrun.value.detail is None

    unmatched = bounds()
    unmatched.consume(b"[]")
    with pytest.raises(ConversionError, match="invalid document structure") as caught:
        unmatched.consume(b"]")
    assert caught.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert caught.value.detail is ConversionErrorDetail.INVALID_PANDOC_AST


@pytest.mark.unit
def test_bibliography_bounds_keep_their_error_for_unmatched_delimiters() -> None:
    bounds = _AstBounds(
        8192, bibliography_normalization_limit, bibliography_normalization_limit
    )
    with pytest.raises(ConversionError, match="normalized BibTeX") as caught:
        bounds.consume(b"[]]")
    assert caught.value.category == "bibliography"
    assert caught.value.detail is None


@pytest.mark.unit
def test_ast_depth_checks_keep_string_escape_state_between_chunks() -> None:
    bounds = _AstBounds(8192)
    bounds.consume(b'{"meta":"sample \\')
    bounds.consume(b'"' + b"[" * 600 + b'"}')
    assert bounds.depth == 0
    assert not bounds.quoted


@pytest.mark.unit
def test_unavailable_pandoc_has_stable_content_free_error(
    tmp_path: Path, mocker
) -> None:
    mocker.patch(
        "markweave.conversion.pandoc.subprocess.Popen",
        side_effect=FileNotFoundError("sensitive path and input"),
    )
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("secret document"), minimal_docx())
    assert captured.value.code is ConversionErrorCode.PANDOC_UNAVAILABLE
    assert str(captured.value) == "Pandoc is unavailable."


@pytest.mark.unit
def test_launcher_missing_pandoc_exit_is_unavailable_and_content_free(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock()
    process.wait.return_value = ENGINE_UNAVAILABLE_EXIT_STATUS
    _mock_pandoc(mocker, lambda *_args, **_options: process)

    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("secret document"), minimal_docx())

    assert captured.value.code is ConversionErrorCode.PANDOC_UNAVAILABLE
    assert str(captured.value) == "Pandoc is unavailable."
    assert "secret document" not in str(captured.value)
    process.wait.assert_called_once()


@pytest.mark.unit
def test_nonzero_exit_has_stable_error(tmp_path: Path, mocker) -> None:
    process = mocker.Mock()
    process.wait.return_value = 23
    _mock_pandoc(mocker, lambda *_args, **_options: process)
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), minimal_docx())
    assert captured.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert str(captured.value) == "Pandoc conversion failed."


@pytest.mark.unit
@pytest.mark.parametrize("stage", ["reader", "writer", "bibtex"])
def test_heap_exhaustion_is_a_terminal_content_free_memory_limit(
    tmp_path: Path, mocker, stage: str
) -> None:
    status = 251

    def exit_status(arguments: list[str]) -> int:
        failing = {
            "reader": f"--from={PANDOC_READER}",
            "writer": "--to=docx",
            "bibtex": "--from=bibtex",
        }[stage]
        return status if failing in arguments else 0

    def start(arguments, **_options):
        process = mocker.Mock()
        process.wait.return_value = exit_status(arguments)
        return process

    def ast(arguments: list[str]) -> bytes:
        if exit_status(arguments):
            # A process killed by its heap cap leaves a truncated document.
            return b'{"pandoc-api-version":[1,23,'
        if "--to=csljson" in arguments:
            return b"[]"
        return EMPTY_PANDOC_AST

    _mock_pandoc(mocker, start, ast=ast)
    citations = (
        CitationInputs(b"@book{secret,title={Secret}}", True, b"style")
        if stage == "bibtex"
        else None
    )
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(
            ApprovedMarkdown("secret document", citations=citations), None
        )
    assert captured.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert captured.value.detail is ConversionErrorDetail.MEMORY_LIMIT
    assert str(captured.value) == (
        "The document needs more memory than this server allows. "
        "Split it or reduce repeated content."
    )
    assert not list(tmp_path.iterdir())


@pytest.mark.unit
def test_interrupted_pandoc_is_not_a_memory_limit(tmp_path: Path, mocker) -> None:
    # GHC exits with 252 when interrupted, which says nothing about memory.
    def start(arguments, **_options):
        process = mocker.Mock()
        process.wait.return_value = 252 if "--to=docx" in arguments else 0
        return process

    _mock_pandoc(mocker, start)
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("secret document"), None)
    assert captured.value.code is ConversionErrorCode.PANDOC_FAILURE
    assert captured.value.detail is not ConversionErrorDetail.MEMORY_LIMIT
    assert frozenset({251}) == GHC_HEAP_EXHAUSTED_STATUSES


@pytest.mark.unit
def test_every_adapter_call_carries_its_heap_cap(tmp_path: Path, mocker) -> None:
    calls: list[list[str]] = []
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments, **options):
        calls.append(arguments)
        if "--to=docx" in arguments:
            (options["cwd"] / "output.docx").write_bytes(minimal_docx())
        return process

    _mock_pandoc(
        mocker,
        start,
        ast=lambda arguments: (
            b"[]" if "--to=csljson" in arguments else EMPTY_PANDOC_AST
        ),
    )
    mocker.patch(
        "markweave.conversion.pandoc.read_bibliography",
        return_value=mocker.Mock(
            records=[], removed_links=False, csl_json=lambda: b"[]"
        ),
    )
    adapter = PandocDocxConverter(
        PandocConfig(
            "pandoc",
            5.0,
            0.5,
            tmp_path,
            writer_heap_bytes=300 * MIB,
            reader_heap_bytes=200 * MIB + 1,
        ),
        {},
    )
    adapter.convert(
        ApprovedMarkdown(
            "Text.", citations=CitationInputs(b"@book{a,title={A}}", True, b"style")
        ),
        None,
    )
    caps = {
        next(argument for argument in arguments if argument.startswith("--from")): (
            arguments[arguments.index("+RTS") : arguments.index("--RTS") + 1]
        )
        for arguments in calls
    }
    assert caps == {
        f"--from={PANDOC_READER}": ["+RTS", f"-M{200 * MIB + 1}", "-RTS", "--RTS"],
        "--from=bibtex": ["+RTS", "-M128m", "-RTS", "--RTS"],
        "--from=json": ["+RTS", "-M300m", "-RTS", "--RTS"],
    }
    for arguments in calls:
        # GHC would reopen runtime option parsing at a later bare ``+RTS``.
        assert "+RTS" not in arguments[arguments.index("--RTS") + 1 :]
    assert sum("--citeproc" in arguments for arguments in calls) == 1
    citeproc = next(arguments for arguments in calls if "--citeproc" in arguments)
    assert f"-M{200 * MIB + 1}" in citeproc


@pytest.mark.unit
def test_heap_arguments_use_mebibytes_when_exact() -> None:
    assert pandoc_heap_arguments(640 * MIB) == ["+RTS", "-M640m", "-RTS", "--RTS"]
    assert pandoc_heap_arguments(MIB + 1) == [
        "+RTS",
        f"-M{MIB + 1}",
        "-RTS",
        "--RTS",
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    "heap", [{"writer_heap_bytes": MIB - 1}, {"reader_heap_bytes": 384.0 * MIB}]
)
def test_heap_caps_fail_closed(heap: dict) -> None:
    with pytest.raises(ValueError, match="heap caps"):
        PandocConfig("pandoc", 1.0, 1.0, **heap)


@pytest.mark.unit
def test_invalid_output_has_stable_error(tmp_path: Path, mocker) -> None:
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(_arguments, **options):

        (options["cwd"] / "output.docx").write_bytes(b"invalid")
        return process

    _mock_pandoc(mocker, start)
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), minimal_docx())
    assert captured.value.code is ConversionErrorCode.INVALID_DOCX
    assert str(captured.value) == "Pandoc produced an invalid DOCX document."


@pytest.mark.unit
@pytest.mark.parametrize("failure_point", ["create", "prepare", "read", "cleanup"])
def test_workspace_failures_have_stable_content_free_error(
    tmp_path: Path, mocker, failure_point: str
) -> None:
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(_arguments, **options):

        (options["cwd"] / "output.docx").write_bytes(minimal_docx())
        return process

    _mock_pandoc(mocker, start)
    sensitive = OSError("sensitive workspace path and document")
    if failure_point == "create":
        mocker.patch(
            "markweave.conversion.pandoc.tempfile.TemporaryDirectory",
            side_effect=sensitive,
        )
    elif failure_point == "prepare":
        mocker.patch("markweave.conversion.pandoc.Path.mkdir", side_effect=sensitive)
    elif failure_point == "read":
        mocker.patch(
            "markweave.conversion.pandoc.Path.read_bytes", side_effect=sensitive
        )
    else:
        workspace = tmp_path / "cleanup-workspace"
        workspace.mkdir()
        temporary = mocker.Mock(name=str(workspace))
        temporary.name = str(workspace)
        temporary.cleanup.side_effect = sensitive
        mocker.patch(
            "markweave.conversion.pandoc.tempfile.TemporaryDirectory",
            return_value=temporary,
        )
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), minimal_docx())
    assert captured.value.code is ConversionErrorCode.WORKSPACE_FAILURE
    assert str(captured.value) == "The conversion workspace failed."


@pytest.mark.unit
def test_cleanup_failure_replaces_conversion_failure_with_workspace_error(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock()
    process.wait.return_value = 23
    _mock_pandoc(mocker, lambda *_args, **_options: process)
    workspace = tmp_path / "cleanup-workspace"
    workspace.mkdir()
    temporary = mocker.Mock(name=str(workspace))
    temporary.name = str(workspace)
    temporary.cleanup.side_effect = OSError("sensitive cleanup path")
    mocker.patch(
        "markweave.conversion.pandoc.tempfile.TemporaryDirectory",
        return_value=temporary,
    )
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), minimal_docx())
    assert captured.value.code is ConversionErrorCode.WORKSPACE_FAILURE
    assert str(captured.value) == "The conversion workspace failed."


@pytest.mark.unit
def test_timeout_terminates_then_kills_the_process_group(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock(pid=4321)
    process.wait.side_effect = [
        subprocess.TimeoutExpired("pandoc", 5.0),
        subprocess.TimeoutExpired("pandoc", 0.5),
        0,
    ]
    _mock_pandoc(mocker, lambda *_args, **_options: process)
    killpg = mocker.patch("markweave.conversion.pandoc.os.killpg")
    with pytest.raises(ConversionError) as captured:
        converter(tmp_path).convert(ApprovedMarkdown("# Safe"), minimal_docx())
    assert captured.value.code is ConversionErrorCode.PANDOC_TIMEOUT
    assert str(captured.value) == "Pandoc conversion timed out."
    assert killpg.call_args_list == [mocker.call(4321, 15), mocker.call(4321, 9)]
    assert process.wait.call_count == 3


@pytest.mark.unit
def test_active_cancellation_terminates_pandoc_process_group(
    tmp_path: Path, mocker
) -> None:
    process = mocker.Mock(pid=4321)
    process.wait.side_effect = [subprocess.TimeoutExpired("pandoc", 0.1), 0]
    _mock_pandoc(mocker, lambda *_args, **_options: process)
    killpg = mocker.patch("markweave.conversion.pandoc.os.killpg")
    cancelled = mocker.Mock(side_effect=(False, False, False, True))

    with pytest.raises(ConversionError, match="interrupted") as captured:
        converter(tmp_path).convert(
            ApprovedMarkdown("# Safe"),
            minimal_docx(),
            cancellation_requested=cancelled,
        )

    assert captured.value.code is ConversionErrorCode.PANDOC_FAILURE
    killpg.assert_called_once_with(4321, 15)
    assert process.wait.call_count == 2


@pytest.mark.unit
@pytest.mark.parametrize("probe_failure", [False, True])
def test_cancellable_wait_handles_expired_deadline_and_probe_failure(
    tmp_path: Path, mocker, probe_failure: bool
) -> None:
    process = mocker.Mock(pid=4321)
    process.poll.return_value = None
    _mock_pandoc(mocker, lambda *_args, **_options: process)
    mocker.patch("markweave.conversion.pandoc.time.monotonic", return_value=10.0)
    killpg = mocker.patch(
        "markweave.conversion.pandoc.os.killpg", side_effect=ProcessLookupError
    )
    probe = (
        mocker.Mock(side_effect=RuntimeError("probe failed"))
        if probe_failure
        else mocker.Mock(return_value=False)
    )

    expected = RuntimeError if probe_failure else ConversionError
    with pytest.raises(expected):
        converter(tmp_path).convert(
            ApprovedMarkdown("# Safe"),
            minimal_docx(),
            deadline_monotonic=9.0,
            cancellation_requested=probe,
        )
    killpg.assert_called_once_with(4321, 15)


@pytest.mark.unit
def test_adapter_without_host_path_and_invalid_workspace_are_explicit(
    tmp_path: Path, mocker
) -> None:
    reference = minimal_docx()
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(_arguments, **options):
        assert "PATH" not in options["env"]

        (options["cwd"] / "output.docx").write_bytes(reference)
        return process

    _mock_pandoc(mocker, start)
    adapter = PandocDocxConverter(PandocConfig("pandoc", 5.0, 0.5, tmp_path), {})
    assert adapter.convert(ApprovedMarkdown("# Safe"), reference) == reference

    with pytest.raises(ValueError, match="workspace root"):
        PandocConfig("pandoc", 5.0, 0.5, tmp_path / "missing")


@pytest.mark.unit
def test_worker_deadline_caps_pandoc_engine_timeout(tmp_path: Path, mocker) -> None:
    reference = minimal_docx()
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(_arguments, **options):

        (options["cwd"] / "output.docx").write_bytes(reference)
        return process

    _mock_pandoc(mocker, start)
    mocker.patch("markweave.conversion.pandoc.time.monotonic", return_value=10.0)

    assert (
        converter(tmp_path).convert(
            ApprovedMarkdown("# Safe"),
            reference,
            deadline_monotonic=11.25,
        )
        == reference
    )
    assert process.wait.call_args_list == [mocker.call(timeout=1.25)] * 2


@pytest.mark.unit
@pytest.mark.parametrize(
    "config",
    [
        ("", 1.0, 1.0),
        ("pandoc", 0.0, 1.0),
        ("pandoc", float("inf"), 1.0),
        ("pandoc", float("nan"), 1.0),
        ("pandoc", True, 1.0),
        ("pandoc", 1.0, 0.0),
    ],
)
def test_adapter_configuration_fails_closed(config: tuple[str, float, float]) -> None:
    with pytest.raises(ValueError):
        PandocConfig(*config)
