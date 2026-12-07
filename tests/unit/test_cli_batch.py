"""Deterministic watch and HTTP backoff coverage."""

from __future__ import annotations

import errno
import io
import json
import os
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
        device = mocker.Mock(st_dev=stat_result.st_dev + 1, st_mode=stat_result.st_mode)
        mocker.patch.object(batch.os, "fstat", return_value=device)
        for _ in range(2):
            with pytest.raises(batch.SeparateFilesystem):
                mounts.check(mounted, Path("mount"))
        assert [warning["path"] for warning in mounts.warnings()] == ["mount"]
        assert mounts.warnings() == []


def test_discovery_skips_vanished_entries_and_warns_when_capped(
    tmp_path: Path, mocker
) -> None:
    visible = tmp_path / "visible.md"
    visible.touch()
    (tmp_path / "gone").mkdir()
    (tmp_path / "nested" / "deep").mkdir(parents=True)
    (tmp_path / "nested" / "deep" / "skip.md").touch()
    original_open = os.open

    def open_path(path, flags, *args, **kwargs):
        if path == "gone":
            raise FileNotFoundError(errno.ENOENT, "removed after listing")
        return original_open(path, flags, *args, **kwargs)

    mocker.patch.object(batch.os, "open", side_effect=open_path)
    mocker.patch.object(batch, "_MAX_SCAN_DEPTH", 1)
    selection = batch.Selection.parse(str(tmp_path))
    with batch.OpenDirectory(tmp_path) as root:
        mounts = batch.InputMounts(root)
        assert selection.sources(root, mounts) == [Path(visible.name)]
        assert mounts.notices() == [
            {"path": "nested/deep", "message": "skipped: directory depth limit"}
        ]


def test_batch_root_error_does_not_mask_failed_stdout(tmp_path: Path) -> None:
    selection = batch.Selection.parse(str(tmp_path))

    def fail(_root: int) -> ExitCode:
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        batch.with_selection(selection, fail)


def test_human_batch_report_escapes_server_warning_controls() -> None:
    err = io.StringIO()
    writer = OutputWriter(OutputFormat.HUMAN, stdout=io.StringIO(), stderr=err)
    batch.report(
        writer,
        [
            {
                "source": "doc.md",
                "status": "succeeded",
                "result": {"warnings": ["line\n\x1b[31m"]},
            }
        ],
        mode="http",
    )
    assert err.getvalue() == "warning: 'doc.md': line\\n\\x1b[31m\n"


def test_watch_recovers_from_an_incomplete_scan(tmp_path: Path, mocker) -> None:
    source = tmp_path / "doc.md"
    source.touch()
    selection = batch.Selection.parse(str(tmp_path))
    current = 0.0
    cancellation = Event()
    out = io.StringIO()

    def advance(seconds: float) -> None:
        nonlocal current
        current += seconds
        if current >= 1.0:
            cancellation.set()

    mocker.patch.object(watch.time, "monotonic", side_effect=lambda: current)
    mocker.patch.object(cancellation, "wait", side_effect=advance)
    boundary = CliError(
        "output_input_boundary_unavailable", "Cannot verify the input tree."
    )
    mocker.patch.object(
        batch.Selection, "sources", side_effect=[boundary, *[[Path("doc.md")]] * 3]
    )
    with batch.OpenDirectory(tmp_path) as root:
        assert (
            watch.watch(
                selection,
                root,
                OutputWriter(OutputFormat.JSON, stdout=out),
                cancellation,
                lambda *_args: {"verified": True},
                workers=1,
                template=None,
                mounts=batch.InputMounts(root),
            )
            == ExitCode.SUCCESS
        )

    warning, converted = map(json.loads, out.getvalue().splitlines())
    assert warning["warnings"] == [
        {
            "path": ".",
            "message": "skipped: output safety check incomplete for this watch cycle",
        }
    ]
    assert converted["items"][0]["source"] == "doc.md"


def test_nonreplacing_discovery_warns_and_continues_after_unreadable_directory(
    tmp_path: Path, mocker
) -> None:
    (tmp_path / "blocked").mkdir()
    (tmp_path / "visible.md").touch()
    original = os.scandir

    def scan(directory):
        if Path(os.readlink(f"/proc/self/fd/{directory}")).name == "blocked":
            raise OSError(errno.EMFILE, "descriptor limit")
        return original(directory)

    mocker.patch.object(batch.os, "scandir", side_effect=scan)
    with batch.OpenDirectory(tmp_path) as root:
        mounts = batch.InputMounts(root)
        assert batch.Selection.parse(str(tmp_path)).sources(root, mounts) == [
            Path("visible.md")
        ]
        assert mounts.notices() == [
            {"path": "blocked", "message": "skipped: unreadable directory"}
        ]


