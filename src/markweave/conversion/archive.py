"""Bounded validation and in-memory preparation of untrusted document archives."""

from __future__ import annotations

import io
import math
import stat
import struct
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from markweave.config import ConversionLimitSettings
from markweave.conversion.bibliography import read_bibliography
from markweave.conversion.errors import ConversionError, validation_error
from markweave.conversion.image_references import (
    image_destinations,
    is_remote_destination,
    resolve_local_image_path,
)
from markweave.conversion.images import (
    SUPPORTED_IMAGE_SUFFIXES,
    ImageLimits,
    NormalizedImage,
    normalize_conversion_image,
    normalize_image,
)
from markweave.conversion.size_policy import SizeLimit
from markweave.conversion.source_format import (
    INVALID_ENCODING,
    MARKDOWN_SUFFIXES,
    decode_markdown,
)

if TYPE_CHECKING:
    from markweave.config import Settings
    from markweave.conversion.local_settings import LocalConversionSettings

_DESKTOP_FILES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_BIBLIOGRAPHY_SUFFIXES = frozenset({".bib", ".json"})
_READ_CHUNK_BYTES = 64 * 1024
_ZIP_SYSTEM_UNIX = 3
_DIRECTORY_HEADER = struct.Struct("<4s24xHHH12x")
_CENTRAL_DIRECTORY_SIGNATURE = b"PK\x01\x02"
_END_OF_CENTRAL_DIRECTORY = b"PK\x05\x06"
_ZIP64_END_SIGNATURE = b"PK\x06\x06"
_ZIP64_END_AND_LOCATOR_BYTES = 56 + 20
# CPython's EOCD record includes its location after the comment.
_EOCD_SIGNATURE = 0
_EOCD_DIRECTORY_SIZE = 5
_EOCD_LOCATION = 9
_SUPPORTED_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})


@dataclass(frozen=True)
class ArchiveLimits:
    """Configured bounds for archive admission and extraction."""

    max_archive_bytes: int
    max_entries: int
    max_member_uncompressed_bytes: int
    max_total_uncompressed_bytes: int
    max_compression_ratio: float
    max_markdown_bytes: int
    max_images: int
    max_files: int | None = None
    hard_archive_bytes: int | None = None
    hard_total_uncompressed_bytes: int | None = None

    @classmethod
    def from_conversion_settings(
        cls, settings: Settings | LocalConversionSettings
    ) -> ArchiveLimits:
        return cls(
            max_archive_bytes=settings.conversion_upload_max_bytes,
            max_entries=settings.conversion_max_files,
            max_member_uncompressed_bytes=settings.conversion_max_decompressed_bytes,
            max_total_uncompressed_bytes=settings.conversion_max_decompressed_bytes,
            max_compression_ratio=settings.conversion_max_compression_ratio,
            max_markdown_bytes=settings.conversion_upload_max_bytes,
            max_images=settings.conversion_max_images,
            max_files=settings.conversion_max_files,
            hard_archive_bytes=settings.effective_conversion_upload_hard_max_bytes,
            hard_total_uncompressed_bytes=settings.effective_conversion_hard_max_decompressed_bytes,
        )

    def for_confirmed_archive(self, confirmed: bool) -> ArchiveLimits:
        if not confirmed:
            return self
        hard_total = (
            self.hard_total_uncompressed_bytes or self.max_total_uncompressed_bytes
        )
        hard_archive = self.hard_archive_bytes or self.max_archive_bytes
        return replace(
            self,
            max_archive_bytes=hard_archive,
            max_member_uncompressed_bytes=min(
                hard_total,
                self.max_member_uncompressed_bytes
                * hard_total
                // self.max_total_uncompressed_bytes,
            ),
            max_total_uncompressed_bytes=hard_total,
            max_markdown_bytes=min(
                hard_total,
                self.max_markdown_bytes * hard_archive // self.max_archive_bytes,
            ),
        )

    def __post_init__(self) -> None:
        integer_limits = (
            self.max_archive_bytes,
            self.max_entries,
            self.max_member_uncompressed_bytes,
            self.max_total_uncompressed_bytes,
            self.max_markdown_bytes,
            self.max_images,
        )
        if any(type(value) is not int or value <= 0 for value in integer_limits):
            raise ValueError("Archive integer limits must be positive integers")
        if self.max_files is not None and (
            type(self.max_files) is not int or self.max_files <= 0
        ):
            raise ValueError("Archive file limit must be a positive integer")
        if type(self.max_compression_ratio) not in {int, float}:
            raise ValueError(
                "Archive compression ratio must be finite and at least one"
            )
        try:
            valid_ratio = (
                math.isfinite(self.max_compression_ratio)
                and self.max_compression_ratio >= 1.0
            )
        except OverflowError, TypeError, ValueError:
            valid_ratio = False
        if not valid_ratio:
            raise ValueError(
                "Archive compression ratio must be finite and at least one"
            )


