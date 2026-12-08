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

__all__ = ["ToolFiles", "check_size"]


def _file_id(metadata: os.stat_result) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _check_file_id(metadata: os.stat_result, protected: set[tuple[int, int]]) -> None:
    if _file_id(metadata) in protected:
        raise _protected_path()


def _protected_path() -> CliError:
    return CliError(
        "path_protected", "MCP tools cannot access credential or process files."
    )


def _open_directory(
    parent_fd: int, parts: tuple[str, ...], protected: set[tuple[int, int]]
) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.dup(parent_fd)
    try:
        _check_file_id(os.fstat(fd), protected)
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            _check_file_id(os.fstat(fd), protected)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _absolute_path(cwd: Path, filename: str | Path) -> Path:
    path = cwd / filename
    # On supported platforms both POSIX root spellings name the same directory.
    # Keep one spelling for lexical comparisons and descriptor traversal.
    return Path("/", *path.parts[1:])


def _root_check_failed() -> CliError:
    return CliError(
        "allow_dir_required",
        "The working directory could not be checked. Pass --allow-dir <project dir> to grant file access.",
    )


def _working_directory_unavailable() -> CliError:
    return CliError(
        "working_directory_unavailable",
        "The working directory could not be read. Start the server from an existing directory.",
    )


def _home_directories() -> list[str]:
    """Return the account home from ``HOME`` and from the password database."""
    try:
        import pwd  # noqa: PLC0415 - POSIX-only module

        account_home = pwd.getpwuid(os.getuid()).pw_dir
    except ImportError, KeyError:
        account_home = ""
    # An empty value names no directory and is treated as unset. Keep the raw
    # strings: Path drops "." and trailing "/" components that must be resolved.
    homes = [home for home in (os.environ.get("HOME", ""), account_home) if home]
    # A relative home has no fixed location, and without any home the check
    # cannot tell whether the working directory contains it. Fail closed.
    if not homes or not all(Path(home).is_absolute() for home in homes):
        raise _root_check_failed()
    return homes


def _is_broad_root(cwd: Path) -> bool:
    for home in _home_directories():
        # Missing components are allowed, but a component that is not a
        # directory makes the home unknown rather than silently skipped.
        resolved = Path(os.path.realpath(home, strict=os.path.ALLOW_MISSING))
        if resolved.is_relative_to(cwd):
            return True
        # A differently spelled directory on a case-insensitive volume can
        # still be the user's home or one of its ancestors.
        for ancestor in (resolved, *resolved.parents):
            try:
                if cwd.samefile(ancestor):
                    return True
            except FileNotFoundError:
                continue
    return False


class ToolFiles:
    """File access granted by the launcher, independent of paths from tools."""

    def __init__(
        self, allow_dirs: Sequence[Path], *, protected_paths: Sequence[Path] = ()
    ) -> None:
        self.allow_dirs = allow_dirs
        self.roots: dict[Path, int] = {}
        self.protected_paths = {Path("/proc")}
        try:
            self.cwd = Path.cwd()
        except OSError:
            # An explicit grant cannot fix a missing working directory, which
            # relative tool paths still need. Do not suggest --allow-dir again.
            if allow_dirs:
                raise _working_directory_unavailable() from None
            raise _root_check_failed() from None
        try:
            for path in protected_paths:
                # The CLI token reader permits a launcher-supplied symlink. Block
                # both that name and its target, including symlinked state homes.
                self.protected_paths.update(
                    (
                        _absolute_path(self.cwd, path),
                        _absolute_path(self.cwd, path.resolve()),
                    )
                )
        except OSError:
            raise _root_check_failed() from None
        self._protected_ids: set[tuple[int, int]] = set()
        self._stack = ExitStack()

    def __enter__(self) -> ToolFiles:
        if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
            raise CliError(
                "platform_unsupported",
                "The MCP server requires POSIX file descriptor support.",
            )
        try:
            broad = not self.allow_dirs and _is_broad_root(self.cwd)
        except OSError:
            # Fail closed without exposing the home path or a traceback.
            raise _root_check_failed() from None
        if broad:
            raise CliError(
                "allow_dir_required",
                "The working directory is too broad. Pass --allow-dir <project dir> to grant file access.",
            )
        with ExitStack() as stack:
            try:
                # Identity checks also cover filesystem aliases, including
                # case and Unicode differences on case-insensitive volumes.
                for path in self.protected_paths:
                    try:
                        self._protected_ids.add(_file_id(path.stat()))
                    except FileNotFoundError:
                        continue
                root_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, root_fd)
                for directory in self.allow_dirs or (self.cwd,):
                    path = _absolute_path(self.cwd, directory)
                    if ".." in path.parts:
                        raise ValueError
                    directory_fd = _open_directory(
                        root_fd, path.parts[1:], self._protected_ids
                    )
                    stack.callback(os.close, directory_fd)
                    self.roots[path] = directory_fd
            except OSError, ValueError:
                raise CliError(
                    "allow_dir_invalid",
                    "An allowed directory could not be opened safely.",
                ) from None
            self._stack = stack.pop_all()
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
            raise _protected_path()
        # Choose the most specific grant if allowed directories overlap.
        for root in sorted(self.roots, key=lambda root: -len(root.parts)):
            if path != root and path.is_relative_to(root):
                parts = path.relative_to(root).parts
                if any(part.startswith(".") for part in parts):
                    raise CliError(
                        "path_hidden",
                        "MCP tools cannot access hidden paths below an allowed directory.",
                    )
                try:
                    fd = _open_directory(
                        self.roots[root],
                        parts[:-1],
                        self._protected_ids,
                    )
                except OSError:
                    raise CliError(
                        "path_unsafe", "The file directory could not be opened safely."
                    ) from None
                return path, fd
        raise CliError(
            "path_outside_allowed_dirs", "The file must be in an allowed directory."
        )

    def read(self, filename: str, limit: int) -> bytes:
        path, parent_fd = self.open_parent(filename)
        try:
            expected = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISREG(expected.st_mode):
                raise OSError
            fd = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd
            )
            try:
                metadata = os.fstat(fd)
                _check_file_id(metadata, self._protected_ids)
                if (
                    not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_nlink != 1
                    or _file_id(metadata) != _file_id(expected)
                ):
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

    def check_destination(self, name: str, parent_fd: int) -> None:
        """Check the identity of an existing destination before replacement."""
        try:
            metadata = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        _check_file_id(metadata, self._protected_ids)


def check_size(size: int, limit: int) -> None:
    if size > limit:
        raise CliError(
            "upload_too_large",
            f"The input exceeds the server's {limit}-byte upload limit.",
        )
