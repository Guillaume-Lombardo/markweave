"""Unit coverage for the explicit local mode of ``markweave convert``."""

from __future__ import annotations

import argparse
import errno
import io
import json
import os
import signal
import zipfile
from pathlib import Path
from typing import Any, ClassVar

import pytest
from markdown_it.rules_block import StateBlock

from markweave.cli import batch, watch
from markweave.cli.commands import conversions, local_conversion
from markweave.cli.commands.local_conversion import LocalInvocation
from markweave.cli.main import build_parser, main
from markweave.cli.output import OutputWriter
from markweave.cli.types import CommandContext, OutputFormat
from markweave.conversion import local as local_module
from markweave.conversion import markdown_blockquote
from markweave.conversion.engine_versions import (
    EngineObservation,
    EngineVersionStatus,
)
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.image_references import image_destinations
from markweave.conversion.local import (
    LocalConversionError,
    LocalConversionResult,
    LocalConverter,
    LocalOutput,
)
from markweave.conversion.local_settings import (
    LocalConfigurationError,
    LocalConversionSettings,
)
from markweave.jobs.models import SourceKind
from tests.settings import local_conversion_settings

pytestmark = pytest.mark.unit

PANDOC = EngineObservation("pandoc", "3.10.2", "3.10.2", EngineVersionStatus.PINNED)
OLD_PANDOC = EngineObservation(
    "pandoc", "3.10.2", "3.9.0", EngineVersionStatus.DIFFERENT
)


class FakeConverter:
    """Capture one local request and return or raise a configured outcome."""

    instances: ClassVar[list[FakeConverter]] = []
    outcome: ClassVar[Any] = None

    def __init__(self, settings: LocalConversionSettings) -> None:
        self.settings = settings
        self.requests: list[Any] = []
        self.options: dict[str, Any] = {}
        FakeConverter.instances.append(self)

    def convert(self, request: Any, **options: Any) -> LocalConversionResult:
        self.requests.append(request)
        self.options = options
        outcome = FakeConverter.outcome
        if callable(outcome):
            outcome = outcome(request, options)
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome is not None:
            return outcome
        return LocalConversionResult(
            {output: f"{output.value}-bytes".encode() for output in request.outputs},
            b'{"mode":"local"}',
            (PANDOC,),
        )


@pytest.fixture
def local(tmp_path: Path, mocker) -> Path:
    FakeConverter.instances = []
    FakeConverter.outcome = None
    mocker.patch.object(local_module, "LocalConverter", FakeConverter)
    mocker.patch.object(
        LocalConversionSettings,
        "load",
        return_value=local_conversion_settings(
            conversion_upload_max_bytes=64, conversion_upload_hard_max_bytes=64
        ),
    )
    (tmp_path / "out").mkdir()
    (tmp_path / "doc.md").write_text("# Local\n", encoding="utf-8")
    return tmp_path


def run(capsys, *arguments: str) -> tuple[int, str, str]:
    status = main(arguments)
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_help_documents_the_local_group_without_changing_remote_options() -> None:
    parser = build_parser()
    commands = next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    help_text = commands.choices["convert"].format_help()
    assert "local conversion (no server):" in help_text
    for option in (
        "--local",
        "--to FORMATS",
        "--template FILE",
        "-o, --output-dir",
        "--require-pinned",
        "--overwrite",
    ):
        assert option in help_text
    for option in ("--output", "--template-id", "--idempotency-key", "--profile"):
        assert option in help_text


def test_remote_convert_still_routes_to_the_http_handler() -> None:
    namespace = build_parser().parse_args(
        ("convert", "doc.md", "--output", "pdf", "--profile", "work")
    )
    assert namespace.command_handler is conversions._convert
    assert namespace.command_name.values == {
        "profile": "work",
        "output": "pdf",
        "retries": "0",
        "source": "doc.md",
    }


def test_local_docx_conversion_publishes_owner_only_outputs(
    local: Path, capsys
) -> None:
    status, out, err = run(
        capsys, "convert", str(local / "doc.md"), "--local", "-o", str(local / "out")
    )

    assert (status, err) == (0, "")
    assert (
        out == "Converted locally to doc.docx; traceability: doc.traceability.json.\n"
    )
    assert (local / "out" / "doc.docx").read_bytes() == b"docx-bytes"
    assert (local / "out" / "doc.traceability.json").read_bytes() == (
        b'{"mode":"local"}'
    )
    assert sorted(path.name for path in (local / "out").iterdir()) == [
        "doc.docx",
        "doc.traceability.json",
    ]
    assert (local / "out" / "doc.docx").stat().st_mode & 0o777 == 0o600
    request = FakeConverter.instances[0].requests[0]
    assert request.source == b"# Local\n"
    assert request.source_kind is SourceKind.MARKDOWN
    assert request.outputs == frozenset({LocalOutput.DOCX})
    assert request.template is None
    assert request.require_pinned is False
    assert FakeConverter.instances[0].options["deadline_monotonic"] is None


