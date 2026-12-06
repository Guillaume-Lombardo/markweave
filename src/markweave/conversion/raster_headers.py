"""Inspect raster dimensions without opening a decoder."""

from __future__ import annotations

import struct
from collections.abc import Iterator

from markweave.conversion.errors import ConversionError, validation_error

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_HEADER_BYTES = 33
_PNG_CHUNK_HEADER = struct.Struct(">I4s")
_PNG_CRC_BYTES = 4
_JPEG_SOI = b"\xff\xd8"
_JPEG_MARKER_PREFIX = 0xFF
_JPEG_START_OF_SCAN = 0xDA
_JPEG_DEFINE_HIERARCHY = 0xDE
_JPEG_TEMPORARY = 0x01
_JPEG_FRAME_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_JPEG_FRAME_BYTES = 8
_JPEG_LENGTH_BYTES = 2
_GIF_SCREEN = struct.Struct("<HHB")
_GIF_FRAME = struct.Struct("<HHHHB")
_GIF_HEADER_BYTES = 13
_GIF_IMAGE_DESCRIPTOR = 0x2C
_GIF_EXTENSION = 0x21
_GIF_APPLICATION_EXTENSION = 0xFF
_WEBP_HEADER_BYTES = 12
_WEBP_CANVAS_BYTES = 10
_VP8_HEADER_BYTES = 10
_VP8L_HEADER_BYTES = 5
_VP8L_SIGNATURE = 0x2F
_WEBP_CHUNK_HEADER = struct.Struct("<4sI")
_WEBP_FLAG_ANIMATED = 0x02
_VP8_DIMENSION_MASK = (1 << 14) - 1


def png_canvas(data: bytes) -> tuple[int, int]:
    """Read IHDR and rule out a second canvas header before the image data."""
    if len(data) < _PNG_HEADER_BYTES or not data.startswith(
        _PNG_SIGNATURE + b"\x00\x00\x00\x0dIHDR"
    ):
        raise _invalid_image()
    offset = _PNG_HEADER_BYTES
    while offset + _PNG_CHUNK_HEADER.size <= len(data):
        length, kind = _PNG_CHUNK_HEADER.unpack_from(data, offset)
        offset += _PNG_CHUNK_HEADER.size + length + _PNG_CRC_BYTES
        if offset > len(data) or kind in {b"IHDR", b"IEND", b"fdAT"}:
            break
        if kind == b"IDAT":
            return struct.unpack_from(">II", data, 16)
    raise _invalid_image()


def jpeg_canvas(data: bytes) -> tuple[int, int]:
    """Read the frame dimensions from marker segments before the first scan."""
    if not data.startswith(_JPEG_SOI):
        raise _invalid_image()
    offset = len(_JPEG_SOI)
    dimensions = None
    while offset < len(data) and data[offset] == _JPEG_MARKER_PREFIX:
        while offset < len(data) and data[offset] == _JPEG_MARKER_PREFIX:
            offset += 1
        if offset >= len(data):
            break
        marker = data[offset]
        offset += 1
        if marker == _JPEG_TEMPORARY:
            continue
        if marker == _JPEG_DEFINE_HIERARCHY:
            break  # Hierarchical JPEG can supply a second canvas size.
        if marker in {0x00, 0xD8, 0xD9} or offset + _JPEG_LENGTH_BYTES > len(data):
            break
        length = int.from_bytes(data[offset : offset + _JPEG_LENGTH_BYTES], "big")
        if length < _JPEG_LENGTH_BYTES or offset + length > len(data):
            break
        if marker == _JPEG_START_OF_SCAN:
            if dimensions is not None:
                return dimensions
            break
        if marker in _JPEG_FRAME_MARKERS:
            if dimensions is not None or length < _JPEG_FRAME_BYTES:
                break
            height, width = struct.unpack_from(">HH", data, offset + 3)
            dimensions = width, height
        offset += length
    raise _invalid_image()


def gif_canvas(data: bytes) -> tuple[int, int]:
    """Read the logical screen and first frame extent without opening Pillow."""
    if data[:6] not in {b"GIF87a", b"GIF89a"} or len(data) < _GIF_HEADER_BYTES:
        raise _invalid_image()
    width, height, flags = _GIF_SCREEN.unpack_from(data, 6)
    offset = _GIF_HEADER_BYTES
    if flags & 0x80:
        offset += 3 << ((flags & 7) + 1)
    while offset < len(data):
        marker = data[offset]
        if marker == _GIF_IMAGE_DESCRIPTOR:
            if offset + 1 + _GIF_FRAME.size > len(data):
                break
            x, y, frame_width, frame_height, _ = _GIF_FRAME.unpack_from(
                data, offset + 1
            )
            return max(width, x + frame_width), max(height, y + frame_height)
        if marker != _GIF_EXTENSION:
            break
        offset = _skip_gif_extension(data, offset)
    raise _invalid_image()


