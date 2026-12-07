"""Verify shutdown of the running final-image OIDC claims helper."""

import os
import subprocess

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.requires_podman]


def test_oidc_claims_helper_exits_within_two_seconds_of_sigterm() -> None:
    container = os.environ["MARKWEAVE_E2E_OIDC_CLAIMS_CONTAINER"]
    subprocess.run(
        ["podman", "kill", "--signal", "TERM", container],
        check=True,
        capture_output=True,
        timeout=5,
    )
    try:
        result = subprocess.run(
            ["podman", "wait", "--interval", "50ms", container],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("The OIDC claims helper did not exit within 2 seconds of SIGTERM.")
    assert result.stdout.strip() == "0", "The OIDC claims helper did not exit cleanly."