def test_local_json_output_reports_files_engines_and_warnings(
    local: Path, capsys, mocker
) -> None:
    (local / "t.docx").write_bytes(b"template")
    (local / "bundle.zip").write_bytes(b"PK\x03\x04archive")
    FakeConverter.outcome = lambda request, options: LocalConversionResult(
        {LocalOutput.DOCX: b"d", LocalOutput.PDF: b"pdf"},
        b"{}",
        (OLD_PANDOC,),
        ("Pandoc 3.9.0 differs from the approved pin 3.10.2.",),
    )
    monotonic = mocker.patch.object(local_conversion.time, "monotonic")
    monotonic.return_value = 10.0

    status, out, err = run(
        capsys,
        "--json",
        "--timeout",
        "30",
        "convert",
        str(local / "bundle.zip"),
        "--local",
        "--to",
        " PDF ,docx,pdf",
        "--template",
        str(local / "t.docx"),
        "--output-dir",
        str(local / "out"),
        "--require-pinned",
    )

    assert (status, err) == (0, "")
    assert json.loads(out) == {
        "engines": [
            {
                "actual_version": "3.9.0",
                "approved_version": "3.10.2",
                "name": "pandoc",
                "status": "different",
            }
        ],
        "engines_pinned": False,
        "manifest_file": "bundle.traceability.json",
        "mode": "local",
        "outputs": [
            {"bytes": 1, "file": "bundle.docx", "format": "docx"},
            {"bytes": 3, "file": "bundle.pdf", "format": "pdf"},
        ],
        "status": "succeeded",
        "warnings": ["Pandoc 3.9.0 differs from the approved pin 3.10.2."],
    }
    converter = FakeConverter.instances[0]
    request = converter.requests[0]
    assert request.source_kind is SourceKind.ARCHIVE
    assert request.template == b"template"
    assert request.require_pinned is True
    assert request.outputs == frozenset({LocalOutput.DOCX, LocalOutput.PDF})
    assert converter.options["deadline_monotonic"] == 40.0
    assert (local / "out" / "bundle.pdf").read_bytes() == b"pdf"


def test_human_warnings_go_to_stderr(local: Path, capsys) -> None:
    FakeConverter.outcome = LocalConversionResult(
        {LocalOutput.DOCX: b"d"},
        b"{}",
        (OLD_PANDOC,),
        ("Pandoc 3.9.0 differs from the approved pin 3.10.2.",),
    )
    status, out, err = run(
        capsys, "convert", str(local / "doc.md"), "--local", "-o", str(local / "out")
    )
    assert status == 0
    assert out.startswith("Converted locally")
    assert err == "warning: Pandoc 3.9.0 differs from the approved pin 3.10.2.\n"


def test_default_output_directory_is_the_current_directory(
    local: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(local / "out")
    status, _, _ = run(capsys, "convert", str(local / "doc.md"), "--local")
    assert status == 0
    assert (local / "out" / "doc.docx").is_file()


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("--to", "pdf"), "Local conversion options require --local."),
        (("-o", "out"), "Local conversion options require --local."),
        (("--local", "--profile", "work"), "--profile is not supported with --local."),
        (("--output", "pdf", "--local"), "--output is not supported with --local."),
        (
            ("--local", "--idempotency-key", "k"),
            "--idempotency-key is not supported with --local.",
        ),
        (("--local", "--to", "ppt"), "--to accepts a comma-separated list"),
        (("--local", "--to", "docx,,pdf"), "--to accepts a comma-separated list"),
    ],
)
def test_local_and_remote_options_cannot_be_mixed(
    local: Path, capsys, arguments: tuple[str, ...], message: str
) -> None:
    status, out, err = run(capsys, "convert", str(local / "doc.md"), *arguments)
    assert status == 2
    assert out == ""
    assert message in err
    assert FakeConverter.instances == []


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("doc.txt", "source_type_invalid"),
        (".md", "source_type_invalid"),
        ("doc\x07.md", "source_name_invalid"),
        (".hidden.md", "source_name_invalid"),
    ],
)
def test_source_names_are_validated(local: Path, capsys, name: str, code: str) -> None:
    status, _, err = run(
        capsys, "--json", "convert", str(local / name), "--local", "-o", str(local)
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == code


def test_unsafe_unavailable_empty_and_oversized_sources_are_refused(
    local: Path, capsys
) -> None:
    (local / "link.md").symlink_to(local / "doc.md")
    (local / "dir.md").mkdir()
    (local / "empty.md").write_bytes(b"")
    (local / "large.md").write_bytes(b"x" * 65)
    for name, code in (
        ("link.md", "source_unsafe"),
        ("dir.md", "source_unsafe"),
        ("missing.md", "source_unavailable"),
        ("empty.md", "source_empty"),
        ("large.md", "source_too_large"),
    ):
        status, _, err = run(
            capsys, "--json", "convert", str(local / name), "--local", "-o", str(local)
        )
        assert status == 1
        assert json.loads(err)["error"]["code"] == code, name
    assert FakeConverter.instances == []


def test_fifo_source_is_unsafe_without_blocking(local: Path, capsys) -> None:
    os.mkfifo(local / "pipe.md")
    status, _, err = run(
        capsys, "--json", "convert", str(local / "pipe.md"), "--local", "-o", str(local)
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "source_unsafe"


def test_template_must_be_a_bounded_regular_docx(local: Path, capsys) -> None:
    (local / "t.dotx").write_bytes(b"x")
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--template",
        str(local / "t.dotx"),
    )
    assert (status, json.loads(err)["error"]["code"]) == (1, "template_type_invalid")
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--template",
        str(local / "missing.docx"),
        "-o",
        str(local / "out"),
    )
    assert (status, json.loads(err)["error"]["code"]) == (1, "template_unavailable")


def test_configuration_errors_name_variables_only(local: Path, capsys, mocker) -> None:
    mocker.patch.object(
        LocalConversionSettings,
        "load",
        side_effect=LocalConfigurationError(
            ("MARKWEAVE_CONVERSION_MAX_FILES", "MARKWEAVE_TEMPLATE_MAX_ENTRIES")
        ),
    )
    status, _, err = run(capsys, "convert", str(local / "doc.md"), "--local")
    assert status == 1
    assert err == (
        "error: Local conversion configuration is missing or invalid: "
        "MARKWEAVE_CONVERSION_MAX_FILES, MARKWEAVE_TEMPLATE_MAX_ENTRIES.\n"
    )


