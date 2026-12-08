"""Client-side packaging of Markdown with its referenced local images.

The remote ``convert`` command places a Markdown file and the local images it
references into the approved archive layout before upload. Image references are
found and resolved by ``markweave.conversion.image_references``, the same code the
service uses, which needs the optional ``markweave[packaging]`` extra. The base
CLI keeps importing only the standard library. The service still applies every
archive, path, image, scanning, and limit rule to the uploaded package.
"""

from __future__ import annotations

import errno
import io
import os
import posixpath
import re
import stat
import unicodedata
import zipfile
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import ModuleType

from markweave.cli.batch import (
    InputMounts,
    OpenDirectory,
    SeparateFilesystem,
    check_path_descriptor,
)
from markweave.conversion.errors import (
    ConversionError,
    ConversionErrorDetail,
    reference_preview,
)
from markweave.conversion.source_format import decode_markdown

ENTRYPOINT = "document.md"
_ENTRYPOINT_PATH = PurePosixPath(ENTRYPOINT)
# Batch packages name the Markdown file's directories with these placeholders.
_PLACEHOLDER = "markweave-directory-"
SUPPORTED_IMAGE_SUFFIXES = frozenset(
    {
        ".gif",
        ".jpeg",
        ".jpg",
        ".png",
        ".svg",
        ".webp",
    }
)
INVALID_ARCHIVE = "Document archive is invalid."
VALIDATION_CODE = "validation"
PACKAGING_UNAVAILABLE_CODE = "packaging_unavailable"
PACKAGING_UNAVAILABLE = (
    "Markdown image references need the optional packaging support. Install "
    "'markweave[packaging]' to upload the Markdown file with its local images, "
    "or pass --no-package to upload the Markdown file unchanged."
)

_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_REGULAR_FILE_ATTRIBUTES = (stat.S_IFREG | 0o644) << 16
_ZIP_SYSTEM_UNIX = 3
_IMAGE_SYNTAX = "!["
_HTML_IMAGE_SYNTAX = re.compile(r"<img(?=[\s/>])", re.IGNORECASE)
_FRONT_MATTER = "---"
_YAML_ESCAPE = "\\"
_BASE_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
UPLOAD_LIMIT_CODE = "conversion_request_invalid"
UPLOAD_LIMIT = "The conversion request is invalid."


class PackageError(ValueError):
    """A stable failure detected before upload."""

    def __init__(self, message: str, code: str = VALIDATION_CODE) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class MarkdownPackage:
    """A deterministic approved-layout archive and its packaged image count."""

    content: bytes
    image_count: int


def load_image_references() -> ModuleType | None:
    """Import the shared service parser, or return ``None`` without the extra."""

    try:
        from markweave.conversion import image_references  # noqa: PLC0415
    except ImportError:
        return None
    return image_references


def open_markdown_directory(markdown_path: Path) -> int:
    """Open the Markdown file's directory once and return its descriptor.

    The caller reads the Markdown file relative to this descriptor and passes
    the same descriptor to :func:`package_markdown`, so the source and its
    images always come from one anchored directory tree even if the directory,
    or an ancestor, is renamed or replaced by a symbolic link afterwards.
    Raises ``OSError`` when the directory cannot be opened.
    """

    return os.open(markdown_path.parent, _BASE_DIRECTORY_FLAGS)


AssetCheck = Callable[[int, PurePosixPath], None]


@dataclass(frozen=True)
class AssetScope:
    """The batch root that bounds the shared images of one Markdown document.

    ``directory`` is the Markdown file's directory relative to the batch root.
    ``open_directory`` opens a directory given relative to the batch root
    through descriptors anchored to that root, without following symbolic
    links and with the batch's mount and output-alias checks.
    """

    directory: PurePosixPath
    open_directory: Callable[[PurePosixPath], AbstractContextManager[int]]


def batch_asset_scope(source: Path, root: int, mounts: InputMounts) -> AssetScope:
    """Bound a batch document's images by the batch root descriptor."""

    return AssetScope(
        PurePosixPath(source.parent.as_posix()),
        lambda directory: OpenDirectory(Path(directory), root=root, mounts=mounts),
    )


