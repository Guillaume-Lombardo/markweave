"""Register the optional stdio MCP server without importing its dependencies."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

from markweave.cli.credentials import resolve_credentials
from markweave.cli.errors import CliError
from markweave.cli.profiles import ProfileStore

if TYPE_CHECKING:
    from markweave.cli.output import OutputWriter
    from markweave.cli.types import CommandContext

# The MCP package imports this module's package, so this module must not
# import ``markweave.mcp`` before the command runs.
DEFAULT_DOWNLOAD_MAX_BYTES = 256 * 1024 * 1024


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser("mcp", help="Serve conversion tools over MCP stdio.")
    parser.add_argument("--profile", default="default", help="CLI connection profile.")
    parser.add_argument(
        "--allow-dir",
        action="append",
        default=[],
        type=Path,
        help="Permit file access inside this directory instead of the working directory. Repeatable.",
    )
    parser.add_argument(
        "--max-download-bytes",
        type=int,
        default=DEFAULT_DOWNLOAD_MAX_BYTES,
        help=f"Limit each result download to this many bytes (default: {DEFAULT_DOWNLOAD_MAX_BYTES}).",
    )
    parser.set_defaults(command_handler=_run)


def _run(
    context: CommandContext, _writer: OutputWriter, options: argparse.Namespace
) -> None:
    if options.max_download_bytes <= 0:
        raise CliError(
            "download_limit_invalid", "--max-download-bytes must be positive."
        )
    try:
        from markweave.mcp.server import serve  # noqa: PLC0415 - optional dependency
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        raise CliError(
            "mcp_extra_required", "Install markweave[mcp] to run the MCP server."
        ) from None

    store = ProfileStore()
    profile = resolve_credentials(store.load(options.profile), context.token_file)
    if profile.api_token is None:
        raise CliError("api_token_required", "The MCP server requires an API token.")
    protected_paths = [store.profile_directory]
    if context.token_file is not None:
        protected_paths.append(context.token_file)
    serve(
        profile,
        options.allow_dir,
        context.timeout_seconds,
        protected_paths=protected_paths,
        max_download_bytes=options.max_download_bytes,
    )