def test_output_directory_must_be_an_existing_real_directory(
    local: Path, capsys
) -> None:
    (local / "linked").symlink_to(local / "out", target_is_directory=True)
    for target in ("missing", "linked", "doc.md"):
        status, _, err = run(
            capsys,
            "--json",
            "convert",
            str(local / "doc.md"),
            "--local",
            "-o",
            str(local / target),
        )
        assert status == 1
        assert json.loads(err)["error"]["code"] == "output_directory_invalid"
    assert FakeConverter.instances == []


def test_existing_outputs_are_refused_before_conversion(local: Path, capsys) -> None:
    (local / "out" / "doc.traceability.json").write_bytes(b"keep")
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_exists"
    assert FakeConverter.instances == []
    assert (local / "out" / "doc.traceability.json").read_bytes() == b"keep"
    assert not (local / "out" / "doc.docx").exists()


def test_overwrite_replaces_only_regular_files(local: Path, capsys) -> None:
    (local / "out" / "doc.docx").write_bytes(b"old")
    status, _, _ = run(
        capsys,
        "convert",
        str(local / "doc.md"),
        "--local",
        "--overwrite",
        "-o",
        str(local / "out"),
    )
    assert status == 0
    assert (local / "out" / "doc.docx").read_bytes() == b"docx-bytes"

    (local / "out" / "doc.docx").unlink()
    (local / "out" / "doc.docx").symlink_to(local / "doc.md")
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "--overwrite",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_unsafe"
    assert (local / "doc.md").read_text(encoding="utf-8") == "# Local\n"


def test_concurrent_destination_creation_is_not_overwritten(
    local: Path, capsys
) -> None:
    def create_concurrently(request: Any, options: Any) -> LocalConversionResult:
        (local / "out" / "doc.traceability.json").write_bytes(b"concurrent")
        return LocalConversionResult({LocalOutput.DOCX: b"d"}, b"{}", (PANDOC,))

    FakeConverter.outcome = create_concurrently
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_exists"
    assert sorted(path.name for path in (local / "out").iterdir()) == [
        "doc.traceability.json"
    ]
    assert (local / "out" / "doc.traceability.json").read_bytes() == b"concurrent"


def test_link_race_and_write_failures_leave_no_partial_outputs(
    local: Path, capsys, mocker
) -> None:
    original_link = os.link
    calls = {"count": 0}

    def racing_link(source: str, target: str, **options: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise FileExistsError(target)
        original_link(source, target, **options)

    mocker.patch.object(local_conversion.os, "link", side_effect=racing_link)
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_exists"
    assert list((local / "out").iterdir()) == []

    mocker.patch.object(local_conversion.os, "link", side_effect=OSError("full"))
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_write_failed"
    assert list((local / "out").iterdir()) == []


def test_temporary_output_creation_failure_is_safe(local: Path, capsys, mocker) -> None:
    original_open = os.open

    def failing_open(path: Any, flags: int, *args: Any, **options: Any) -> int:
        if str(path).startswith(".markweave-local-"):
            raise PermissionError(path)
        return original_open(path, flags, *args, **options)

    mocker.patch.object(local_conversion.os, "open", side_effect=failing_open)
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_write_failed"


def test_unreadable_destination_metadata_is_a_safe_failure(
    local: Path, capsys, mocker
) -> None:
    mocker.patch.object(
        local_conversion.os, "stat", side_effect=PermissionError("denied")
    )
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"]["code"] == "output_write_failed"


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (
            LocalConversionError(
                "engine_missing",
                "The required LibreOffice engine is missing or cannot run.",
            ),
            "engine_missing",
            "The required LibreOffice engine is missing or cannot run.",
        ),
        (
            ConversionError(
                ConversionErrorCode.VALIDATION, "Markdown input contains raw HTML."
            ),
            "validation",
            "Markdown input contains raw HTML.",
        ),
        (
            ConversionError(ConversionErrorCode.PDF_FAILURE, ""),
            "pdf_failure",
            "The local conversion failed.",
        ),
    ],
)
def test_conversion_failures_keep_stable_safe_errors(
    local: Path, capsys, error: Exception, code: str, message: str
) -> None:
    FakeConverter.outcome = error
    status, out, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert (status, out) == (1, "")
    assert json.loads(err) == {"error": {"code": code, "message": message}}
    assert list((local / "out").iterdir()) == []


def test_elapsed_global_timeout_is_reported_as_a_timeout(
    local: Path, capsys, mocker
) -> None:
    clock = iter((0.0, 5.0))
    mocker.patch.object(
        local_conversion.time, "monotonic", side_effect=lambda: next(clock)
    )
    FakeConverter.outcome = ConversionError(
        ConversionErrorCode.PANDOC_TIMEOUT, "Pandoc conversion timed out."
    )
    status, _, err = run(
        capsys,
        "--json",
        "--timeout",
        "1",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"] == {
        "code": "conversion_timeout",
        "message": "The local conversion timed out.",
    }


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_signals_cancel_cooperatively_and_restore_handlers(
    local: Path, capsys, signum: signal.Signals
) -> None:
    previous = signal.getsignal(signum)

    def interrupted(request: Any, options: Any) -> ConversionError:
        os.kill(os.getpid(), signum)
        assert options["cancellation_requested"]() is True
        return ConversionError(
            ConversionErrorCode.PANDOC_FAILURE, "Pandoc conversion was interrupted."
        )

    FakeConverter.outcome = interrupted
    status, _, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "doc.md"),
        "--local",
        "-o",
        str(local / "out"),
    )
    assert status == 1
    assert json.loads(err)["error"] == {
        "code": "conversion_cancelled",
        "message": "The local conversion was cancelled.",
    }
    assert signal.getsignal(signum) is previous
    assert list((local / "out").iterdir()) == []