@dataclass(frozen=True)
class _Layout:
    """Where the package places the Markdown and where its images are read.

    ``base`` is the directory, relative to the batch root, that images are read
    below; it is ``None`` without a batch scope. ``directory`` is the Markdown
    file's directory relative to the batch root. ``sources`` maps each package
    path to the path it is read from below ``base`` when they differ, because
    the package names the Markdown file's directories with placeholders.
    """

    entrypoint: PurePosixPath
    images: list[PurePosixPath]
    base: PurePosixPath | None = None
    directory: PurePosixPath | None = None
    sources: dict[PurePosixPath, PurePosixPath] = field(default_factory=dict)

    def place(self, relative: PurePosixPath) -> PurePosixPath:
        """Return the package path of a path below the Markdown file's directory."""
        path = self.entrypoint.parent / relative
        if self.base is not None and self.directory is not None:
            below = self.directory.parts[len(self.base.parts) :]
            self.sources[path] = PurePosixPath(*below) / relative
        return path

    def source(self, path: PurePosixPath) -> PurePosixPath:
        """Return the path, below ``base``, that a package path is read from."""
        return self.sources.get(path, path)

    def scoped(self, path: PurePosixPath) -> PurePosixPath:
        """Return a package path's source relative to the batch root when scoped."""
        return path if self.base is None else self.base / self.source(path)

    def name(self, path: PurePosixPath) -> str:
        """Name a package path relative to the Markdown file for diagnostics."""
        if self.base is None or self.directory is None:
            return path.as_posix()
        return posixpath.relpath(
            self.scoped(path).as_posix(), self.directory.as_posix()
        )


def package_markdown(  # noqa: PLR0913 - explicit batch boundary hooks
    directory: int,
    markdown: bytes,
    *,
    upload_limit: Callable[[], int] | None = None,
    observe_assets: Callable[[list[PurePosixPath]], None] | None = None,
    check_asset: AssetCheck | None = None,
    scope: AssetScope | None = None,
    discover: Callable[[str], tuple[str, ...]] | None = None,
) -> MarkdownPackage | None:
    """Package Markdown and referenced local images, or return ``None``.

    ``directory`` is the descriptor from :func:`open_markdown_directory` that
    the Markdown was read through; the caller keeps ownership of it. ``None``
    means the Markdown has no local image reference (or uses an unsupported encoding) and must
    be uploaded unchanged so the service keeps deciding its validity. Images are
    read only below ``directory``, without following any symbolic link.
    ``upload_limit`` returns the service's upload limit; it is called once,
    only when images must be read.

    With a batch ``scope``, an image may also leave the Markdown file's
    directory as long as it stays inside the batch root, such as
    ``../shared/logo.png``. The package then keeps the Markdown file's position
    relative to the shared directory under placeholder directory names, and
    images are read below that ancestor, opened from the batch root. Paths passed to ``observe_assets`` and
    ``check_asset`` are then relative to the batch root instead of
    ``directory``.

    ``discover`` replaces the default image discovery, such as for a
    presentation that reads images from speaker notes.
    """

    try:
        text = decode_markdown(markdown)
    except UnicodeError:
        return None
    references = load_image_references()
    if references is None:
        if _may_reference_images(text):
            raise PackageError(PACKAGING_UNAVAILABLE, PACKAGING_UNAVAILABLE_CODE)
        return None
    from markweave.conversion.markdown_blockquote import (  # noqa: PLC0415
        configured_blockquote_limits,
    )

    try:
        limits = configured_blockquote_limits()
    except ConversionError as error:
        raise PackageError(str(error), error.category) from None
    try:
        with limits:
            layout = _layout(references, text, scope, discover)
            bibliography = (
                _selected_bibliography(text) if observe_assets is not None else None
            )
    except ConversionError as error:
        code = (
            error.detail.value
            if error.detail is ConversionErrorDetail.BLOCKQUOTE_COMPLEXITY
            else VALIDATION_CODE
        )
        raise PackageError(str(error), code) from None
    paths = layout.images
    if bibliography is not None:
        bibliography = layout.place(bibliography)
    if observe_assets is not None:
        observe_assets(
            [
                layout.scoped(path)
                for path in [*paths, *([bibliography] if bibliography else [])]
            ]
        )
    if not paths and bibliography is None:
        return None
    limit = upload_limit() if upload_limit is not None else None
    base_path = layout.base
    verify = (
        check_asset
        if check_asset is None or base_path is None
        else lambda descriptor, path: check_asset(descriptor, base_path / path)
    )
    with ExitStack() as cleanup:
        base = _open_base(cleanup, directory, layout, scope)
        assets = _read_images(base, layout, references, len(markdown), limit, verify)
        if bibliography is not None:
            assets[bibliography] = _read_asset(
                base,
                layout.source(bibliography),
                limit,
                len(markdown) + sum(map(len, assets.values())),
                missing="The bibliography file is unavailable.",
                escaping="The bibliography path escapes the archive.",
                check_asset=verify,
                name=layout.name(bibliography),
            )
    content = build_package(markdown, assets, entrypoint=layout.entrypoint)
    if limit is not None and len(content) > limit:
        raise PackageError(UPLOAD_LIMIT, UPLOAD_LIMIT_CODE)
    return MarkdownPackage(content, len(paths))


