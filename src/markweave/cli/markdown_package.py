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
import re
import stat
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import ModuleType

from markweave.cli.batch import SeparateFilesystem, check_path_descriptor
from markweave.conversion.errors import reference_preview
from markweave.conversion.source_format import decode_markdown

ENTRYPOINT = "document.md"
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


def package_markdown(
    directory: int,
    markdown: bytes,
    *,
    upload_limit: Callable[[], int] | None = None,
    observe_assets: Callable[[list[PurePosixPath]], None] | None = None,
    check_asset: AssetCheck | None = None,
) -> MarkdownPackage | None:
    """Package Markdown and referenced local images, or return ``None``.

    ``directory`` is the descriptor from :func:`open_markdown_directory` that
    the Markdown was read through; the caller keeps ownership of it. ``None``
    means the Markdown has no local image reference (or uses an unsupported encoding) and must
    be uploaded unchanged so the service keeps deciding its validity. Images are
    read only below ``directory``, without following any symbolic link.
    ``upload_limit`` returns the service's upload limit; it is called once,
    only when images must be read.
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
    paths = _referenced_paths(references, text)
    bibliography = _selected_bibliography(text) if observe_assets is not None else None
    if observe_assets is not None:
        observe_assets([*paths, *([bibliography] if bibliography is not None else [])])
    if not paths and bibliography is None:
        return None
    limit = upload_limit() if upload_limit is not None else None
    assets = _read_images(
        directory, paths, references, len(markdown), limit, check_asset
    )
    if bibliography is not None:
        assets[bibliography] = _read_asset(
            directory,
            bibliography,
            limit,
            len(markdown) + sum(map(len, assets.values())),
            missing="The bibliography file is unavailable.",
            escaping="The bibliography path escapes the archive.",
            check_asset=check_asset,
        )
    content = build_package(markdown, assets)
    if limit is not None and len(content) > limit:
        raise PackageError(UPLOAD_LIMIT, UPLOAD_LIMIT_CODE)
    return MarkdownPackage(content, len(paths))


def _selected_bibliography(text: str) -> PurePosixPath | None:
    from markweave.conversion.citations import bibliography_path  # noqa: PLC0415
    from markweave.conversion.errors import ConversionError  # noqa: PLC0415

    try:
        return bibliography_path(text)
    except ConversionError as error:
        raise PackageError(str(error)) from None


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


def build_package(markdown: bytes, images: dict[PurePosixPath, bytes]) -> bytes:
    """Build a deterministic stored ZIP with root ``document.md`` and images."""

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in (
            (ENTRYPOINT, markdown),
            *sorted((path.as_posix(), data) for path, data in images.items()),
        ):
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = _ZIP_SYSTEM_UNIX
            info.external_attr = _REGULAR_FILE_ATTRIBUTES
            archive.writestr(info, content)
    return output.getvalue()


def _referenced_paths(references: ModuleType, text: str) -> list[PurePosixPath]:
    from markweave.conversion.errors import ConversionError  # noqa: PLC0415

    entrypoint = PurePosixPath(ENTRYPOINT)
    paths: list[PurePosixPath] = []
    try:
        for destination in references.image_destinations(text):
            if references.is_remote_destination(destination):
                continue
            path = references.resolve_local_image_path(destination, entrypoint)
            if not path.parts:
                raise PackageError(references.missing_image_message(destination))
            if path not in paths:
                paths.append(path)
    except ConversionError as error:
        # The shared parser raises the service's stable validation messages.
        raise PackageError(str(error)) from None
    keys: set[str] = set()
    for path in paths:
        key = unicodedata.normalize("NFC", path.as_posix()).casefold()
        if key in keys:
            raise PackageError(INVALID_ARCHIVE)
        keys.add(key)
    return paths


def _read_images(  # noqa: PLR0913, PLR0917 - explicit asset budget and boundary
    directory: int,
    paths: list[PurePosixPath],
    references: ModuleType,
    markdown_size: int,
    limit: int | None,
    check_asset: AssetCheck | None,
) -> dict[PurePosixPath, bytes]:
    images: dict[PurePosixPath, bytes] = {}
    total = markdown_size
    for path in paths:
        content = _read_image(directory, path, references, limit, total, check_asset)
        total += len(content)
        images[path] = content
    return images


def _read_image(  # noqa: PLR0913, PLR0917 - explicit asset budget and boundary
    base: int,
    path: PurePosixPath,
    references: ModuleType,
    limit: int | None,
    total: int,
    check_asset: AssetCheck | None,
) -> bytes:
    missing: str = references.missing_image_message(path.as_posix())
    if path.suffix.casefold() not in SUPPORTED_IMAGE_SUFFIXES:
        raise PackageError(missing)
    return _read_asset(
        base,
        path,
        limit,
        total,
        missing=missing,
        escaping=references.ESCAPING_IMAGE_PATH,
        check_asset=check_asset,
    )


def _read_asset(  # noqa: PLR0913 - shared safe read with asset-specific diagnostics
    base: int,
    path: PurePosixPath,
    limit: int | None,
    total: int,
    *,
    missing: str,
    escaping: str,
    check_asset: AssetCheck | None,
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
        asset = reference_preview(path.as_posix())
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