def test_cancellation_after_successful_conversion_publishes_nothing(
    local: Path, capsys
) -> None:
    def cancelled_late(request: Any, options: Any) -> LocalConversionResult:
        os.kill(os.getpid(), signal.SIGTERM)
        return LocalConversionResult({LocalOutput.DOCX: b"d"}, b"{}", (PANDOC,))

    FakeConverter.outcome = cancelled_late
    status, _, err = run(
        capsys, "convert", str(local / "doc.md"), "--local", "-o", str(local / "out")
    )
    assert status == 1
    assert err == "error: The local conversion was cancelled.\n"
    assert list((local / "out").iterdir()) == []


def test_signal_handlers_are_not_installed_off_the_main_thread(mocker) -> None:
    mocker.patch.object(
        local_conversion.threading, "current_thread", return_value=object()
    )
    install = mocker.patch.object(batch.signal, "signal")
    with local_conversion._Cancellation() as cancelled:
        assert not cancelled.is_set()
    install.assert_not_called()


def test_invalid_positional_value_is_a_usage_error() -> None:
    namespace = build_parser().parse_args(("convert", "doc.md", "--local"))
    namespace.command_name.namespace.source = ""
    with pytest.raises(local_conversion.CliError) as captured:
        local_conversion._convert_locally(
            CommandContext(
                OutputFormat.HUMAN, non_interactive=True, timeout_seconds=None
            ),
            OutputWriter(OutputFormat.HUMAN),
            namespace.command_name,
        )
    assert captured.value.code == "invalid_request"
    assert local_conversion._formats(None) == ("docx",)
    with pytest.raises(local_conversion.CliError):
        local_conversion._formats(["docx"])


def _remote_only_parser() -> argparse.ArgumentParser:
    """The ``convert`` command exactly as registered before local mode existed."""
    parser = argparse.ArgumentParser(prog="markweave")
    conversions.register(parser.add_subparsers(dest="command"))
    return parser


def _parse(parser: argparse.ArgumentParser, *arguments: str) -> Any:
    try:
        return parser.parse_args(("convert", "doc.md", *arguments)).command_name
    except SystemExit as error:
        return ("exit", error.code)


_REMOTE_VALUES = {
    "--output": "pdf",
    "--presentation-dialect": "marp",
    "--slide-level": "2",
    "--template-id": "11111111-1111-4111-8111-111111111111",
    "--template-version-id": "22222222-2222-4222-8222-222222222222",
    "--idempotency-key": "key",
    "--retries": "1",
    "--profile": "work",
}


@pytest.mark.parametrize(
    ("option", "value"), sorted(_REMOTE_VALUES.items()), ids=sorted(_REMOTE_VALUES)
)
def test_every_remote_abbreviation_resolves_as_before_local_mode(
    option: str, value: str, capsys
) -> None:
    before, after = _remote_only_parser(), build_parser()
    for length in range(3, len(option) + 1):
        prefix = option[:length]
        if prefix == "--template":
            # Previously ambiguous; it is now the exact local option, which still
            # fails with usage status 2 without --local.
            assert isinstance(_parse(after, prefix, value), LocalInvocation)
            continue
        for arguments in ((prefix, value), (f"{prefix}={value}",)):
            expected = _parse(before, *arguments)
            actual = _parse(after, *arguments)
            if isinstance(expected, tuple):
                assert actual == expected, arguments
            else:
                assert isinstance(actual, conversions._Request), arguments
                assert actual.values == expected.values, arguments
    capsys.readouterr()


@pytest.mark.parametrize(
    ("arguments", "values"),
    [
        (("--out", "pdf"), {"output": "pdf"}),
        (("--o", "both"), {"output": "both"}),
        (("--r", "2"), {"retries": "2"}),
        (("--re", "0"), {"retries": "0"}),
    ],
)
def test_abbreviations_shared_with_local_options_stay_remote(
    arguments: tuple[str, ...], values: dict[str, str]
) -> None:
    namespace = build_parser().parse_args(("convert", "doc.md", *arguments))
    assert namespace.command_handler is conversions._convert
    assert values.items() <= namespace.command_name.values.items()


def test_local_options_accept_their_own_unambiguous_prefixes() -> None:
    namespace = build_parser().parse_args(
        ("convert", "doc.md", "--local", "--output-d", "out", "--req", "--ov")
    )
    local = namespace.command_name.namespace
    assert (local.local_output_dir, local.local_require_pinned) == ("out", True)
    assert local.local_overwrite is True