def _layout(
    references: ModuleType,
    text: str,
    scope: AssetScope | None,
    discover: Callable[[str], tuple[str, ...]] | None = None,
) -> _Layout:
    """Place the Markdown so that every image reference stays inside the package."""

    entrypoint = PurePosixPath(ENTRYPOINT)
    destinations = _local_destinations(references, text, discover)
    if scope is None:
        paths = _referenced_paths(references, destinations, entrypoint)
        return _Layout(entrypoint, list(paths))
    levels = 0
    used: set[str] = set()
    for destination in destinations:
        relative = _decoded_path(destination, references)
        used.update(_path_key(PurePosixPath(part)) for part in relative.parts)
        above = _levels_above(relative)
        if above > len(scope.directory.parts):
            asset = reference_preview(destination)
            raise PackageError(
                f"Referenced asset {asset!r} is outside the batch root. Move it "
                "inside the batch root or select a batch root that contains it."
            )
        levels = max(levels, above)
    depth = len(scope.directory.parts) - levels
    # Local directory names never reach the package: they may be invalid
    # archive member names, and only the depth matters to the references.
    entrypoint = PurePosixPath(*_placeholders(levels, used), ENTRYPOINT)
    source = PurePosixPath(*scope.directory.parts[depth:], ENTRYPOINT)
    sources = _referenced_paths(references, destinations, entrypoint, source)
    return _Layout(
        entrypoint,
        list(sources),
        PurePosixPath(*scope.directory.parts[:depth]),
        scope.directory,
        sources,
    )


def _local_destinations(
    references: ModuleType,
    text: str,
    discover: Callable[[str], tuple[str, ...]] | None = None,
) -> list[str]:
    return [
        destination
        for destination in dict.fromkeys(
            (discover or references.image_destinations)(text)
        )
        if not references.is_remote_destination(destination)
    ]


def _decoded_path(destination: str, references: ModuleType) -> PurePosixPath:
    try:
        return references.decoded_local_path(destination)
    except ConversionError as error:
        message = str(error).removesuffix(".")
        raise PackageError(f"{message}: {reference_preview(destination)!r}.") from None


def _path_key(path: PurePosixPath) -> str:
    """Compare package paths as the service does."""
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def _placeholders(levels: int, used: set[str]) -> list[str]:
    """Name the Markdown file's directories with names no reference uses."""

    attempt = 0
    while True:
        prefix = f"{_PLACEHOLDER}{attempt}-" if attempt else _PLACEHOLDER
        names = [f"{prefix}{level}" for level in range(1, levels + 1)]
        if used.isdisjoint(names):
            return names
        attempt += 1


def _levels_above(relative: PurePosixPath) -> int:
    """Count how many directories above the Markdown file a reference climbs."""

    depth = lowest = 0
    for part in relative.parts:
        if part == "..":
            depth -= 1
            lowest = min(lowest, depth)
        elif part not in {"", "."}:
            depth += 1
    return -lowest


def _open_base(
    cleanup: ExitStack, directory: int, layout: _Layout, scope: AssetScope | None
) -> int:
    """Return the descriptor that every image is read below."""

    if scope is None or layout.base is None or layout.base == scope.directory:
        return directory
    asset = reference_preview(layout.name(PurePosixPath()))
    try:
        return cleanup.enter_context(scope.open_directory(layout.base))
    except SeparateFilesystem:
        raise PackageError(
            f"Referenced asset directory {asset!r} is on a separate filesystem."
        ) from None
    except OSError:
        raise PackageError(
            f"Referenced asset directory {asset!r} is unavailable."
        ) from None


def _selected_bibliography(text: str) -> PurePosixPath | None:
    from markweave.conversion.citations import bibliography_path  # noqa: PLC0415

    return bibliography_path(text)


def _may_reference_images(text: str) -> bool:
    """Conservatively detect image references without the shared parser.

    Look for Markdown images and HTML image tags before doing a full parse.
    Inside YAML front matter, double-quoted escapes can decode into image
    syntax absent from the raw text.
    """

    return (
        _IMAGE_SYNTAX in text
        or _HTML_IMAGE_SYNTAX.search(text) is not None
        or (text.startswith(_FRONT_MATTER) and _YAML_ESCAPE in text)
    )


def build_package(
    markdown: bytes,
    images: dict[PurePosixPath, bytes],
    *,
    entrypoint: PurePosixPath = _ENTRYPOINT_PATH,
) -> bytes:
    """Build a deterministic stored ZIP with ``document.md`` and images.

    The Markdown is the archive's only Markdown member, so the service selects
    it as the entrypoint even when it is not at the archive root.
    """

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in (
            (entrypoint.as_posix(), markdown),
            *sorted((path.as_posix(), data) for path, data in images.items()),
        ):
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = _ZIP_SYSTEM_UNIX
            info.external_attr = _REGULAR_FILE_ATTRIBUTES
            archive.writestr(info, content)
    return output.getvalue()


