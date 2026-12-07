"""Filesystem selection and reporting shared by CLI batch conversion modes."""

from __future__ import annotations

import glob
import os
import re
import signal
import stat
import threading
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from markweave.cli.errors import CliError
from markweave.cli.output import OutputWriter
from markweave.cli.types import ExitCode
from markweave.conversion.source_format import MARKDOWN_SUFFIXES

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_SOURCE_SUFFIXES = MARKDOWN_SUFFIXES | {".zip"}


def absolute_path(path: str | Path) -> Path:
    """Normalize Linux's equivalent single- and double-slash roots."""
    return Path("/" + os.path.abspath(path).lstrip("/"))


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


class SeparateFilesystem(OSError):
    """The input path reaches a mount beneath the selected root."""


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
        self._mount = _mount_id(root)
        self._output = os.fstat(output) if output is not None else None
        self._seen: set[Path] = set()
        self._pending: set[Path] = set()
        self._lock = threading.Lock()

    @property
    def protects_output(self) -> bool:
        return self._output is not None

    def check(self, descriptor: int, relative: Path) -> None:
        metadata = os.fstat(descriptor)
        if metadata.st_dev == self._device and _mount_id(descriptor) == self._mount:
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


@dataclass(frozen=True)
class Selection:
    """An absolute root and a pattern matched against paths relative to it."""

    root: Path
    pattern: re.Pattern[str]
    recursive: bool

    @classmethod
    def parse(cls, source: str) -> Selection:
        path = absolute_path(source)
        if not path.is_symlink() and path.is_dir():
            return cls(path, re.compile(".*", re.DOTALL), True)
        parts = path.parts
        for index, part in enumerate(parts):
            if glob.has_magic(part):
                pattern = "/".join(parts[index:])
                return cls(
                    Path(*parts[:index]),
                    re.compile(
                        glob.translate(pattern, recursive=True, include_hidden=True)
                    ),
                    "/" in pattern or pattern == "**",
                )
        return cls(path.parent, re.compile(re.escape(path.name)), False)

    def sources(self, root: int, mounts: InputMounts | None = None) -> list[Path]:
        """Enumerate candidates without traversing symbolic-link directories."""
        return sorted(self._scan(root, Path(), mounts))

    def _scan(
        self, directory: int, relative: Path, mounts: InputMounts | None
    ) -> Iterator[Path]:
        descend = self.recursive or (mounts is not None and mounts.protects_output)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = relative / entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if descend:
                            try:
                                with OpenDirectory(
                                    path.name,
                                    root=directory,
                                    mounts=mounts,
                                    prefix=relative,
                                ) as child:
                                    yield from self._scan(child, path, mounts)
                            except SeparateFilesystem:
                                continue
                            except OSError:
                                if mounts is not None and mounts.protects_output:
                                    raise
                    elif (
                        path.suffix.casefold() in _SOURCE_SUFFIXES
                        and self.pattern.fullmatch(path.as_posix())
                    ):
                        if mounts is not None and entry.is_file(follow_symlinks=False):
                            with suppress(OSError):
                                check_file_mount(directory, path.name, path, mounts)
                                yield path
                        else:
                            yield path
        except OSError:
            if mounts is not None and mounts.protects_output:
                raise CliError(
                    "output_input_boundary_unavailable",
                    "Cannot verify that the output directory is outside the input tree.",
                ) from None
            return


def check_file_mount(
    directory: int, name: str, relative: Path, mounts: InputMounts
) -> None:
    check_path_descriptor(
        directory, name, lambda descriptor: mounts.check(descriptor, relative)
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
        prefix: Path = Path(),
    ) -> None:
        self.mounts = mounts
        self.prefix = prefix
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
            relative = self.prefix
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
    try:
        with OpenDirectory(selection.root) as root:
            return operation(root)
    except OSError as error:
        raise CliError(
            "batch_root_unavailable",
            "The batch input directory is unavailable or unsafe.",
        ) from error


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


def no_sources() -> CliError:
    return CliError(
        "batch_empty", "No Markdown or ZIP inputs matched the batch selection."
    )


def capture(path: Path, convert: Callable[[Path], dict[str, Any]]) -> dict[str, Any]:
    try:
        result = convert(path)
    except SeparateFilesystem:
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
            message = item["error"]["message"]
        else:
            result = item["result"]
            job_id = result.get("id")
            for warning in result.get("warnings", []):
                writer.warning(f"{label}: {warning}")
            message = "succeeded"
        lines.append(f"{label}: {message}" + (f" (job {job_id})" if job_id else ""))
    for warning in mount_warnings:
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
        },
    )
    return ExitCode.FAILURE if failures else ExitCode.SUCCESS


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