@dataclass(frozen=True)
class ApprovedResource:
    """One image normalized to safe raster bytes at its logical package path."""

    path: PurePosixPath
    content: bytes
    media_type: str = "image/png"


@dataclass(frozen=True)
class ApprovedDocument:
    """Selected UTF-8 Markdown and normalized resources from one safe package."""

    markdown: str
    entrypoint: PurePosixPath
    resources: tuple[ApprovedResource, ...]
    image_limits: ImageLimits | None = None
    warnings: tuple[str, ...] = ()
    source_lines: tuple[int, ...] = ()
    bibliographies: tuple[tuple[PurePosixPath, bytes], ...] = ()
    citations_allowed: bool = False
    citation_style_version_id: UUID | None = None
    skipped_archive_paths: frozenset[PurePosixPath] = frozenset()


ImageNormalizer = Callable[[PurePosixPath, bytes, ImageLimits], bytes]


@dataclass(frozen=True)
class _Member:
    info: zipfile.ZipInfo
    path: PurePosixPath
    key: str


def _invalid_archive() -> None:
    raise validation_error("Document archive is invalid.")


def _archive_limit() -> None:
    raise validation_error("Document archive exceeds configured limits.")


def _path_key(path: PurePosixPath) -> str:
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def _safe_member_path(name: str, *, directory: bool, forward: bool) -> PurePosixPath:
    if forward and directory and name == "./":
        return PurePosixPath(".")
    if forward:
        name = name.removeprefix("./")
    inspected = name.removesuffix("/") if directory else name
    if (
        not inspected
        or "\0" in inspected
        or "\\" in inspected
        or inspected.startswith(("/", "//"))
    ):
        _invalid_archive()
    path = PurePosixPath(inspected)
    if (
        path.parts in {(), (".",)}
        or ".." in path.parts
        or ":" in path.parts[0]
        or path.as_posix() != inspected
    ):
        _invalid_archive()
    return path


def _is_regular_member(info: zipfile.ZipInfo) -> bool:
    if info.create_system != _ZIP_SYSTEM_UNIX:
        return True
    file_type = stat.S_IFMT(info.external_attr >> 16)
    if info.is_dir():
        return file_type in {0, stat.S_IFDIR}
    return file_type in {0, stat.S_IFREG}


def _inspect_member(
    info: zipfile.ZipInfo, limits: ArchiveLimits, *, forward: bool
) -> _Member:
    path = _safe_member_path(
        info.orig_filename, directory=info.is_dir(), forward=forward
    )
    if (
        info.flag_bits & 1
        or not _is_regular_member(info)
        or info.compress_type not in _SUPPORTED_COMPRESSION
        or info.file_size < 0
        or info.compress_size < 0
    ):
        _invalid_archive()
    if (
        info.file_size > limits.max_member_uncompressed_bytes
        or info.file_size / max(info.compress_size, 1) > limits.max_compression_ratio
    ):
        _archive_limit()
    if not forward and not info.is_dir():
        suffix = path.suffix.casefold()
        if suffix != ".md" and suffix not in SUPPORTED_IMAGE_SUFFIXES:
            _invalid_archive()
    return _Member(info, path, _path_key(path))


def _reject_file_prefix_collisions(members: tuple[_Member, ...]) -> None:
    file_keys = {member.key for member in members if not member.info.is_dir()}
    for member in members:
        parent = member.path.parent
        while parent.parts not in {(), (".",)}:
            if _path_key(parent) in file_keys:
                _invalid_archive()
            parent = parent.parent


def _desktop_metadata(path: PurePosixPath) -> bool:
    return any(
        name.casefold() in _DESKTOP_FILES
        or name.casefold() == "__macosx"
        or name.startswith("._")
        for name in path.parts
    )