def test_local_batch_reports_collisions_and_invalid_sources_and_continues(
    local: Path, capsys, mocker
) -> None:
    mocker.patch.object(
        LocalConversionSettings, "load", return_value=local_conversion_settings()
    )
    (local / "duplicate.md").write_text("# First", encoding="utf-8")
    (local / "Duplicate.markdown").write_text("# Second", encoding="utf-8")
    (local / "empty.md").touch()
    (local / "link.md").symlink_to(local / "doc.md")
    (local / "nested").mkdir()
    (local / "nested" / "asset.mkd").write_text("![Image](photo.png)", encoding="utf-8")
    (local / "nested" / "photo.png").write_bytes(b"image")
    (local / "skip.txt").write_text("ignored", encoding="utf-8")

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "**" / "*"),
        "--batch",
        "--local",
        "--concurrency",
        "2",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (1, "")
    report = json.loads(stdout)
    assert (report["mode"], report["succeeded"], report["failed"]) == ("local", 2, 3)
    failures = {
        item["source"]: item["error"]["code"]
        for item in report["items"]
        if "error" in item
    }
    assert failures == {
        "Duplicate.markdown": "batch_output_collision",
        "duplicate.md": "batch_output_collision",
        "empty.md": "source_empty",
    }
    assert report["warnings"] == [
        {"path": "link.md", "message": "skipped: symbolic link"}
    ]
    assert {item.requests[0].source_kind for item in FakeConverter.instances} == {
        SourceKind.MARKDOWN,
        SourceKind.ARCHIVE,
    }
    assert (local / "out" / "asset.docx").read_bytes() == b"docx-bytes"


@pytest.mark.parametrize("packaging_cost", [0.3, 0.6])
def test_local_batch_shares_the_cpu_budget_with_packaging(
    local: Path, capsys, mocker, packaging_cost: float
) -> None:
    def scan_ahead(state: StateBlock, start: int, end: int, silent: bool) -> bool:
        if silent or not state.src.startswith(">", state.bMarks[start]):
            return False
        _ = state.eMarks[end - 1]
        state.line = start + 1
        return True

    def convert(request, **_options):
        image_destinations(request.source.decode())
        return LocalConversionResult({LocalOutput.DOCX: b"docx"}, b"{}", (PANDOC,))

    mocker.patch.object(local_module, "LocalConverter", LocalConverter)
    render = mocker.patch.object(LocalConverter, "_convert", side_effect=convert)
    mocker.patch.object(
        LocalConversionSettings,
        "load",
        return_value=local_conversion_settings(
            conversion_blockquote_timeout_seconds=0.5
        ),
    )
    mocker.patch.object(markdown_blockquote, "blockquote", scan_ahead)
    mocker.patch.object(
        markdown_blockquote,
        "thread_time",
        side_effect=[0, packaging_cost, 10, 10.3],
    )
    (local / "doc.md").write_text("> A private quotation.\n\nPlain text.\n")
    (local / "next.md").write_text("# A second document\n")

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    report = json.loads(stdout)
    assert (status, err, report["succeeded"], report["failed"]) == (1, "", 1, 1)
    error = report["items"][0]["error"]
    assert error["code"] == (
        "validation" if packaging_cost < 0.5 else "markdown_blockquote_complexity"
    )
    assert error["message"].startswith("[markdown_blockquote_complexity at 1]")
    assert "private quotation" not in error["message"]
    assert render.call_count == (2 if packaging_cost < 0.5 else 1)
    assert (local / "out" / "next.docx").read_bytes() == b"docx"


def test_local_batch_never_replaces_its_template(local: Path, capsys) -> None:
    reports = local / "reports"
    reports.mkdir()
    (local / "doc.md").rename(reports / "doc.md")
    template = local / "out" / "doc.docx"
    template.write_bytes(b"template")
    status, stdout, _ = run(
        capsys,
        "--json",
        "convert",
        str(reports),
        "--local",
        "--batch",
        "--template",
        str(template),
        "--overwrite",
        "-o",
        str(template.parent),
    )

    assert status == 1
    assert json.loads(stdout)["items"][0]["error"]["code"] == "output_input_conflict"
    assert template.read_bytes() == b"template"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (("--concurrency", "2"), ("invalid_request", 2)),
        (("--batch",), ("batch_empty", 1)),
        (("--batch", "-o", "missing"), ("output_directory_invalid", 1)),
        (("--watch",), ("invalid_request", 2)),
        (
            ("--watch", "-o", "sibling", "--template", "missing/external.docx"),
            ("template_unavailable", 1),
        ),
    ],
)
def test_local_batch_option_and_selection_errors(
    local: Path,
    capsys,
    monkeypatch,
    arguments: tuple[str, ...],
    expected: tuple[str, int],
) -> None:
    monkeypatch.chdir(local)
    (local / "inputs").mkdir()
    (local / "sibling").mkdir()
    status, stdout, err = run(
        capsys, "--json", "convert", "inputs", "--local", *arguments
    )

    assert (json.loads(err)["error"]["code"], status) == expected
    assert stdout == ""


def test_watch_invocation_packages_a_bibliography_and_reloads_template(
    local: Path, capsys, mocker
) -> None:
    mocker.patch.object(
        LocalConversionSettings, "load", return_value=local_conversion_settings()
    )
    FakeConverter.outcome = LocalConversionResult(
        {LocalOutput.DOCX: b"docx-bytes"},
        b'{"application_version":"fixture","mode":"local"}',
        (PANDOC,),
    )
    root = local / "drafts"
    root.mkdir()
    source = root / "report.md"
    source.write_text(
        "---\nbibliography: references.bib\n---\n\nSee [@note].", encoding="utf-8"
    )
    (root / "references.bib").write_text("@book{note,title={Sample}}", encoding="utf-8")
    template = local / "external-style.docx"
    template.write_bytes(b"first template")
    current = 0.0
    mocker.patch.object(watch.time, "monotonic", side_effect=lambda: current)
    original_wait = local_conversion.threading.Event.wait

    def advance(event, seconds=None):
        nonlocal current
        if seconds != watch._POLL_SECONDS:
            return original_wait(event, seconds)
        current += 0.25
        if current == 0.75:
            template.write_bytes(b"second template")
        if current == 1.5:
            event.set()
        return event.is_set()

    mocker.patch.object(local_conversion.threading.Event, "wait", new=advance)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(source),
        "--local",
        "--watch",
        "--template",
        str(template),
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    assert len(stdout.splitlines()) == 2
    assert [item.requests[0].template for item in FakeConverter.instances] == [
        b"first template",
        b"second template",
    ]
    assert all(
        item.requests[0].source_kind is SourceKind.ARCHIVE
        for item in FakeConverter.instances
    )
    assert (local / "out" / "report.docx").read_bytes() == b"docx-bytes"