def _skip_gif_extension(data: bytes, marker_offset: int) -> int:
    offset = marker_offset + 2
    if offset >= len(data) or data[offset] == 0:
        raise _invalid_image()
    first_end = offset + 1 + data[offset]
    if (
        data[marker_offset + 1] == _GIF_APPLICATION_EXTENSION
        and data.startswith(b"NETSCAPE2.0", offset + 1, first_end)
        and (first_end >= len(data) or data[first_end] == 0)
    ):
        raise _invalid_image()
    while offset < len(data):
        length = data[offset]
        offset += length + 1
        if length == 0:
            break
    return offset


def _webp_chunks(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    while start + _WEBP_CHUNK_HEADER.size <= end:
        kind, length = _WEBP_CHUNK_HEADER.unpack_from(data, start)
        payload = start + _WEBP_CHUNK_HEADER.size
        start = payload + length + (length % 2)
        if start > end:
            raise _invalid_image()
        yield kind, payload, length
    if start != end:
        raise _invalid_image()


def webp_dimensions(  # noqa: PLR0912 - fixed RIFF chunk checks
    data: bytes, *, allow_animation: bool = False
) -> Iterator[tuple[int, int]]:
    """Check RIFF WebP canvas, frame extents, and coded dimension headers."""

    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise _invalid_image()
    end = int.from_bytes(data[4:8], "little") + 8
    if end != len(data) or end < _WEBP_HEADER_BYTES:
        raise _invalid_image()
    canvas = None
    animated = frame_seen = False
    for kind, start, length in _webp_chunks(data, _WEBP_HEADER_BYTES, end):
        if kind == b"VP8X":
            if canvas is not None or length != _WEBP_CANVAS_BYTES:
                raise _invalid_image()
            animated = bool(data[start] & _WEBP_FLAG_ANIMATED)
            if animated and not allow_animation:
                raise validation_error("Animated images are not supported.")
            canvas = (_uint24(data, start + 4) + 1, _uint24(data, start + 7) + 1)
            yield canvas
        elif kind in {b"ANIM", b"ANMF"}:
            if not allow_animation:
                raise validation_error("Animated images are not supported.")
            if not animated or canvas is None:
                raise _invalid_image()
            if kind == b"ANMF":
                yield _webp_animation_frame(data, start, length, canvas)
                frame_seen = True
        elif kind in {b"VP8 ", b"VP8L"}:
            if frame_seen or animated:
                raise _invalid_image()
            frame_seen = True
            yield _webp_frame(
                kind, data[start : start + min(length, _VP8_HEADER_BYTES)]
            )
    if not frame_seen:
        raise _invalid_image()


def _uint24(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 3], "little")


def _webp_animation_frame(
    data: bytes, start: int, length: int, canvas: tuple[int, int]
) -> tuple[int, int]:
    frame_header_bytes = 16
    if length <= frame_header_bytes:
        raise _invalid_image()
    width, height = _uint24(data, start + 6) + 1, _uint24(data, start + 9) + 1
    if (
        2 * _uint24(data, start) + width > canvas[0]
        or 2 * _uint24(data, start + 3) + height > canvas[1]
    ):
        raise _invalid_image()
    coded = None
    for kind, payload, size in _webp_chunks(
        data, start + frame_header_bytes, start + length
    ):
        if kind in {b"VP8 ", b"VP8L"}:
            if coded is not None:
                raise _invalid_image()
            coded = _webp_frame(
                kind, data[payload : payload + min(size, _VP8_HEADER_BYTES)]
            )
    if coded != (width, height):
        raise _invalid_image()
    return width, height


def _webp_frame(kind: bytes, header: bytes) -> tuple[int, int]:
    if kind == b"VP8L":
        if len(header) < _VP8L_HEADER_BYTES or header[0] != _VP8L_SIGNATURE:
            raise _invalid_image()
        bits = int.from_bytes(header[1:5], "little")
        return (bits & _VP8_DIMENSION_MASK) + 1, (
            (bits >> 14) & _VP8_DIMENSION_MASK
        ) + 1
    if len(header) < _VP8_HEADER_BYTES or header[3:6] != b"\x9d\x01\x2a":
        raise _invalid_image()
    width, height = struct.unpack_from("<HH", header, 6)
    return width & _VP8_DIMENSION_MASK, height & _VP8_DIMENSION_MASK


def _invalid_image() -> ConversionError:
    return validation_error("Document contains an invalid image.")