def test_watch_reports_when_asset_tracking_is_capped(tmp_path: Path, mocker) -> None:
    (tmp_path / "doc.md").touch()
    cancellation = Event()
    current = 0.0
    stdout = io.StringIO()

    def advance(seconds: float) -> None:
        nonlocal current
        current += seconds

    def convert(_path, observe, _published):
        observe([PurePosixPath("one.png"), PurePosixPath("two.png")])
        cancellation.set()
        return {}

    mocker.patch.object(watch, "_MAX_TRACKED_ASSETS", 1)
    mocker.patch.object(watch.time, "monotonic", side_effect=lambda: current)
    mocker.patch.object(cancellation, "wait", side_effect=advance)
    spy = mocker.spy(watch, "fingerprint")
    with batch.OpenDirectory(tmp_path) as root:
        assert (
            watch.watch(
                batch.Selection.parse(str(tmp_path)),
                root,
                OutputWriter(OutputFormat.JSON, stdout=stdout),
                cancellation,
                convert,
                workers=1,
                template=None,
                mounts=batch.InputMounts(root),
            )
            == ExitCode.SUCCESS
        )

    paths = [call.args[1] for call in spy.call_args_list]
    assert Path("one.png") in paths and Path("two.png") not in paths
    assert json.loads(stdout.getvalue())["warnings"] == [
        {"path": "doc.md", "message": "watch: referenced asset tracking limit reached"}
    ]


def test_replacement_rescans_if_a_directory_is_renamed_after_listing(
    tmp_path: Path, mocker
) -> None:
    root = tmp_path / "input"
    original = root / "old"
    original.mkdir(parents=True)
    (root / "visible.md").touch()
    real_open = os.open

    def open_path(path, flags, *args, **kwargs):
        if path == "old" and kwargs.get("dir_fd") is not None:
            original.rename(root / "new")
        return real_open(path, flags, *args, **kwargs)

    selection = batch.Selection.parse(str(root / "*.md"))
    with (
        batch.OpenDirectory(root) as directory,
        batch.OpenDirectory(original) as output,
    ):
        mounts = batch.InputMounts(directory, output=output)
        mocker.patch.object(batch.os, "open", side_effect=open_path)
        with pytest.raises(CliError) as raised:
            selection.sources(directory, mounts)
    assert raised.value.code == "output_input_conflict"


def test_replacement_suspends_writes_if_rescan_is_still_unstable(
    tmp_path: Path, mocker
) -> None:
    root = tmp_path / "input"
    (root / "unstable").mkdir(parents=True)
    output = tmp_path / "out"
    output.mkdir()
    real_open = os.open

    def unstable_open(path, flags, *args, **kwargs):
        if path == "unstable":
            raise FileNotFoundError(errno.ENOENT, "removed after listing")
        return real_open(path, flags, *args, **kwargs)

    selection = batch.Selection.parse(str(root))
    with batch.OpenDirectory(root) as directory, batch.OpenDirectory(output) as target:
        mounts = batch.InputMounts(directory, output=target)
        mocker.patch.object(batch.os, "open", side_effect=unstable_open)
        with pytest.raises(CliError) as raised:
            selection.sources(directory, mounts)
    assert raised.value.code == "output_input_boundary_unavailable"
    assert mounts.notices() == [
        {"path": "unstable", "message": "skipped: directory changed during discovery"}
    ]


def test_glob_resolves_symlink_before_parent_component(tmp_path: Path) -> None:
    root = tmp_path / "typed"
    elsewhere = tmp_path / "real [documents]"
    root.mkdir()
    (elsewhere / "nested").mkdir(parents=True)
    (root / "wrong.md").touch()
    (elsewhere / "correct.md").touch()
    (root / "linked").symlink_to(elsewhere / "nested", target_is_directory=True)
    assert batch.Selection.parse(str(elsewhere)).root == elsewhere

    selection = batch.Selection.parse(str(root / "linked" / ".." / "*.md"))
    assert selection.root == elsewhere
    with batch.OpenDirectory(selection.root) as directory:
        assert selection.sources(directory) == [Path("correct.md")]


def test_existing_literal_path_takes_precedence_over_glob(tmp_path: Path) -> None:
    literal = tmp_path / "report[1].md"
    expanded = tmp_path / "report1.md"
    literal.touch()
    expanded.touch()

    with batch.OpenDirectory(tmp_path) as directory:
        assert batch.Selection.parse(str(literal)).sources(directory) == [
            Path(literal.name)
        ]
        literal.unlink()
        literal.symlink_to("missing.md")
        assert batch.Selection.parse(str(literal)).sources(directory) == []
        literal.unlink()
        assert batch.Selection.parse(str(literal)).sources(directory) == [
            Path(expanded.name)
        ]