def test_local_batch_rejects_in_tree_overwrite_before_touching_bibliography(
    local: Path, capsys, mocker
) -> None:
    bibliography = local / "doc.traceability.json"
    original = b'[{"id":"test","type":"book","title":"Test"}]'
    bibliography.write_bytes(original)
    (local / "references.md").write_text(
        "---\nbibliography: doc.traceability.json\n---\n\nSee [@test].",
        encoding="utf-8",
    )
    read = mocker.spy(local_conversion, "_local_source")

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "--overwrite",
        "-o",
        str(local),
    )

    assert (status, stdout) == (2, "")
    assert json.loads(err)["error"]["code"] == "invalid_request"
    assert bibliography.read_bytes() == original
    assert not (local / "doc.docx").exists()
    read.assert_not_called()


def test_watch_rejects_double_slash_alias_of_output_directory(
    local: Path, capsys
) -> None:
    template = local / "doc.docx"
    template.write_bytes(b"input template")
    status, out, err = run(
        capsys,
        "--json",
        "convert",
        f"/{local}",
        "--local",
        "--watch",
        "--template",
        str(template),
        "-o",
        str(local),
    )

    assert (status, out) == (2, "")
    assert json.loads(err)["error"]["code"] == "invalid_request"
    assert template.read_bytes() == b"input template"


def test_local_batch_cancellation_stops_reading_new_sources(
    local: Path, capsys, mocker
) -> None:
    (local / "next.md").write_text("# Later document", encoding="utf-8")
    read = mocker.spy(local_conversion, "_local_source")

    def interrupt(_request, _options):
        os.kill(os.getpid(), signal.SIGINT)
        return LocalConversionResult({LocalOutput.DOCX: b"d"}, b"{}", (PANDOC,))

    FakeConverter.outcome = interrupt
    status, out, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (1, "")
    assert [item["error"]["code"] for item in json.loads(out)["items"]] == [
        "conversion_cancelled",
        "conversion_cancelled",
    ]
    assert read.call_count == 1
    assert list((local / "out").iterdir()) == []


def test_local_batch_cancellation_while_loading_settings_prevents_source_read(
    local: Path, capsys, mocker
) -> None:
    cancellation = batch.Cancellation()
    mocker.patch.object(local_conversion, "_Cancellation", return_value=cancellation)
    read = mocker.spy(local_conversion, "_local_source")

    def interrupt():
        os.kill(os.getpid(), signal.SIGINT)
        assert cancellation.event.wait(3)
        return local_conversion_settings()

    mocker.patch.object(local_conversion, "_load_local_settings", side_effect=interrupt)
    status, stdout, _ = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert status == 1
    assert json.loads(stdout)["items"][0]["error"]["code"] == "conversion_cancelled"
    read.assert_not_called()


def test_local_batch_skips_same_device_bind_mount_and_accepts_it_as_root(
    local: Path, mocker, capsys
) -> None:
    mounted = local / "mounted"
    mounted.mkdir()
    (mounted / "external.md").write_text("# Mounted document", encoding="utf-8")
    (mounted / "nested").mkdir()
    (mounted / "nested" / "hidden.md").touch()

    def mount_id(descriptor: int) -> str:
        opened = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        return "nested-mount" if opened.is_relative_to(mounted) else "root-mount"

    mocker.patch.object(batch, "_mount_id", side_effect=mount_id)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    report = json.loads(stdout)
    assert (report["succeeded"], report["failed"]) == (1, 0)
    assert report["skipped_mounts"] == [
        {
            "path": "mounted",
            "message": "skipped: separate filesystem; run a batch with it as its own root",
        }
    ]
    assert not (local / "out" / "external.docx").exists()

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(mounted / "*.md"),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )
    assert (status, err) == (0, "")
    assert json.loads(stdout)["items"][0]["source"] == "external.md"
    assert (local / "out" / "external.docx").is_file()


def test_mount_warning_alone_succeeds_and_is_reported_once(
    local: Path, mocker, capsys
) -> None:
    (local / "doc.md").unlink()
    mount = local / "mounted"
    mount.mkdir()
    (mount / "foreign.md").touch()
    mocker.patch.object(
        batch,
        "_mount_id",
        side_effect=lambda fd: (
            "mounted" if Path(os.readlink(f"/proc/self/fd/{fd}")) == mount else "root"
        ),
    )

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    report = json.loads(stdout)
    assert (report["succeeded"], report["failed"], report["items"]) == (0, 0, [])
    assert [warning["path"] for warning in report["skipped_mounts"]] == ["mounted"]


