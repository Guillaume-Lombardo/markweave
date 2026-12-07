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

    def sources(self, root: int) -> list[Path]:
        """Enumerate candidates without traversing symbolic-link directories."""
        return sorted(self._scan(root, Path()))

    def _scan(self, directory: int, relative: Path) -> Iterator[Path]:
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = relative / entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if self.recursive:
                            with (
                                suppress(OSError),
                                OpenDirectory(path.name, root=directory) as child,
                            ):
                                yield from self._scan(child, path)
                    elif (
                        path.suffix.casefold() in _SOURCE_SUFFIXES
                        and self.pattern.fullmatch(path.as_posix())
                    ):
                        yield path
        except OSError:
            # A directory can disappear between two watch scans.
            return


class OpenDirectory:
    """Anchor a directory to its descriptor without following symlinks."""

    def __init__(self, path: str | Path, *, root: int | None = None) -> None:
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
            for part in self.parts:
                child = os.open(part, _DIRECTORY_FLAGS, dir_fd=directory)
                os.close(directory)
                directory = child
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
    writer: OutputWriter, results: Sequence[dict[str, Any]], *, mode: str
) -> ExitCode:
    failures = sum(item["status"] == "failed" for item in results)
    successes = len(results) - failures
    lines = []
    for item in results:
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
    lines.append(f"{successes} succeeded, {failures} failed.")
    writer.success(
        "\n".join(lines),
        {
            "mode": mode,
            "succeeded": successes,
            "failed": failures,
            "items": list(results),
        },
    )
    return ExitCode.FAILURE if failures else ExitCode.SUCCESS


def fingerprint(root: int, path: Path) -> tuple[int, ...] | None:
    """Fingerprint a regular file or symlink without opening it or following links."""
    try:
        with OpenDirectory(path.parent, root=root) as parent:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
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
