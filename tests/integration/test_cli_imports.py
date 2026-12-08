"""Import-boundary coverage for the lightweight command-line package."""

from __future__ import annotations

import subprocess
import sys

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.light_coverage]


def test_cli_help_and_version_do_not_import_server_or_optional_backends() -> None:
    """The lightweight console surface leaves optional dependencies unloaded."""
    script = """
import sys
import markweave
from markweave.cli.main import main
for arguments in (("--version",), ("--help",)):
    try:
        main(arguments)
    except SystemExit as error:
        if error.code != 0:
            raise
for forbidden in (
    "markdown_it",
    "yaml",
    "PIL",
    "markweave.conversion.image_references",
    "markweave.app",
    "markweave.config",
    "markweave.recovery",
    "markweave.recovery_manifest",
    "boto3",
    "botocore",
    "pydantic",
    "mcp",
    "psycopg",
    "sqlalchemy",
    "fastapi",
):
    if forbidden in sys.modules:
        raise SystemExit(f"unexpected eager import: {forbidden}")
"""
    result = subprocess.run(
        (sys.executable, "-I", "-c", script),
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_standalone_recovery_imports_do_not_load_s3_dependencies() -> None:
    """The shared SQLite recovery path remains importable without the S3 SDK."""
    script = """
import sys
import markweave.recovery_adapters
import markweave.recovery_service
for forbidden in ("boto3", "botocore"):
    if forbidden in sys.modules:
        raise SystemExit(f"unexpected eager S3 import: {forbidden}")
"""
    result = subprocess.run(
        (sys.executable, "-I", "-c", script),
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "module",
    [
        "markweave.mcp.limits",
        "markweave.mcp.files",
        "markweave.mcp.server",
        "markweave.cli.commands.mcp",
    ],
)
def test_mcp_and_cli_modules_import_first_without_a_cycle(module: str) -> None:
    """Each side imports in a fresh interpreter; the CLI loads only the MCP limits."""
    script = f"""
import importlib
import sys
importlib.import_module({module!r})
if {module!r} in ("markweave.cli.commands.mcp", "markweave.mcp.limits"):
    for forbidden in ("mcp", "markweave.mcp.files", "markweave.mcp.server"):
        if forbidden in sys.modules:
            raise SystemExit(f"unexpected eager import: {{forbidden}}")
if {module!r} == "markweave.mcp.limits":
    # The package root loads only its version metadata.
    allowed = {{"markweave.mcp", "markweave.mcp.limits", "markweave.version"}}
    loaded = {{name for name in sys.modules if name.startswith("markweave.")}}
    if loaded - allowed:
        raise SystemExit(f"limits are not neutral: {{sorted(loaded - allowed)}}")
"""
    result = subprocess.run(
        (sys.executable, "-I", "-c", script),
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