def test_local_batch_preserves_template_after_its_directory_is_replaced(
    local: Path, mocker, capsys
) -> None:
    root = local / "input"
    root.mkdir()
    (local / "doc.md").rename(root / "doc.md")
    output = local / "out"
    template = output / "doc.docx"
    template.write_bytes(b"input model")
    previous = local / "moved"
    read_file = local_conversion._read_file

    def replace_parent(path, limit, kind, **kwargs):
        data = read_file(path, limit, kind, **kwargs)
        if kind == "template":
            output.rename(previous)
            output.mkdir()
        return data

    mocker.patch.object(local_conversion, "_read_file", side_effect=replace_parent)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(root),
        "--local",
        "--batch",
        "--overwrite",
        "--template",
        str(template),
        "-o",
        str(output),
    )

    assert (status, err) == (1, "")
    assert json.loads(stdout)["items"][0]["error"]["code"] == "output_input_conflict"
    assert (previous / template.name).read_bytes() == b"input model"
    assert not template.exists()


def test_markdown_assets_cannot_cross_the_mount_boundary(
    local: Path, mocker, capsys
) -> None:
    mount = local / "assets"
    mount.mkdir()
    (mount / "pixel.png").write_bytes(b"belongs to another filesystem")
    (local / "uses-mount.md").write_text("![Image](assets/pixel.png)", encoding="utf-8")
    mocker.patch.object(
        batch,
        "_mount_id",
        side_effect=lambda fd: (
            "mounted"
            if Path(os.readlink(f"/proc/self/fd/{fd}")).is_relative_to(mount)
            else "root"
        ),
    )

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "*.md"),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (1, "")
    report = json.loads(stdout)
    assert (report["succeeded"], report["failed"]) == (1, 1)
    assert [warning["path"] for warning in report["skipped_mounts"]] == ["assets"]
    assert report["items"][1]["error"]["code"] == "validation"
    assert (local / "out" / "doc.docx").is_file()


def test_local_source_becoming_a_mount_after_discovery_is_skipped(
    local: Path, mocker, capsys
) -> None:
    other = local / "other.md"
    other.write_text("# Other", encoding="utf-8")
    opened_source = False

    def mount_id(descriptor: int) -> str:
        nonlocal opened_source
        if Path(os.readlink(f"/proc/self/fd/{descriptor}")).name == "doc.md":
            if opened_source:
                return "new-mount"
            opened_source = True
        return "root"

    mocker.patch.object(batch, "_mount_id", side_effect=mount_id)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    report = json.loads(stdout)
    assert (report["succeeded"], report["failed"]) == (1, 0)
    assert report["items"][0] == {"source": "doc.md", "status": "skipped"}
    assert [warning["path"] for warning in report["skipped_mounts"]] == ["doc.md"]
    assert not (local / "out" / "doc.docx").exists()
    assert (local / "out" / "other.docx").is_file()


def test_local_batch_detects_an_output_alias_below_a_nonrecursive_glob(
    local: Path, mocker, capsys
) -> None:
    inputs = local / "input"
    team = inputs / "team"
    team.mkdir(parents=True)
    (local / "doc.md").rename(inputs / "doc.md")
    bibliography = team / "doc.traceability.json"
    bibliography.write_bytes(b"[]")
    output = local / "out"
    real_fstat = os.fstat

    def aliased_fstat(descriptor: int):
        if Path(os.readlink(f"/proc/self/fd/{descriptor}")) == output:
            return team.stat()
        return real_fstat(descriptor)

    mocker.patch.object(batch.os, "fstat", side_effect=aliased_fstat)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(inputs / "*.md"),
        "--local",
        "--batch",
        "--overwrite",
        "-o",
        str(output),
    )

    assert (status, stdout) == (2, "")
    assert json.loads(err)["error"]["code"] == "output_input_conflict"
    assert bibliography.read_bytes() == b"[]"
    assert list(output.iterdir()) == []


def test_local_batch_refuses_replacements_if_alias_scan_is_incomplete(
    local: Path, mocker, capsys
) -> None:
    inputs = local / "input"
    inputs.mkdir()
    (local / "doc.md").rename(inputs / "doc.md")
    (inputs / "uninspected").mkdir()
    real_open = os.open

    def exhausted(path, flags, *args, **kwargs):
        if path == "uninspected":
            raise OSError(errno.EMFILE, "file descriptor limit")
        return real_open(path, flags, *args, **kwargs)

    mocker.patch.object(batch.os, "open", side_effect=exhausted)
    source_read = mocker.spy(local_conversion, "_local_source")
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(inputs),
        "--local",
        "--batch",
        "--overwrite",
        "-o",
        str(local / "out"),
    )

    assert status == 1
    assert json.loads(stdout)["warnings"] == [
        {"path": "uninspected", "message": "skipped: unreadable directory"},
    ]
    assert json.loads(err)["error"]["code"] == "output_input_boundary_unavailable"
    source_read.assert_not_called()
    assert list((local / "out").iterdir()) == []


def test_unreadable_source_becoming_a_mount_after_discovery_is_skipped(
    local: Path, mocker, capsys
) -> None:
    real_open = os.open
    mounted = False

    def deny_read(path, flags, *args, **kwargs):
        nonlocal mounted
        if path == "doc.md" and not flags & os.O_PATH:
            mounted = True
            raise PermissionError(errno.EACCES, "cannot read mounted source")
        return real_open(path, flags, *args, **kwargs)

    def mount_id(descriptor: int) -> str:
        opened = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        return "late-mount" if mounted and opened.name == "doc.md" else "root"

    mocker.patch.object(batch.os, "open", side_effect=deny_read)
    mocker.patch.object(batch, "_mount_id", side_effect=mount_id)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    report = json.loads(stdout)
    assert (report["succeeded"], report["failed"]) == (0, 0)
    assert report["items"] == [{"source": "doc.md", "status": "skipped"}]
    assert [warning["path"] for warning in report["skipped_mounts"]] == ["doc.md"]


