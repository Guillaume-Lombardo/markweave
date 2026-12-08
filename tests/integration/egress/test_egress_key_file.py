"""Exercise the egress key reader with real filesystem entries."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("fifo", [False, True], ids=["regular-file", "fifo"])
def test_key_file_type_is_checked_without_waiting_for_a_writer(
    tmp_path: Path, fifo: bool
) -> None:
    path = tmp_path / "key"
    if fifo:
        os.mkfifo(path, mode=0o600)
    else:
        path.write_text(bytes(range(32)).hex() + "\n", encoding="ascii")
        path.chmod(0o600)

    result = subprocess.run(
        (
            sys.executable,
            "-c",
            """\
import sys
from markweave.egress.secrets import SecretError, read_key_file

try:
    key = read_key_file(sys.argv[1], "Webhook")
except SecretError as error:
    sys.exit(str(error))
assert key == bytes(range(32))
""",
            str(path),
        ),
        capture_output=True,
        check=False,
        text=True,
        timeout=5,
    )

    if fifo:
        assert result.returncode == 1
        assert result.stderr == "Webhook secret key file must be a regular file\n"
    else:
        assert result.returncode == 0, result.stderr
