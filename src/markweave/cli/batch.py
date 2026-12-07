"""Filesystem selection and reporting shared by CLI batch conversion modes."""

from __future__ import annotations

import errno
import glob
import os
import re
import signal
import stat
import sys
import threading
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from markweave.cli.errors import CliError
from markweave.cli.output import OutputWriter
from markweave.cli.types import ExitCode
from markweave.conversion.source_format import MARKDOWN_SUFFIXES

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_SOURCE_SUFFIXES = MARKDOWN_SUFFIXES | {".zip"}
_MAX_SCAN_DEPTH = 64
_VANISHED = {errno.ENOENT, errno.ENOTDIR}
_BOUNDARY_UNAVAILABLE = "output_input_boundary_unavailable"
_UNREADABLE_DIRECTORY = "skipped: unreadable directory"
_INCOMPLETE_SCAN = "Cannot verify that the output directory is outside the input tree."


def absolute_path(path: str | Path) -> Path:
    """Normalize Linux's equivalent single- and double-slash roots."""
    return Path("/" + os.path.abspath(path).lstrip("/"))


def resolved_path(path: str | Path) -> Path:
    """Resolve operator-selected paths once before opening their descriptors."""
    return absolute_path(os.path.realpath(path))


class Cancellation:
    """Turn SIGINT and SIGTERM into cooperative cancellation in workers."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self._previous: dict[int, Any] = {}

    def __enter__(self) -> threading.Event:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                self._previous[signum] = signal.signal(signum, self._request)
        return self.event

    def __exit__(self, *exception: object) -> None:
        while self._previous:
            signum, handler = self._previous.popitem()
            signal.signal(signum, handler)

    def _request(self, signum: int, frame: object) -> None:
        del signum, frame
        self.event.set()


def cancelled_error() -> CliError:
    return CliError("conversion_cancelled", "The batch conversion was cancelled.")


def checkpoint(cancelled: threading.Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise cancelled_error()


class SkippedInput(OSError):
    """An input intentionally excluded from batch conversion."""


class SeparateFilesystem(SkippedInput):
    """The input path reaches a mount beneath the selected root."""


class _DirectoryVanished(Exception):
    def __init__(self, path: Path) -> None:
        self.path = path


def _mount_id(descriptor: int) -> str:
    # Linux gives bind mounts distinct IDs even when st_dev is identical.
    with Path(f"/proc/self/fdinfo/{descriptor}").open(encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line.split(":", 1)[1].strip()
    raise OSError("The input filesystem identity is unavailable.")


class InputMounts:
    """Compare opened input paths with the root and report each mount once."""

    def __init__(self, root: int, *, output: int | None = None) -> None:
        self._device = os.fstat(root).st_dev
        self._mount = _mount_id(root) if sys.platform == "linux" else None
        self._output = os.fstat(output) if output is not None else None
        self._seen: set[Path] = set()
        self._pending: set[Path] = set()
        self._notices: set[tuple[Path, str]] = set()
        self._reported: set[tuple[Path, str]] = set()
        self._lock = threading.Lock()

    @property
    def protects_output(self) -> bool:
        return self._output is not None

    def check(self, descriptor: int, relative: Path) -> None:
        metadata = os.fstat(descriptor)
        same_device = (
            not stat.S_ISDIR(metadata.st_mode) or metadata.st_dev == self._device
        )
        if same_device and (
            self._mount is None or _mount_id(descriptor) == self._mount
        ):
            if self._output is not None and os.path.samestat(metadata, self._output):
                raise CliError(
                    "output_input_conflict",
                    "The local output directory aliases a directory in the input tree.",
                    ExitCode.USAGE,
                )
            return
        with self._lock:
            if relative not in self._seen:
                self._seen.add(relative)
                self._pending.add(relative)
        raise SeparateFilesystem

    def warn(self, relative: Path, message: str) -> None:
        with self._lock:
            key = (relative, message)
            if key not in self._reported:
                self._reported.add(key)
                self._notices.add(key)

    def skip_symlink(self, relative: Path) -> None:
        self.warn(relative, "skipped: symbolic link")
        raise SkippedInput

    def check_source(self, descriptor: int, relative: Path) -> None:
        if stat.S_ISLNK(os.fstat(descriptor).st_mode):
            self.skip_symlink(relative)
        self.check(descriptor, relative)

    def notices(self) -> list[dict[str, str]]:
        with self._lock:
            notices = sorted(self._notices)
            self._notices.clear()
        return [
            {"path": path.as_posix(), "message": message} for path, message in notices
        ]

    def warnings(self) -> list[dict[str, str]]:
        with self._lock:
            paths = sorted(self._pending)
            self._pending.clear()
        return [
            {
                "path": path.as_posix(),
                "message": "skipped: separate filesystem; run a batch with it as its own root",
            }
            for path in paths
        ]


LITERAL_MATCH = (
    "pattern matched an existing path literally; it was not expanded as a glob"
)


@dataclass(frozen=True)
class Selection:
    """An absolute root and a pattern matched against paths relative to it.

    ``literal`` is the root-relative path of an existing file or directory
    whose name contains glob characters and that was selected literally
    instead of being expanded as a pattern.
    """

    root: Path
    pattern: re.Pattern[str]
    recursive: bool
    literal: Path | None = None

    @classmethod
    def parse(cls, source: str) -> Selection:
        # Only glob characters the operator typed make a literal match notable;
        # those of the current directory are never expanded.
        requested = any(map(glob.has_magic, Path(source).parts))
        path = Path(source).absolute()
        if path.is_dir():
            return cls(
                resolved_path(path),
                re.compile(".*", re.DOTALL),
                True,
                Path() if requested else None,
            )
        literal = False
        parts = path.parts
        for index, part in enumerate(parts):
            if glob.has_magic(part):
                if path.exists(follow_symlinks=False):
                    literal = requested
                    break
                root = resolved_path(Path(*parts[:index]))
                suffix = Path(os.path.normpath("/".join(parts[index:])))
                for start, component in enumerate(suffix.parts):
                    if glob.has_magic(component):
                        pattern = "/".join(suffix.parts[start:])
                        return cls(
                            resolved_path(root.joinpath(*suffix.parts[:start])),
                            re.compile(
                                glob.translate(
                                    pattern, recursive=True, include_hidden=True
                                )
                            ),
                            "/" in pattern or pattern == "**",
                        )
                path = root / suffix
                if path.is_dir():
                    return cls(resolved_path(path), re.compile(".*", re.DOTALL), True)
                break
        return cls(
            resolved_path(path.parent),
            re.compile(re.escape(path.name)),
            False,
            Path(path.name) if literal else None,
        )

    def notices(self) -> list[dict[str, str]]:
        """Report a literal match of a pattern-like path once per batch."""
        if self.literal is None:
            return []
        return [{"path": self.literal.as_posix(), "message": LITERAL_MATCH}]

    def sources(self, root: int, mounts: InputMounts | None = None) -> list[Path]:
        """Enumerate candidates without traversing symbolic-link directories."""
        try:
            return sorted(self._scan(root, mounts))
        except _DirectoryVanished:
            # A rename may move the output alias under an already listed parent.
            # Restart the entire alias check before allowing replacements.
            try:
                return sorted(self._scan(root, mounts))
            except _DirectoryVanished as error:
                if mounts is not None:
                    mounts.warn(
                        error.path, "skipped: directory changed during discovery"
                    )
                raise CliError(_BOUNDARY_UNAVAILABLE, _INCOMPLETE_SCAN) from None

    def _scan(self, root: int, mounts: InputMounts | None) -> Iterator[Path]:
        descend = self.recursive or (mounts is not None and mounts.protects_output)
        pending = [Path()]
        while pending:
            relative = pending.pop()
            try:
                with (
                    OpenDirectory(relative, root=root, mounts=mounts) as directory,
                    os.scandir(directory) as entries,
                ):
                    for entry in entries:
                        path = relative / entry.name
                        if entry.is_dir(follow_symlinks=False):
                            if descend:
                                if len(path.parts) > _MAX_SCAN_DEPTH:
                                    _skip_directory(
                                        mounts,
                                        path,
                                        "skipped: directory depth limit",
                                    )
                                else:
                                    pending.append(path)
                        elif self._is_source(entry, directory, path, mounts):
                            yield path
            except SkippedInput:
                continue
            except OSError as error:
                if error.errno in _VANISHED:
                    if mounts is not None and mounts.protects_output:
                        raise _DirectoryVanished(relative) from None
                else:
                    _skip_directory(mounts, relative, _UNREADABLE_DIRECTORY)

    def _is_source(
        self,
        entry: os.DirEntry[str],
        directory: int,
        path: Path,
        mounts: InputMounts | None,
    ) -> bool:
        if path.suffix.casefold() not in _SOURCE_SUFFIXES or not self.pattern.fullmatch(
            path.as_posix()
        ):
            return False
        if entry.is_symlink():
            if mounts is not None:
                mounts.warn(path, "skipped: symbolic link")
            return False
        if mounts is not None and entry.is_file(follow_symlinks=False):
            try:
                check_file_mount(directory, path.name, path, mounts)
            except SkippedInput:
                return False
            except OSError as error:
                if error.errno in _VANISHED:
                    return False
                mounts.warn(path, "skipped: unreadable source")
                return False
        return True


def _skip_directory(mounts: InputMounts | None, path: Path, message: str) -> None:
    if mounts is not None:
        mounts.warn(path, message)
        if mounts.protects_output:
            raise CliError(_BOUNDARY_UNAVAILABLE, _INCOMPLETE_SCAN)


def check_file_mount(
    directory: int, name: str, relative: Path, mounts: InputMounts
) -> None:
    if hasattr(os, "O_PATH"):
        check_path_descriptor(
            directory,
            name,
            lambda descriptor: mounts.check_source(descriptor, relative),
        )


def check_path_descriptor(
    directory: int, name: str, check: Callable[[int], None]
) -> None:
    """Inspect an unopened path even when file read access is denied."""
    descriptor = os.open(
        name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory
    )
    try:
        check(descriptor)
    finally:
        os.close(descriptor)


class OpenDirectory:
    """Anchor a directory to its descriptor without following symlinks."""

    def __init__(
        self,
        path: str | Path,
        *,
        root: int | None = None,
        mounts: InputMounts | None = None,
    ) -> None:
        self.mounts = mounts
        relative = Path(path)
        if root is not None and (relative.is_absolute() or ".." in relative.parts):
            raise OSError("A path relative to the batch root is required.")
        self.parts = absolute_path(path).parts[1:] if root is None else relative.parts
        self.root = root
        self.directory = -1

    def __enter__(self) -> int:
        directory = (
            os.open("/", _DIRECTORY_FLAGS) if self.root is None else os.dup(self.root)
        )
        try:
            relative = Path()
            for part in self.parts:
                relative /= part
                try:
                    child = os.open(part, _DIRECTORY_FLAGS, dir_fd=directory)
                except PermissionError:
                    if self.mounts is not None:
                        check_file_mount(directory, part, relative, self.mounts)
                    raise
                os.close(directory)
                directory = child
                if self.mounts is not None:
                    self.mounts.check(directory, relative)
        except BaseException:
            os.close(directory)
            raise
        self.directory = directory
        return directory

    def __exit__(self, *_exception: object) -> None:
        os.close(self.directory)


def with_selection(
    selection: Selection, operation: Callable[[int], ExitCode]
) -> ExitCode:
    with ExitStack() as cleanup:
        try:
            root = cleanup.enter_context(OpenDirectory(selection.root))
        except OSError as error:
            raise CliError(
                "batch_root_unavailable",
                "The batch input directory is unavailable or unsafe.",
            ) from error
        return operation(root)


def output_name_key(name: str) -> str:
    """Compare flat output names consistently across mounted filesystems."""
    return unicodedata.normalize("NFC", name).casefold()


def output_conflicts(paths: Sequence[Path]) -> set[Path]:
    keys = {path: output_name_key(path.stem) for path in paths}
    counts = Counter(keys.values())
    return {path for path, key in keys.items() if counts[key] > 1}


def output_collision() -> CliError:
    return CliError(
        "batch_output_collision", "Multiple inputs have the same output stem."
    )


def no_sources(selection: Selection | None = None) -> CliError:
    literal = (
        " The pattern matched an existing path literally."
        if selection is not None and selection.literal is not None
        else ""
    )
    return CliError(
        "batch_empty",
        f"No Markdown or ZIP inputs matched the batch selection.{literal}",
    )


def capture(path: Path, convert: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    try:
        result = convert(path)
    except SkippedInput:
        return {"source": path.as_posix(), "status": "skipped"}
    except CliError as exception:
        error = exception
    except Exception:
        error = CliError("internal_error", "An internal error occurred.")
    else:
        return {"source": path.as_posix(), "status": "succeeded", "result": result}
    return {
        "source": path.as_posix(),
        "status": "failed",
        "error": {"code": error.code, "message": error.message},
        **(error.details or {}),
    }


def convert_batch(
    paths: Sequence[Path],
    convert: Callable[[Path], dict[str, Any]],
    *,
    workers: int,
    cancelled: threading.Event,
) -> list[dict[str, Any]]:
    """Run at most one conversion per worker and preserve discovery order."""

    def run(path: Path) -> dict[str, Any]:
        checkpoint(cancelled)
        return convert(path)

    with ThreadPoolExecutor(max_workers=workers) as executor:
        return list(
            executor.map(lambda path: capture(path, run), paths, buffersize=workers)
        )


def report(
    writer: OutputWriter,
    results: Sequence[dict[str, Any]],
    *,
    mode: str,
    mount_warnings: Sequence[dict[str, str]] = (),
    notices: Sequence[dict[str, str]] = (),
) -> ExitCode:
    failures = sum(item["status"] == "failed" for item in results)
    successes = sum(item["status"] == "succeeded" for item in results)
    lines = []
    for item in results:
        if item["status"] == "skipped":
            continue
        label = repr(item["source"])
        job_id = item.get("job_id")
        if item["status"] == "failed":
            message = escape_controls(item["error"]["message"])
        else:
            result = item["result"]
            job_id = result.get("id")
            for warning in result.get("warnings", []):
                writer.warning(f"{label}: {escape_controls(warning)}")
            message = "succeeded"
        lines.append(f"{label}: {message}" + (f" (job {job_id})" if job_id else ""))
    for warning in (*mount_warnings, *notices):
        writer.warning(f"{warning['path']!r}: {warning['message']}")
    lines.append(f"{successes} succeeded, {failures} failed.")
    writer.success(
        "\n".join(lines),
        {
            "mode": mode,
            "succeeded": successes,
            "failed": failures,
            "items": list(results),
            **({"skipped_mounts": list(mount_warnings)} if mount_warnings else {}),
            **({"warnings": list(notices)} if notices else {}),
        },
    )
    return ExitCode.FAILURE if failures else ExitCode.SUCCESS


def escape_controls(message: str) -> str:
    """Keep terminal text on one line and escape control characters."""
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in message)


def fingerprint(
    root: int, path: Path, mounts: InputMounts | None = None
) -> tuple[int, ...] | None:
    """Fingerprint a regular file or symlink without opening it or following links."""
    try:
        with OpenDirectory(path.parent, root=root, mounts=mounts) as parent:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if mounts is not None and stat.S_ISREG(info.st_mode):
                check_file_mount(parent, path.name, path, mounts)
        return (
            stat.S_IFMT(info.st_mode),
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
    except OSError:
        return None