def test_batch_resolves_symlinked_parent_and_output(local: Path, capsys) -> None:
    root = local / "documents"
    root.mkdir()
    (local / "doc.md").rename(root / "doc.md")
    alias = local / "documents-alias"
    alias.symlink_to(root, target_is_directory=True)
    output = local / "output-alias"
    output.symlink_to(local / "out", target_is_directory=True)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(alias / "*.md"),
        "--local",
        "--batch",
        "-o",
        str(output),
    )
    assert (status, err) == (0, "")
    assert json.loads(stdout)["items"][0]["source"] == "doc.md"
    assert (local / "out" / "doc.docx").is_file()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("html", ("html",)),
        ("ODT, html", ("html", "odt")),
        ("odt,pdf,html,docx", ("docx", "pdf", "html", "odt")),
    ],
)
def test_local_formats_include_html_and_odt_in_stable_order(
    value: str, expected: tuple[str, ...]
) -> None:
    assert local_conversion._formats(value) == expected


def _archive_members(content: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def test_local_batch_packages_shared_assets_and_rejects_escapes(
    local: Path, capsys, mocker
) -> None:
    mocker.patch.object(
        LocalConversionSettings, "load", return_value=local_conversion_settings()
    )
    root = local / "tree"
    (root / "docs" / "a").mkdir(parents=True)
    (root / "docs" / "shared").mkdir()
    (root / "docs" / "shared" / "logo.png").write_bytes(b"\x89PNG shared")
    (root / "docs" / "a" / "report.md").write_text(
        "![Logo](../shared/logo.png)", encoding="utf-8"
    )
    (root / "escape.md").write_text("![Doc](../doc.md.png)", encoding="utf-8")
    (local / "doc.md.png").write_bytes(b"\x89PNG outside")
    (root / "docs" / "linked").mkdir()
    (root / "docs" / "linked" / "logo.png").symlink_to(local / "doc.md.png")
    (root / "docs" / "a" / "link.md").write_text(
        "![Link](../linked/logo.png)", encoding="utf-8"
    )

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(root),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (1, "")
    items = {item["source"]: item for item in json.loads(stdout)["items"]}
    assert items["docs/a/report.md"]["status"] == "succeeded"
    assert items["escape.md"]["error"]["message"] == (
        "Referenced asset '../doc.md.png' is outside the batch root. Move it inside "
        "the batch root or select a batch root that contains it."
    )
    assert items["docs/a/link.md"]["error"]["message"] == (
        "Referenced asset '../linked/logo.png' reaches a symbolic link, which batch "
        "conversion does not follow."
    )
    (converter,) = FakeConverter.instances
    assert converter.requests[0].source_kind is SourceKind.ARCHIVE
    assert _archive_members(converter.requests[0].source) == {
        "markweave-directory-1/document.md": b"![Logo](../shared/logo.png)",
        "shared/logo.png": b"\x89PNG shared",
    }


def test_local_batch_reports_a_literal_pattern_match(local: Path, capsys) -> None:
    (local / "inputs").mkdir()
    (local / "inputs" / "*.md").write_text("# Literal", encoding="utf-8")
    (local / "inputs" / "other.md").write_text("# Other", encoding="utf-8")

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "inputs" / "*.md"),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    report = json.loads(stdout)
    assert [item["source"] for item in report["items"]] == ["*.md"]
    assert report["warnings"] == [{"path": "*.md", "message": batch.LITERAL_MATCH}]


def test_local_batch_explains_an_empty_literal_match(local: Path, capsys) -> None:
    (local / "inputs").mkdir()
    (local / "inputs" / "*.txt").touch()

    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(local / "inputs" / "*.txt"),
        "--local",
        "--batch",
        "-o",
        str(local / "out"),
    )

    assert (status, stdout) == (1, "")
    assert json.loads(err)["error"] == {
        "code": "batch_empty",
        "message": "No Markdown or ZIP inputs matched the batch selection. "
        "The pattern matched an existing path literally.",
    }


def test_watch_reconverts_a_document_when_its_shared_asset_changes(
    local: Path, capsys, mocker
) -> None:
    mocker.patch.object(
        LocalConversionSettings, "load", return_value=local_conversion_settings()
    )
    root = local / "drafts [v1]"
    (root / "docs").mkdir(parents=True)
    (root / "shared").mkdir()
    shared = root / "shared" / "logo.png"
    shared.write_bytes(b"\x89PNG first")
    (root / "docs" / "report.md").write_text(
        "![Logo](../shared/logo.png)", encoding="utf-8"
    )
    current = 0.0
    mocker.patch.object(watch.time, "monotonic", side_effect=lambda: current)
    original_wait = local_conversion.threading.Event.wait

    def advance(event, seconds=None):
        nonlocal current
        if seconds != watch._POLL_SECONDS:
            return original_wait(event, seconds)
        current += 0.25
        if current == 0.75:
            shared.write_bytes(b"\x89PNG second, longer")
        if current == 1.5:
            event.set()
        return event.is_set()

    mocker.patch.object(local_conversion.threading.Event, "wait", new=advance)
    status, stdout, err = run(
        capsys,
        "--json",
        "convert",
        str(root),
        "--local",
        "--watch",
        "-o",
        str(local / "out"),
    )

    assert (status, err) == (0, "")
    reports = [json.loads(line) for line in stdout.splitlines()]
    assert reports[0]["warnings"] == [{"path": ".", "message": batch.LITERAL_MATCH}]
    assert [
        _archive_members(item.requests[0].source)["shared/logo.png"]
        for item in FakeConverter.instances
    ] == [b"\x89PNG first", b"\x89PNG second, longer"]
