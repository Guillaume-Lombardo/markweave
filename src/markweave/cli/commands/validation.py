"""Validate Markdown sources locally without loading a conversion engine."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from markweave.cli.commands.local_conversion import _read_file
from markweave.cli.errors import CliError
from markweave.cli.types import ExitCode
from markweave.conversion.source_format import (
    INVALID_ENCODING,
    MARKDOWN_SUFFIXES,
    decode_markdown,
)

if TYPE_CHECKING:
    import argparse

    from markweave.cli.output import OutputWriter
    from markweave.cli.types import CommandContext

# Match the standalone quickstart's per-source limit for local validation.
MAX_SOURCE_BYTES = 1_000_000


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the validation command used by pre-commit."""
    parser = subparsers.add_parser(
        "validate", help="Validate Markdown without converting."
    )
    parser.add_argument("sources", type=Path, nargs="+", metavar="SOURCE")
    parser.add_argument(
        "--strict", action="store_true", help="Fail on validation warnings."
    )
    parser.set_defaults(command_handler=_validate)


def _validate(
    context: CommandContext, writer: OutputWriter, namespace: argparse.Namespace
) -> ExitCode:
    from markweave.conversion.errors import ConversionError  # noqa: PLC0415

    try:
        from markweave.conversion.markdown_blockquote import (  # noqa: PLC0415
            configured_blockquote_limits,
        )
        from markweave.conversion.validation import validate_markdown  # noqa: PLC0415
    except ImportError:
        raise CliError(
            "validation_unavailable",
            "Markdown validation requires 'markweave[server]'.",
        ) from None

    try:
        limits = configured_blockquote_limits()
    except ConversionError as error:
        raise CliError(error.category, str(error)) from None
    results = []
    errors = []
    with limits:
        for path in namespace.sources:
            try:
                if path.suffix.casefold() not in MARKDOWN_SUFFIXES:
                    raise CliError(
                        "source_type_invalid", "The source must be a Markdown file."
                    )
                text = decode_markdown(_read_file(path, MAX_SOURCE_BYTES, "source"))
                checked = validate_markdown(
                    text, strict=namespace.strict, allow_local_images=True
                )
            except UnicodeError:
                errors.append(
                    CliError("markdown_encoding", f"{str(path)!r}: {INVALID_ENCODING}")
                )
            except ConversionError as error:
                errors.append(CliError(error.category, f"{str(path)!r}: {error}"))
            except CliError as error:
                errors.append(CliError(error.code, f"{str(path)!r}: {error.message}"))
            else:
                for warning in checked.warnings:
                    writer.warning(f"{str(path)!r}: {warning}")
                results.append({"path": str(path), "warnings": list(checked.warnings)})
    if errors:
        writer.errors(errors)
        return ExitCode.FAILURE
    writer.success(f"Validated {len(results)} Markdown file(s).", {"files": results})
    return ExitCode.SUCCESS