def _select_entrypoint(
    file_members: tuple[_Member, ...], *, forward: bool
) -> PurePosixPath:
    if forward:
        paths = {
            member.key: member.path
            for member in file_members
            if not _desktop_metadata(member.path)
        }
        if "document.md" in paths:
            return paths["document.md"]
        candidates = tuple(
            paths[name] for name in ("readme.md", "index.md") if name in paths
        )
        if not candidates:
            candidates = tuple(
                path
                for path in paths.values()
                if path.suffix.casefold() in MARKDOWN_SUFFIXES
            )
    else:
        for member in file_members:
            if member.path.as_posix() == "document.md":
                return member.path
        candidates = tuple(
            member.path
            for member in file_members
            if member.path.suffix.casefold() == ".md"
        )
    if len(candidates) != 1:
        raise validation_error(
            "Document archive has no unambiguous Markdown entrypoint. "
            "Add document.md, or include only one of README.md and index.md at the ZIP root, "
            "or include a single Markdown file."
        )
    return candidates[0]


def _preflight(
    archive: zipfile.ZipFile, limits: ArchiveLimits, *, forward: bool
) -> tuple[_Member, ...]:
    infos = archive.infolist()
    if not infos:
        _invalid_archive()
    if len(infos) > limits.max_entries:
        _archive_limit()
    members: list[_Member] = []
    keys: set[str] = set()
    total_uncompressed = 0
    file_count = 0
    image_count = 0
    for info in infos:
        member = _inspect_member(info, limits, forward=forward)
        if member.key in keys:
            _invalid_archive()
        keys.add(member.key)
        members.append(member)
        if not info.is_dir():
            file_count += 1
            if limits.max_files is not None and file_count > limits.max_files:
                _archive_limit()
        total_uncompressed += info.file_size
        if total_uncompressed > limits.max_total_uncompressed_bytes:
            _archive_limit()
        if (
            not info.is_dir()
            and member.path.suffix.casefold() in SUPPORTED_IMAGE_SUFFIXES
            and not (forward and _desktop_metadata(member.path))
        ):
            image_count += 1
            if image_count > limits.max_images:
                _archive_limit()
    result = tuple(members)
    _reject_file_prefix_collisions(result)
    return result