def _referenced_paths(
    references: ModuleType,
    destinations: list[str],
    entrypoint: PurePosixPath,
    source: PurePosixPath | None = None,
) -> dict[PurePosixPath, PurePosixPath]:
    """Map each referenced package path to the path it is read from.

    ``source`` is where the Markdown actually is when the package places it
    elsewhere; both are at the same depth, so a reference resolves under both.
    """

    paths: dict[PurePosixPath, PurePosixPath] = {}
    try:
        for destination in destinations:
            path = references.resolve_local_image_path(destination, entrypoint)
            if not path.parts:
                raise PackageError(references.missing_image_message(destination))
            read = (
                path
                if source is None
                else references.resolve_local_image_path(destination, source)
            )
            # Placeholders appear in no reference, so a package path has
            # one source.
            paths[path] = read
    except ConversionError as error:
        # The shared parser raises the service's stable validation messages.
        raise PackageError(str(error)) from None
    keys: set[str] = set()
    for path in paths:
        key = _path_key(path)
        if key in keys:
            raise PackageError(INVALID_ARCHIVE)
        keys.add(key)
    return paths


def _read_images(  # noqa: PLR0913, PLR0917 - explicit asset budget and boundary
    directory: int,
    layout: _Layout,
    references: ModuleType,
    markdown_size: int,
    limit: int | None,
    check_asset: AssetCheck | None,
) -> dict[PurePosixPath, bytes]:
    images: dict[PurePosixPath, bytes] = {}
    total = markdown_size
    for path in layout.images:
        name = layout.name(path)
        missing: str = references.missing_image_message(name)
        if path.suffix.casefold() not in SUPPORTED_IMAGE_SUFFIXES:
            raise PackageError(missing)
        content = _read_asset(
            directory,
            layout.source(path),
            limit,
            total,
            missing=missing,
            escaping=(
                references.ESCAPING_IMAGE_PATH
                if layout.base is None
                else f"Referenced asset {reference_preview(name)!r} reaches a "
                "symbolic link, which batch conversion does not follow."
            ),
            check_asset=check_asset,
            name=name,
        )
        total += len(content)
        images[path] = content
    return images


def _read_asset(  # noqa: PLR0913 - shared safe read with asset-specific diagnostics
    base: int,
    path: PurePosixPath,
    limit: int | None,
    total: int,
    *,
    missing: str,
    escaping: str,
    check_asset: AssetCheck | None,
    name: str | None = None,
) -> bytes:
    """Read an asset through anchored descriptors without following symlinks."""
    verify = check_asset or (lambda _descriptor, _path: None)
    descriptors: list[int] = []
    parent = base
    try:
        relative = PurePosixPath()
        for component in path.parts[:-1]:
            relative /= component
            try:
                parent = _open_asset_component(
                    parent, relative, _DIRECTORY_FLAGS, check_asset
                )
            except OSError as error:
                # Linux reports a symlink opened with O_NOFOLLOW | O_DIRECTORY
                # as ENOTDIR; tell it apart from a regular file.
                if error.errno == errno.ENOTDIR and _is_symlink(component, parent):
                    raise PackageError(escaping) from None
                raise
            descriptors.append(parent)
            verify(parent, relative)
        descriptor = _open_asset_component(parent, path, _FILE_FLAGS, check_asset)
        descriptors.append(descriptor)
        verify(descriptor, path)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise PackageError(missing)
        if limit is not None and total + metadata.st_size > limit:
            raise PackageError(UPLOAD_LIMIT, UPLOAD_LIMIT_CODE)
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            content = stream.read(metadata.st_size + 1)
        if len(content) != metadata.st_size:
            raise PackageError(missing)
        return content
    except PackageError:
        raise
    except SeparateFilesystem:
        asset = reference_preview(name or path.as_posix())
        raise PackageError(
            f"Referenced asset {asset!r} is on a separate filesystem."
        ) from None
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise PackageError(escaping) from None
        raise PackageError(missing) from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _open_asset_component(
    parent: int, relative: PurePosixPath, flags: int, check_asset: AssetCheck | None
) -> int:
    try:
        return os.open(relative.name, flags, dir_fd=parent)
    except PermissionError:
        if check_asset is not None and hasattr(os, "O_PATH"):
            check_path_descriptor(
                parent,
                relative.name,
                lambda descriptor: check_asset(descriptor, relative),
            )
        raise


def _is_symlink(name: str, directory: int) -> bool:
    try:
        return stat.S_ISLNK(
            os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
        )
    except OSError:
        return False