def test_batch_escapes_human_failures_and_preserves_json_error() -> None:
    result = {
        "source": "doc.md",
        "status": "failed",
        "error": {"code": "job_failed", "message": "line\n\x1b[31m"},
    }
    human = io.StringIO()
    machine = io.StringIO()
    batch.report(OutputWriter(OutputFormat.HUMAN, stdout=human), [result], mode="http")
    batch.report(OutputWriter(OutputFormat.JSON, stdout=machine), [result], mode="http")

    assert human.getvalue() == "'doc.md': line\\n\\x1b[31m\n0 succeeded, 1 failed.\n"
    assert json.loads(machine.getvalue())["items"] == [result]


def test_glob_normalizes_wildcard_parent_components(tmp_path: Path) -> None:
    root = tmp_path / "input"
    root.mkdir()
    (root / "report.md").touch()
    (tmp_path / "above.md").touch()
    for pattern, expected in (
        (root / "*" / ".." / "*.md", "report.md"),
        (root / "*" / ".." / ".." / "*.md", "above.md"),
        (root / "*" / "..", "report.md"),
    ):
        selection = batch.Selection.parse(str(pattern))
        with batch.OpenDirectory(selection.root) as directory:
            assert selection.sources(directory) == [Path(expected)]


def test_literal_match_of_a_pattern_like_path_is_reported(
    tmp_path: Path, monkeypatch
) -> None:
    star = tmp_path / "*.md"
    star.write_text("# Literal", encoding="utf-8")
    (tmp_path / "other.md").touch()
    (tmp_path / "docs [draft]").mkdir()
    notice = {"path": "*.md", "message": batch.LITERAL_MATCH}

    selection = batch.Selection.parse(str(star))
    assert selection.literal == Path("*.md")
    assert selection.notices() == [notice]
    with batch.OpenDirectory(selection.root) as directory:
        assert selection.sources(directory) == [Path("*.md")]
    assert batch.Selection.parse(str(tmp_path / "docs [draft]")).notices() == [
        {"path": ".", "message": batch.LITERAL_MATCH}
    ]
    assert batch.Selection.parse(str(tmp_path / "o*.md")).notices() == []
    assert batch.Selection.parse(str(tmp_path / "other.md")).notices() == []
    monkeypatch.chdir(tmp_path / "docs [draft]")
    (tmp_path / "docs [draft]" / "plain.md").touch()
    assert batch.Selection.parse("plain.md").notices() == []
    assert batch.Selection.parse(".").notices() == []


def test_empty_literal_selection_explains_the_literal_match(tmp_path: Path) -> None:
    (tmp_path / "*.txt").touch()
    selection = batch.Selection.parse(str(tmp_path / "*.txt"))

    assert batch.no_sources(selection).message == (
        "No Markdown or ZIP inputs matched the batch selection. "
        "The pattern matched an existing path literally."
    )
    assert batch.no_sources().message == (
        "No Markdown or ZIP inputs matched the batch selection."
    )


def test_human_report_shows_the_literal_match_notice() -> None:
    out = io.StringIO()
    err = io.StringIO()
    batch.report(
        OutputWriter(OutputFormat.HUMAN, stdout=out, stderr=err),
        [],
        mode="local",
        notices=[{"path": "*.md", "message": batch.LITERAL_MATCH}],
    )

    assert err.getvalue() == f"warning: '*.md': {batch.LITERAL_MATCH}\n"


def test_watch_reconverts_when_a_shared_asset_changes(tmp_path: Path, mocker) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "shared").mkdir()
    source = tmp_path / "docs" / "doc.md"
    source.write_text("![Logo](../shared/logo.png)", encoding="utf-8")
    asset = tmp_path / "shared" / "logo.png"
    asset.write_bytes(b"first")
    cancelled = Event()
    current = 0.0
    seen: list[bytes] = []

    def advance(_seconds: float) -> None:
        nonlocal current
        current += 0.25
        if current == 1.0:
            asset.write_bytes(b"second, longer")
        elif current == 2.0:
            cancelled.set()

    def convert(path: Path, observe: watch.AssetObserver, _published) -> dict:
        assert path == Path("docs/doc.md")
        observe([PurePosixPath("shared/logo.png")])
        seen.append(asset.read_bytes())
        return {}

    mocker.patch.object(watch.time, "monotonic", side_effect=lambda: current)
    mocker.patch.object(cancelled, "wait", side_effect=advance)
    with batch.OpenDirectory(tmp_path) as root:
        assert (
            watch.watch(
                batch.Selection.parse(str(tmp_path / "*" / "*.md")),
                root,
                OutputWriter(OutputFormat.JSON, stdout=io.StringIO()),
                cancelled,
                convert,
                workers=1,
                template=None,
                mounts=batch.InputMounts(root),
            )
            == ExitCode.SUCCESS
        )

    assert seen == [b"first", b"second, longer"]
