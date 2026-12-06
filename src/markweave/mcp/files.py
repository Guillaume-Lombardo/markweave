"""Resolve tool-supplied paths relative to open, allowlisted directory descriptors."""

from __future__ import annotations

import os
import stat
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from markweave.cli.errors import CliError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import TracebackType


def _open_directory(parent_fd: int, parts: tuple[str, ...]) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.dup(parent_fd)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _absolute_path(cwd: Path, filename: str | Path) -> Path:
    path = cwd / filename
    # On supported platforms both POSIX root spellings name the same directory.
    # Keep one spelling for lexical comparisons and descriptor traversal.
    return Path("/", *path.parts[1:])


class ToolFiles:
    """File access granted by the launcher, independent of paths from tools."""

    def __init__(
        self, allow_dirs: Sequence[Path], *, protected_paths: Sequence[Path] = ()
    ) -> None:
        self.allow_dirs = allow_dirs
        self.cwd = Path.cwd()
        self.roots: dict[Path, int] = {}
        self.protected_paths = {Path("/proc")}
        for path in protected_paths:
            # The CLI token reader permits a launcher-supplied symlink. Block
            # both that name and its target, including symlinked state homes.
            self.protected_paths.update(
                (
                    _absolute_path(self.cwd, path),
                    _absolute_path(self.cwd, path.resolve()),
                )
            )
        self._stack = ExitStack()

    def __enter__(self) -> ToolFiles:
        if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
            raise CliError(
                "platform_unsupported",
                "The MCP server requires POSIX file descriptor support.",
            )
        try:
            root_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._stack.callback(os.close, root_fd)
            for directory in self.allow_dirs or (self.cwd,):
                path = _absolute_path(self.cwd, directory)
                if ".." in path.parts:
                    raise ValueError
                directory_fd = _open_directory(root_fd, path.parts[1:])
                self._stack.callback(os.close, directory_fd)
                self.roots[path] = directory_fd
        except OSError, ValueError:
            self._stack.close()
            raise CliError(
                "allow_dir_invalid", "An allowed directory could not be opened safely."
            ) from None
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        self._stack.close()

    def open_parent(self, filename: str) -> tuple[Path, int]:
        """Return the absolute path and an owned descriptor for its parent."""
        path = _absolute_path(self.cwd, filename)
        if not filename or "\0" in filename or ".." in path.parts:
            raise CliError("path_invalid", "The file path is invalid.")
        if any(path.is_relative_to(protected) for protected in self.protected_paths):
            raise CliError(
                "path_protected", "MCP tools cannot access credential or process files."
            )
        # Choose the most specific grant if allowed directories overlap.
        for root in sorted(self.roots, key=lambda root: -len(root.parts)):
            if path != root and path.is_relative_to(root):
                try:
                    return path, _open_directory(
                        self.roots[root], path.relative_to(root).parts[:-1]
                    )
                except OSError:
                    raise CliError(
                        "path_unsafe", "The file directory could not be opened safely."
                    ) from None
        raise CliError(
            "path_outside_allowed_dirs", "The file must be in an allowed directory."
        )

    def read(self, filename: str, limit: int) -> bytes:
        path, parent_fd = self.open_parent(filename)
        try:
            fd = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd
            )
            try:
                metadata = os.fstat(fd)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    raise OSError
                with os.fdopen(fd, "rb", closefd=False) as source:
                    content = source.read(limit + 1)
            finally:
                os.close(fd)
        except OSError:
            raise CliError(
                "source_unsafe", "The input file could not be opened safely."
            ) from None
        finally:
            os.close(parent_fd)
        check_size(len(content), limit)
        return content


def check_size(size: int, limit: int) -> None:
    if size > limit:
        raise CliError(
            "upload_too_large",
            f"The input exceeds the server's {limit}-byte upload limit.",
        )
