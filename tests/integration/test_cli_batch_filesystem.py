"""Exercise batch asset packaging across a real Linux mount boundary."""

from pathlib import Path

import pytest

from markweave.cli.batch import InputMounts, OpenDirectory
from markweave.cli.markdown_package import (
    PackageError,
    batch_asset_scope,
    package_markdown,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_linux]


def test_batch_packaging_rejects_an_asset_beneath_the_proc_mount() -> None:
    # The kernel mounts /proc separately. Reject it before opening the asset itself.
    with OpenDirectory("/") as root:
        mounts = InputMounts(root)
        with pytest.raises(PackageError) as raised:
            package_markdown(
                root,
                b"![Logo](proc/logo.png)",
                check_asset=lambda fd, asset: mounts.check(fd, Path(asset)),
            )

    assert raised.value.code == "validation"
    assert raised.value.message == (
        "Referenced asset 'proc/logo.png' is on a separate filesystem."
    )
    assert [warning["path"] for warning in mounts.warnings()] == ["proc"]


def test_batch_packaging_rejects_a_shared_asset_beneath_the_proc_mount() -> None:
    # A shared asset reached through ``..`` keeps the batch mount boundary.
    with OpenDirectory("/") as root:
        mounts = InputMounts(root)
        with (
            OpenDirectory(Path("etc"), root=root, mounts=mounts) as directory,
            pytest.raises(PackageError) as raised,
        ):
            package_markdown(
                directory,
                b"![Logo](../proc/logo.png)",
                check_asset=lambda fd, asset: mounts.check(fd, Path(asset)),
                scope=batch_asset_scope(Path("etc/doc.md"), root, mounts),
            )

    assert raised.value.message == (
        "Referenced asset '../proc/logo.png' is on a separate filesystem."
    )
    assert [warning["path"] for warning in mounts.warnings()] == ["proc"]
