"""Verify helper shutdown from the final-image harness's browser OIDC phase."""

import os
import subprocess
import time

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.requires_podman]


def test_oidc_claims_helper_exits_within_two_seconds_of_sigterm() -> None:
    container = os.environ["MARKWEAVE_E2E_OIDC_CLAIMS_CONTAINER"]
    deadline = time.monotonic() + 2
    try:
        subprocess.run(
            ["podman", "kill", "--signal", "TERM", container],
            check=True,
            capture_output=True,
            timeout=2,
        )
        result = subprocess.run(
            ["podman", "wait", "--interval", "50ms", container],
            check=True,
            capture_output=True,
            text=True,
            timeout=deadline - time.monotonic(),
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            "The OIDC claims helper did not exit within 2 seconds of SIGTERM.",
            pytrace=False,
        )
    exit_code = result.stdout.strip()
    assert exit_code == "0", f"The OIDC claims helper exited with code {exit_code!r}."
