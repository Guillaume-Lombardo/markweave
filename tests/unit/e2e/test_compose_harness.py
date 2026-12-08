"""Exercise the Compose runners' EXIT traps with real temporary directories."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts/e2e"


@pytest.mark.unit
@pytest.mark.requires_linux
@pytest.mark.parametrize(
    "runner", ["run-compose-simple.sh", "run-compose-podman-insecure.sh"]
)
@pytest.mark.parametrize("replacement", ["none", "directory", "symlink"])
def test_compose_exit_cleans_only_its_owned_directory(
    tmp_path: Path, runner: str, replacement: str
) -> None:
    temporary_root = tmp_path / "alternate temporary root"
    temporary_root.mkdir()
    sibling = temporary_root / "markweave-e2e.sibling"
    sibling.mkdir()
    sibling_marker = sibling / "keep"
    sibling_marker.write_text("sibling", encoding="utf-8")

    repository = tmp_path / "repository"
    (repository / "scripts").mkdir(parents=True)
    (repository / "scripts/e2e").symlink_to(SCRIPTS, target_is_directory=True)
    for compose_file in ("compose.yaml", "compose.simple.yaml", "compose.podman.yaml"):
        (repository / compose_file).touch()
    recorded_directory = tmp_path / "owned-directory"
    quickstart = repository / "scripts/quickstart-simple.sh"
    quickstart.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == up ]]; then
  owned_directory="${XDG_STATE_HOME%/state}"
  printf '%s\\n' "$owned_directory" >"$OWNED_DIRECTORY_RECORD"
  printf 'runner data' >"$owned_directory/artifact"
  if [[ "$REPLACEMENT" != none ]]; then
    mv -- "$owned_directory" "$owned_directory.original"
    case "$REPLACEMENT" in
      directory)
        mkdir -- "$owned_directory"
        printf 'replacement' >"$owned_directory/keep"
        ;;
      symlink)
        ln -s -- "$SIBLING_DIRECTORY" "$owned_directory"
        ;;
    esac
  fi
  exit 23
fi
""",
        encoding="utf-8",
    )
    quickstart.chmod(0o755)
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    for name, command in (
        ("docker", "exit 0"),
        ("podman", 'if [ "$1" = unshare ]; then shift; exec "$@"; fi'),
        ("uv", "printf '12345\\n'"),
    ):
        stub = bin_directory / name
        stub.write_text(f"#!/bin/sh\n{command}\n", encoding="utf-8")
        stub.chmod(0o755)

    result = subprocess.run(
        ["bash", str(SCRIPTS / runner)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        cwd=repository,
        env={
            "PATH": f"{bin_directory}{os.pathsep}{os.defpath}",
            "TMPDIR": str(temporary_root),
            "OWNED_DIRECTORY_RECORD": str(recorded_directory),
            "REPLACEMENT": replacement,
            "SIBLING_DIRECTORY": str(sibling),
        },
    )

    owned_directory = Path(recorded_directory.read_text(encoding="utf-8").strip())
    assert owned_directory.parent == temporary_root
    assert sibling_marker.read_text(encoding="utf-8") == "sibling"
    if replacement == "none":
        assert result.returncode == 23, result.stderr
        assert list(temporary_root.iterdir()) == [sibling]
    else:
        assert result.returncode == 1, result.stderr
        assert f"Preserving harness directory: {owned_directory}" in result.stderr
    if replacement == "directory":
        assert "Refusing a harness directory whose identity changed." in result.stderr
        assert list(owned_directory.iterdir()) == [owned_directory / "keep"]
        assert (owned_directory / "keep").read_text(encoding="utf-8") == "replacement"
    elif replacement == "symlink":
        assert "Refusing to run from an unexpected harness directory." in result.stderr
        assert owned_directory.is_symlink()
        assert owned_directory.readlink() == sibling
    assert owned_directory.name.startswith("markweave-e2e.")