def _read_member_bounded(
    archive: zipfile.ZipFile,
    member: _Member,
    limits: ArchiveLimits,
    total_read: int,
    *,
    retain: bool = True,
) -> tuple[bytes, int]:
    payload = bytearray()
    actual_size = 0
    try:
        with archive.open(member.info, "r") as source:
            while True:
                remaining_member = limits.max_member_uncompressed_bytes - actual_size
                remaining_total = (
                    limits.max_total_uncompressed_bytes - total_read - actual_size
                )
                remaining_declared = member.info.file_size - actual_size
                read_size = min(
                    _READ_CHUNK_BYTES,
                    remaining_member + 1,
                    remaining_total + 1,
                    remaining_declared + 1,
                )
                chunk = source.read(max(read_size, 1))
                if not chunk:
                    break
                actual_size += len(chunk)
                if (
                    actual_size > member.info.file_size
                    or actual_size > limits.max_member_uncompressed_bytes
                    or total_read + actual_size > limits.max_total_uncompressed_bytes
                ):
                    _archive_limit()
                if retain:
                    payload.extend(chunk)
    except ConversionError:
        raise
    except (
        EOFError,
        NotImplementedError,
        OSError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        _invalid_archive()
    if actual_size != member.info.file_size:
        _invalid_archive()
    return bytes(payload), total_read + actual_size


def conversion_size_limits(
    data: bytes, upload: SizeLimit, settings: ConversionLimitSettings, *, archive: bool
) -> tuple[SizeLimit, ...]:
    total = (
        _archive_uncompressed_size(data, settings.conversion_max_files)
        if archive
        else None
    )
    if total is None:
        return (upload,)
    return (
        upload,
        SizeLimit(
            "decompressed",
            total,
            settings.conversion_max_decompressed_bytes,
            settings.effective_conversion_hard_max_decompressed_bytes,
        ),
    )


def _check_directory_entry_count(
    data: bytes, stream: io.BytesIO, max_entries: int
) -> None:
    # Reuse the pinned Python ZIP reader's EOCD and ZIP64 locator handling.
    end_record = zipfile._EndRecData(stream)  # ty: ignore[missing-attribute] - pinned CPython
    if end_record is None:
        raise zipfile.BadZipFile("Missing central directory")
    end = end_record[_EOCD_LOCATION]
    if end_record[_EOCD_SIGNATURE] == _ZIP64_END_SIGNATURE and data.startswith(
        _END_OF_CENTRAL_DIRECTORY, end
    ):
        # Earlier Python 3.14 patch releases report the ZIP32 record location
        # for ZIP64 too. Match the offset their ZipFile parser then uses.
        end -= _ZIP64_END_AND_LOCATOR_BYTES
    offset = end - end_record[_EOCD_DIRECTORY_SIZE]
    if offset < 0 or end > len(data):
        raise zipfile.BadZipFile("Invalid central directory size")
    for _ in range(max_entries):
        if offset == end:
            return
        if offset + _DIRECTORY_HEADER.size > end:
            raise zipfile.BadZipFile("Invalid central directory entry")
        signature, name_length, extra_length, comment_length = (
            _DIRECTORY_HEADER.unpack_from(data, offset)
        )
        if signature != _CENTRAL_DIRECTORY_SIGNATURE:
            raise zipfile.BadZipFile("Invalid central directory signature")
        offset += _DIRECTORY_HEADER.size + name_length + extra_length + comment_length
        if offset > end:
            raise zipfile.BadZipFile("Invalid central directory entry length")
    if offset != end:
        _archive_limit()


def _open_bounded_archive(data: bytes, max_entries: int) -> zipfile.ZipFile:
    stream = io.BytesIO(data)
    _check_directory_entry_count(data, stream, max_entries)
    return zipfile.ZipFile(stream)


def _archive_uncompressed_size(data: bytes, max_entries: int) -> int | None:
    """Read the ZIP directory without inflating any member.

    Malformed packages are left to the worker's existing validation path.
    """
    try:
        with _open_bounded_archive(data, max_entries) as archive:
            return sum(info.file_size for info in archive.infolist())
    except OSError, zipfile.BadZipFile, UnicodeError, NotImplementedError:
        return None


def scan_archive_members(
    data: bytes, limits: ArchiveLimits, scan: Callable[[bytes], None]
) -> None:
    """Scan each bounded member independently of the scanner's ZIP handling.

    Structural failures stay on the worker's existing validation path. The
    worker repeats these same bounds before processing any member.
    """

    for payload in _archive_payloads(data, limits):
        scan(payload)


def _archive_payloads(data: bytes, limits: ArchiveLimits) -> Iterator[bytes]:
    try:
        with _open_bounded_archive(data, limits.max_entries) as archive:
            members = _preflight(archive, limits, forward=True)
            total = 0
            for member in members:
                if member.info.file_size:
                    payload, total = _read_member_bounded(
                        archive, member, limits, total
                    )
                    yield payload
    except (
        ConversionError,
        OSError,
        zipfile.BadZipFile,
        UnicodeError,
        NotImplementedError,
    ):
        return


def _read_markdown_member(
    archive: zipfile.ZipFile,
    members: tuple[_Member, ...],
    limits: ArchiveLimits,
    *,
    forward: bool,
) -> tuple[PurePosixPath, str, int]:
    entrypoint = _select_entrypoint(
        tuple(member for member in members if not member.info.is_dir()),
        forward=forward,
    )
    source = next(member for member in members if member.path == entrypoint)
    if source.info.file_size > limits.max_markdown_bytes:
        _archive_limit()
    data, total_read = _read_member_bounded(archive, source, limits, 0)
    try:
        markdown = decode_markdown(data) if forward else data.decode("utf-8")
    except UnicodeError:
        raise validation_error(INVALID_ENCODING) from None
    return entrypoint, markdown, total_read


def read_archive_markdown(data: bytes, limits: ArchiveLimits) -> str:
    """Read only the bounded forward entrypoint of an already scanned upload."""
    try:
        with _open_bounded_archive(data, limits.max_entries) as archive:
            members = _preflight(archive, limits, forward=True)
            return _read_markdown_member(archive, members, limits, forward=True)[1]
    except OSError, zipfile.BadZipFile, UnicodeError, NotImplementedError:
        raise validation_error("Document archive is invalid.") from None


def prepare_archive(  # noqa: PLR0913 - explicit archive and image policy
    data: bytes,
    limits: ArchiveLimits,
    image_limits: ImageLimits,
    *,
    image_normalizer: ImageNormalizer = normalize_image,
    raster_policy: Literal["resize", "reject"] | None = None,
    forward: bool = True,
    discover_images: Callable[[str], tuple[str, ...]] = image_destinations,
) -> ApprovedDocument:
    """Validate a ZIP entirely before returning selected Markdown and safe images."""

    if type(data) is not bytes or not data:
        _invalid_archive()
    if len(data) > limits.max_archive_bytes:
        _archive_limit()
    try:
        archive = _open_bounded_archive(data, limits.max_entries)
    except OSError, zipfile.BadZipFile, UnicodeError, NotImplementedError:
        _invalid_archive()
    with archive:
        members = _preflight(archive, limits, forward=forward)
        entrypoint, markdown, total_read = _read_markdown_member(
            archive, members, limits, forward=forward
        )
        return _prepare_members(
            archive,
            members,
            entrypoint,
            markdown,
            limits,
            image_limits=image_limits,
            total_read=total_read,
            image_normalizer=image_normalizer,
            raster_policy=raster_policy,
            forward=forward,
            discover_images=discover_images,
        )


def _prepare_members(  # noqa: PLR0913 - explicit archive and image boundaries
    archive: zipfile.ZipFile,
    members: tuple[_Member, ...],
    entrypoint: PurePosixPath,
    markdown: str,
    limits: ArchiveLimits,
    *,
    image_limits: ImageLimits,
    total_read: int,
    image_normalizer: ImageNormalizer,
    raster_policy: Literal["resize", "reject"] | None,
    forward: bool,
    discover_images: Callable[[str], tuple[str, ...]],
) -> ApprovedDocument:
    referenced = (
        _referenced_paths(discover_images(markdown), entrypoint) if forward else set()
    )
    resources: list[ApprovedResource] = []
    bibliographies: list[tuple[PurePosixPath, bytes]] = []
    skipped_extras: set[PurePosixPath] = set()
    warnings: list[str] = []
    ignored_images = False
    for member in sorted(members, key=lambda member: member.path):
        path = member.path
        if path == entrypoint:
            continue
        suffix = path.suffix.casefold()
        is_candidate = not member.info.is_dir() and not (
            forward and _desktop_metadata(path)
        )
        is_image = is_candidate and suffix in SUPPORTED_IMAGE_SUFFIXES
        keep_image = is_image and (not forward or path in referenced)
        bibliography = forward and is_candidate and suffix in _BIBLIOGRAPHY_SUFFIXES
        data, total_read = _read_member_bounded(
            archive, member, limits, total_read, retain=keep_image or bibliography
        )
        if keep_image:
            normalized = (
                NormalizedImage(image_normalizer(path, data, image_limits))
                if raster_policy is None
                and (not forward or image_normalizer is not normalize_image)
                else normalize_conversion_image(
                    path, data, image_limits, raster_policy or "reject"
                )
            )
            if type(normalized.content) is not bytes or not normalized.content:
                raise validation_error("Document contains an invalid image.")
            resources.append(
                ApprovedResource(path, normalized.content, normalized.media_type)
            )
            if normalized.animation_warning is not None:
                warnings.append(normalized.animation_warning)
            if normalized.warning is not None:
                warnings.append(normalized.warning)
        elif is_image:
            ignored_images = True
        elif bibliography and _is_bibliography(suffix, data):
            bibliographies.append((path, data))
        elif is_candidate and forward:
            skipped_extras.add(path)
    if ignored_images:
        warnings.append("archive_unused_images: Unreferenced images were skipped.")
    if skipped_extras:
        warnings.append("archive_extra_members: Additional archive files were skipped.")
    return ApprovedDocument(
        markdown,
        entrypoint,
        tuple(resources),
        image_limits,
        tuple(warnings),
        bibliographies=tuple(bibliographies),
        citations_allowed=forward,
        skipped_archive_paths=frozenset(skipped_extras),
    )


def _referenced_paths(
    destinations: tuple[str, ...], entrypoint: PurePosixPath
) -> set[PurePosixPath]:
    referenced: set[PurePosixPath] = set()
    for destination in destinations:
        if not is_remote_destination(destination):
            # The document validator rejects unapproved paths with source locations.
            with suppress(ConversionError):
                referenced.add(resolve_local_image_path(destination, entrypoint))
    return referenced


def _is_bibliography(suffix: str, data: bytes) -> bool:
    if suffix == ".bib":
        return True
    try:
        read_bibliography(data)
    except ConversionError:
        return False
    return True
