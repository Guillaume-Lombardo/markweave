"""Deterministic watch and HTTP backoff coverage."""

from __future__ import annotations

import io
import json
from pathlib import Path, PurePosixPath
from threading import Barrier, Event, Lock

import pytest

from markweave.cli import batch, batch_http, watch
from markweave.cli.commands.conversion_http import ConversionHttpResponse
from markweave.cli.errors import CliError
from markweave.cli.local_outputs import OutputIdentities
from markweave.cli.output import OutputWriter
from markweave.cli.types import ExitCode, OutputFormat

pytestmark = pytest.mark.unit


def test_batch_worker_count_is_bounded_and_report_is_ordered() -> None:
    barrier = Barrier(2, timeout=5)
    lock = Lock()
    running = 0
    peak = 0

    def convert(path: Path) -> dict:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        barrier.wait()
        with lock:
            running -= 1
        return {"converted": path.name}

    paths = [Path(f"{index}.md") for index in range(6)]
    results = batch.convert_batch(paths, convert, workers=2, cancelled=Event())
    assert peak == 2
    assert [item["source"] for item in results] == [path.name for path in paths]


def test_an_unexpected_document_error_is_reported_without_aborting_the_batch() -> None:
    def convert(path: Path) -> dict:
        if path.name == "first.md":
            raise RuntimeError("Private details")
        return {"converted": True}

    failed, succeeded = batch.convert_batch(
        [Path("first.md"), Path("second.md")], convert, workers=1, cancelled=Event()
    )
    assert failed["error"] == {
        "code": "internal_error",
        "message": "An internal error occurred.",
    }
    assert succeeded["status"] == "succeeded"


def test_retry_after_is_shared_and_never_extends_a_document_deadline(mocker) -> None:
    current = 0.0

    def sleep(seconds: float) -> None:
        nonlocal current
        current += seconds

    mocker.patch.object(batch_http.time, "monotonic", side_effect=lambda: current)
    cancelled = Event()
    mocker.patch.object(cancelled, "wait", side_effect=sleep)
    backoff = batch_http.ServerBackoff(cancelled)
    limited = ConversionHttpResponse(429, headers={"retry-after": "7"})
    queue_full = ConversionHttpResponse(503, headers={"retry-after": "3"})
    success = ConversionHttpResponse(202)
    send = mocker.Mock(return_value=limited)
    assert backoff.request(5, send) is limited
    assert send.call_count == 1
    with pytest.raises(CliError, match="timed out"):
        backoff.request(6, send)
    assert send.call_count == 1
    send.side_effect = [queue_full, success]
    assert backoff.request(12, send) is success
    assert current == 10
    assert [call.args[0] for call in send.call_args_list] == [5, 5, 2]


@pytest.mark.parametrize(
    ("status", "header", "expected"),
    [
        (429, "unexpected", None),
        (429, "0", 1),
        (429, None, None),
        (200, "7", None),
        (429, "Thu, 01 Jan 1970 00:00:15 GMT", 5),
        (429, "Thu, 01 Jan 1970 00:00:15 -0000", 5),
    ],
)
def test_retry_after_parses_http_dates_and_seconds(
    mocker, status, header, expected
) -> None:
    mocker.patch.object(batch_http.time, "time", return_value=10)
    headers = {"retry-after": header} if header is not None else {}
    assert (
        batch_http._retry_delay(ConversionHttpResponse(status, headers=headers))
        == expected
    )


def test_watch_debounces_changes_and_retries_when_missing_asset_appears(
    tmp_path: Path, mocker
) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    source = tree / "doc.md"
    source.write_text("one", encoding="utf-8")
    asset = tree / "pixel.png"
    irrelevant = tree / "unused.png"
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    out = io.StringIO()
    writer = OutputWriter(OutputFormat.JSON, stdout=out)
    cancelled = Event()
    current = 0.0
    attempts: list[tuple[str, bytes | None]] = []

    def advance(_seconds: float) -> None:
        nonlocal current
        current += 0.25
        if current == 0.75:
            irrelevant.write_bytes(b"ignored")
        elif current == 1.0:
            asset.symlink_to(outside)
        elif current == 1.25:
            asset.unlink()
            asset.write_bytes(b"image")
        elif current == 2.0:
            source.write_text("two", encoding="utf-8")
        elif current == 2.25:
            source.write_text("three", encoding="utf-8")
        elif current == 3.0:
            cancelled.set()

    def convert(
        path: Path, observe: watch.AssetObserver, published: OutputIdentities
    ) -> dict:
        assert path == Path("doc.md")
        assert bool(published) is (len(attempts) >= 2)
        observe([PurePosixPath("pixel.png")])
        item = (
            source.read_text(encoding="utf-8"),
            asset.read_bytes() if asset.is_file() else None,
        )
        attempts.append(item)
        if item[1] is None:
            raise CliError("validation", "The image is missing.")
        published["doc.docx"] = (1, 1, 1, 1)
        return {"converted": True}

    mocker.patch.object(watch.time, "monotonic", side_effect=lambda: current)
    mocker.patch.object(cancelled, "wait", side_effect=advance)
    selection = batch.Selection.parse(str(tree / "**" / "*.md"))
    with batch.OpenDirectory(tree) as root:
        assert (
            watch.watch(
                selection, root, writer, cancelled, convert, workers=1, template=None
            )
            == ExitCode.FAILURE
        )

    assert attempts == [("one", None), ("one", b"image"), ("three", b"image")]
    assert [
        (item["succeeded"], item["failed"])
        for item in map(json.loads, out.getvalue().splitlines())
    ] == [(0, 1), (1, 0), (1, 0)]


def test_watch_does_not_follow_replaced_root_or_symlinked_subdirectories(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "inside.md").touch()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.md").touch()
    (root / "link").symlink_to(outside, target_is_directory=True)
    selection = batch.Selection.parse(str(root))

    with batch.OpenDirectory(root) as directory:
        root.rename(tmp_path / "renamed")
        root.symlink_to(outside, target_is_directory=True)
        assert selection.sources(directory) == [Path("inside.md")]
        assert batch.fingerprint(directory, Path("link/outside.md")) is None
        assert batch.fingerprint(directory, Path("outside.md")) is None


def test_human_summary_includes_the_job_id_after_a_wait_failure() -> None:
    out = io.StringIO()
    writer = OutputWriter(OutputFormat.HUMAN, stdout=out)
    result = {
        "source": "doc.md",
        "status": "failed",
        "job_id": "job-1",
        "error": {"code": "wait_timeout", "message": "The job timed out."},
    }
    assert batch.report(writer, [result], mode="http") == ExitCode.FAILURE
    assert (
        out.getvalue()
        == "'doc.md': The job timed out. (job job-1)\n0 succeeded, 1 failed.\n"
    )


def test_mount_policy_skips_a_different_device_and_deduplicates_warnings(
    tmp_path: Path, mocker
) -> None:
    child = tmp_path / "mount"
    child.mkdir()
    with batch.OpenDirectory(tmp_path) as root, batch.OpenDirectory(child) as mounted:
        mounts = batch.InputMounts(root)
        stat_result = batch.os.fstat(mounted)
        device = mocker.Mock(st_dev=stat_result.st_dev + 1)
        mocker.patch.object(batch.os, "fstat", return_value=device)
        for _ in range(2):
            with pytest.raises(batch.SeparateFilesystem):
                mounts.check(mounted, Path("mount"))
        assert [warning["path"] for warning in mounts.warnings()] == ["mount"]
        assert mounts.warnings() == []
