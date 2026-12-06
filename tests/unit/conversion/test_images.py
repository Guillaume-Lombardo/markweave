"""Unit tests for bounded local-image normalization."""

from __future__ import annotations

import io
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import cast

import pytest
from PIL import Image

from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.images import (
    ImageLimits,
    _has_external_css_reference,
    normalize_conversion_image,
    normalize_image,
    render_svg_with_cairo,
    validate_normalized_png,
)

pytestmark = pytest.mark.unit


class _FakeCairoSvg(ModuleType):
    svg2png: Callable[..., bytes]


LIMITS = ImageLimits(
    max_source_bytes=100_000,
    max_width_pixels=256,
    max_height_pixels=256,
    max_pixels=65_536,
    max_svg_elements=1_000,
    max_svg_depth=64,
)


def _image_bytes(format_name: str, **save_options: object) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (8, 6), "#336699").save(output, format=format_name, **save_options)
    return output.getvalue()


def _assert_png(data: bytes, size: tuple[int, int] = (8, 6)) -> None:
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.size == size
        assert getattr(image, "n_frames", 1) == 1
        assert "exif" not in image.info


def _blank_svg_renderer(source: bytes, width: int, height: int) -> bytes:
    assert b"svg" in source
    output = io.BytesIO()
    Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize(
    ("suffix", "format_name"),
    [(".png", "PNG"), (".jpg", "JPEG"), (".gif", "GIF"), (".webp", "WEBP")],
)
def test_supported_static_images_are_normalized_to_png(
    suffix: str, format_name: str
) -> None:
    normalized = normalize_image(
        PurePosixPath(f"assets/image{suffix}"),
        _image_bytes(format_name),
        LIMITS,
    )
    _assert_png(normalized)
    assert normalized == normalize_image(
        PurePosixPath(f"assets/image{suffix}"),
        _image_bytes(format_name),
        LIMITS,
    )


def test_jpeg_orientation_is_applied_and_metadata_is_removed() -> None:
    output = io.BytesIO()
    image = Image.new("RGB", (8, 6), "white")
    exif = image.getexif()
    exif[274] = 6
    image.save(output, format="JPEG", exif=exif)
    normalized = normalize_image(
        PurePosixPath("rotated.jpeg"), output.getvalue(), LIMITS
    )
    _assert_png(normalized, (6, 8))


def test_dimensions_are_rechecked_after_exif_orientation() -> None:
    output = io.BytesIO()
    image = Image.new("RGB", (8, 6), "white")
    exif = image.getexif()
    exif[274] = 6
    image.save(output, format="JPEG", exif=exif)
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        normalize_image(
            PurePosixPath("rotated.jpg"),
            output.getvalue(),
            ImageLimits(100_000, 8, 6, 48, 1_000, 64),
        )


def test_indexed_png_partial_transparency_is_preserved() -> None:
    source = io.BytesIO()
    indexed = Image.new("P", (1, 1), 0)
    indexed.putpalette([255, 0, 0, *([0] * 765)])
    indexed.info["transparency"] = bytes([128])
    indexed.save(source, format="PNG")
    normalized = normalize_image(PurePosixPath("alpha.png"), source.getvalue(), LIMITS)
    with Image.open(io.BytesIO(normalized)) as result:
        assert result.mode == "RGBA"
        assert result.getpixel((0, 0)) == (255, 0, 0, 128)


def test_animated_image_is_rejected() -> None:
    output = io.BytesIO()
    frames = [Image.new("RGB", (2, 2), color) for color in ("red", "blue")]
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
    )
    with pytest.raises(ConversionError) as captured:
        normalize_image(PurePosixPath("animated.gif"), output.getvalue(), LIMITS)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert str(captured.value) == "Animated images are not supported."


@pytest.mark.parametrize(
    ("path", "source", "message"),
    [
        ("image.bmp", b"bitmap", "Document contains an unsupported image type."),
        ("image.png", b"not an image", "Document contains an invalid image."),
        ("image.png", b"x" * 100_001, "Document image exceeds configured limits."),
        ("image.jpg", _image_bytes("PNG"), "Document contains an invalid image."),
    ],
)
def test_invalid_types_content_and_source_limits_are_rejected(
    path: str, source: bytes, message: str
) -> None:
    with pytest.raises(ConversionError) as captured:
        normalize_image(PurePosixPath(path), source, LIMITS)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert str(captured.value) == message


def test_raster_dimension_limits_are_checked_before_decode() -> None:
    with pytest.raises(ConversionError) as captured:
        normalize_image(
            PurePosixPath("wide.png"),
            _image_bytes("PNG"),
            ImageLimits(100_000, 7, 256, 65_536, 1_000, 64),
        )
    assert str(captured.value) == "Document image exceeds configured limits."


def test_safe_svg_is_rasterized_deterministically() -> None:
    source = Path("tests/corpus/local-images/assets/safe-local.svg").read_bytes()
    first = normalize_image(
        PurePosixPath("assets/diagram.svg"), source, LIMITS, _blank_svg_renderer
    )
    second = normalize_image(
        PurePosixPath("assets/diagram.svg"), source, LIMITS, _blank_svg_renderer
    )
    assert first == second
    _assert_png(first, (120, 80))


def test_svg_xxe_is_rejected_without_entity_resolution() -> None:
    source = Path("tests/corpus/security/xxe.svg").read_bytes()
    with pytest.raises(ConversionError) as captured:
        normalize_image(PurePosixPath("xxe.svg"), source, LIMITS, _blank_svg_renderer)
    assert captured.value.code is ConversionErrorCode.VALIDATION
    assert str(captured.value) == "Document contains an invalid image."


@pytest.mark.parametrize("fixture", ["script.svg", "remote-xlink.svg"])
def test_hostile_svg_active_content_is_removed_before_rasterization(
    fixture: str,
) -> None:
    source = Path("tests/corpus/security", fixture).read_bytes()
    inspected: list[bytes] = []

    def inspect_renderer(svg: bytes, width: int, height: int) -> bytes:
        inspected.append(svg)
        return _blank_svg_renderer(svg, width, height)

    normalized = normalize_image(
        PurePosixPath(fixture), source, LIMITS, inspect_renderer
    )
    _assert_png(normalized, (10, 10))
    sanitized = inspected[0].lower()
    assert b"script" not in sanitized
    assert b"onclick" not in sanitized
    assert b"example.invalid" not in sanitized
    assert b"xlink:href" not in sanitized


def test_svg_external_css_references_and_foreign_content_are_removed() -> None:
    source = b"""<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">
      <style>@import url(https://example.invalid/style.css);</style>
      <foreignObject><body xmlns="http://www.w3.org/1999/xhtml">bad</body></foreignObject>
      <rect width="10" height="10" style="fill:url(file:///etc/passwd)"/>
    </svg>"""
    inspected: list[bytes] = []

    def inspect_renderer(svg: bytes, width: int, height: int) -> bytes:
        inspected.append(svg)
        return _blank_svg_renderer(svg, width, height)

    normalize_image(PurePosixPath("hostile.svg"), source, LIMITS, inspect_renderer)
    sanitized = inspected[0].lower()
    assert b"example.invalid" not in sanitized
    assert b"file:///" not in sanitized
    assert b"foreignobject" not in sanitized


def test_svg_css_reference_classification_is_fail_closed() -> None:
    assert _has_external_css_reference("fill: url(https://example.invalid/image)")
    assert not _has_external_css_reference("fill: url(#local-gradient)")


def test_svg_escaped_css_url_spelling_is_removed_before_renderer() -> None:
    source = rb"""<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">
      <rect width="10" height="10" style="fill:u\72l(https://example.invalid/a)"
            stroke="u\72l(file:///etc/passwd)"/>
    </svg>"""
    inspected: list[bytes] = []

    def inspect_renderer(svg: bytes, width: int, height: int) -> bytes:
        inspected.append(svg)
        return _blank_svg_renderer(svg, width, height)

    normalize_image(PurePosixPath("escaped.svg"), source, LIMITS, inspect_renderer)
    sanitized = inspected[0].lower()
    assert b"example.invalid" not in sanitized
    assert b"file:///" not in sanitized
    assert b"style=" not in sanitized


def test_svg_safe_inline_style_is_preserved() -> None:
    source = b"""<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">
      <linearGradient id="paint"><stop offset="1" stop-color="#ff0000"/></linearGradient>
      <rect width="10" height="10" style="fill:url(#paint);stroke:#00ff00"/>
    </svg>"""
    inspected: list[bytes] = []

    def inspect_renderer(svg: bytes, width: int, height: int) -> bytes:
        inspected.append(svg)
        return _blank_svg_renderer(svg, width, height)

    normalize_image(PurePosixPath("styled.svg"), source, LIMITS, inspect_renderer)
    sanitized = inspected[0].lower()
    assert b"fill:url(#paint)" in sanitized
    assert b"stroke:#00ff00" in sanitized


def test_deeply_nested_inline_css_is_removed_without_recursion_failure() -> None:
    style = "fill:" + "f(" * 1_500 + "1" + ")" * 1_500
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        f'<rect width="10" height="10" style="{style}"/>'
        "</svg>"
    ).encode()
    inspected: list[bytes] = []

    def inspect_renderer(svg: bytes, width: int, height: int) -> bytes:
        inspected.append(svg)
        return _blank_svg_renderer(svg, width, height)

    normalize_image(PurePosixPath("nested-css.svg"), source, LIMITS, inspect_renderer)
    assert b"style=" not in inspected[0].lower()


def test_normalized_png_validation_does_not_reuse_source_byte_limit() -> None:
    normalized = normalize_image(
        PurePosixPath("image.png"), _image_bytes("PNG"), LIMITS
    )
    output_limits = ImageLimits(1, 256, 256, 65_536, 1_000, 64)
    validate_normalized_png(normalized, output_limits)


@pytest.mark.parametrize(
    "source",
    [
        (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1">'
            + b"<g>" * 65
            + b"</g>" * 65
            + b"</svg>"
        ),
        (
            b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1">'
            + b"<g/>" * 1_000
            + b"</svg>"
        ),
    ],
    ids=["depth", "element-count"],
)
def test_svg_tree_complexity_is_bounded_before_serialization(source: bytes) -> None:
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        normalize_image(
            PurePosixPath("complex.svg"), source, LIMITS, _blank_svg_renderer
        )


@pytest.mark.parametrize(
    "source",
    [
        b"<not-svg/>",
        b"<svg xmlns='http://www.w3.org/2000/svg'>",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"<svg xmlns='http://www.w3.org/2000/svg' width='10em' height='10'/>",
        b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10'/>",
        b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 nope 10'/>",
        b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 inf 10'/>",
    ],
)
def test_svg_structure_and_dimensions_fail_closed(source: bytes) -> None:
    with pytest.raises(ConversionError, match="invalid image"):
        normalize_image(
            PurePosixPath("invalid.svg"), source, LIMITS, _blank_svg_renderer
        )


def test_svg_dimensions_and_renderer_output_are_bounded() -> None:
    source = b"<svg xmlns='http://www.w3.org/2000/svg' width='300' height='1'/>"
    with pytest.raises(ConversionError, match="exceeds configured limits"):
        normalize_image(PurePosixPath("large.svg"), source, LIMITS, _blank_svg_renderer)
    safe = b"<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'/>"
    with pytest.raises(ConversionError, match="invalid image"):
        normalize_image(PurePosixPath("bad.svg"), safe, LIMITS, lambda *_: b"bad")


def test_svg_renderer_preserves_stable_conversion_error() -> None:
    source = b"<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'/>"

    def reject(_source: bytes, _width: int, _height: int) -> bytes:
        raise ConversionError(ConversionErrorCode.VALIDATION, "safe failure")

    with pytest.raises(ConversionError, match="safe failure"):
        normalize_image(PurePosixPath("bad.svg"), source, LIMITS, reject)


def test_cairo_boundary_passes_only_sanitized_bytes_and_fixed_options(mocker) -> None:
    fake = _FakeCairoSvg("cairosvg")
    rendered = _image_bytes("PNG")

    def svg2png(**options: object) -> bytes:
        assert options == {
            "bytestring": b"<svg/>",
            "output_width": 8,
            "output_height": 6,
            "unsafe": False,
        }
        return rendered

    fake.svg2png = svg2png
    mocker.patch.dict(sys.modules, {"cairosvg": fake})
    assert render_svg_with_cairo(b"<svg/>", 8, 6) == rendered


def test_cairo_boundary_maps_engine_failure_to_content_free_error(mocker) -> None:
    fake = _FakeCairoSvg("cairosvg")

    def svg2png(**_options: object) -> bytes:
        raise OSError("sensitive native engine detail")

    fake.svg2png = svg2png
    mocker.patch.dict(sys.modules, {"cairosvg": fake})
    with pytest.raises(ConversionError) as captured:
        render_svg_with_cairo(b"sensitive svg", 8, 6)
    assert str(captured.value) == "Document image could not be rasterized."
    assert "sensitive" not in str(captured.value)


@pytest.mark.parametrize(
    "limits",
    [
        (0, 1, 1, 1, 1, 1),
        (1, True, 1, 1, 1, 1),
        (1, cast("int", 1.0), 1, 1, 1, 1),
        (1, 1, -1, 1, 1, 1),
        (1, 1, 1, 1, 0, 1),
        (1, 1, 1, 1, 1, 0),
    ],
)
def test_image_limits_require_positive_integers(
    limits: tuple[int, int, int, int, int, int],
) -> None:
    with pytest.raises(ValueError, match="positive integers"):
        ImageLimits(*limits)


def test_image_limits_reject_unsafe_svg_nesting_depth() -> None:
    with pytest.raises(ValueError, match="nesting depth cannot exceed 64"):
        ImageLimits(1, 1, 1, 1, 1, 65)


@pytest.mark.parametrize("kind", ["GIF", "WEBP"])
@pytest.mark.parametrize("policy", ["resize", "reject"])
def test_forward_conversion_keeps_first_animation_frame(kind, policy) -> None:
    encoded = io.BytesIO()
    size = (24, 16)
    Image.new("RGB", size, "red").save(
        encoded,
        kind,
        save_all=True,
        append_images=[Image.new("RGB", size, "blue")],
        duration=100,
        lossless=True,
    )
    path = PurePosixPath(f"photo.{kind.lower()}")
    result = normalize_conversion_image(path, encoded.getvalue(), LIMITS, policy)
    assert (
        result.animation_warning is not None
        and "first frame" in result.animation_warning
    )
    with Image.open(io.BytesIO(result.content)) as raster:
        assert getattr(raster, "n_frames", 1) == 1
        assert raster.getpixel((0, 0)) == (255, 0, 0)
    with pytest.raises(ConversionError, match="hard decoding limit"):
        normalize_conversion_image(
            path, encoded.getvalue(), replace(LIMITS, max_decode_pixels=100), policy
        )


@pytest.mark.parametrize(
    ("width", "height"),
    [("72pt", "6pc"), ("1in", "2.54cm"), ("25.4mm", "100%"), ("8em", "9em")],
)
def test_forward_svg_units_and_external_doctype_are_serialized_safely(
    width: str, height: str, mocker
) -> None:
    renderer = mocker.patch(
        "markweave.conversion.images.render_svg_with_cairo",
        side_effect=_blank_svg_renderer,
    )
    svg = (
        '<!DOCTYPE svg SYSTEM "https://schemas.example.test/vector.dtd">'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 96 96">'
        '<rect width="100%" height="100%"/></svg>'
    )
    result = normalize_conversion_image(
        PurePosixPath("art.svg"), svg.encode("utf-16"), LIMITS, "reject"
    )
    sanitized, w, h = renderer.call_args.args
    assert (w, h) == (96, 96)
    assert b"DOCTYPE" not in sanitized
    assert b"schemas.example.test" not in sanitized
    assert b'width="96"' in sanitized
    assert result.warning is None


@pytest.mark.parametrize(
    "doctype",
    [
        "<!DOCTYPE svg []>",
        '<!DOCTYPE svg [<!ENTITY x "sample">]>',
    ],
)
def test_forward_svg_rejects_doctype_subsets_before_rasterization(
    doctype: str, mocker
) -> None:
    renderer = mocker.patch("markweave.conversion.images.render_svg_with_cairo")
    svg = doctype + '<svg xmlns="http://www.w3.org/2000/svg" height="1" width="1"/>'
    with pytest.raises(ConversionError, match="invalid image"):
        normalize_conversion_image(
            PurePosixPath("art.svg"), svg.encode(), LIMITS, "resize"
        )
    renderer.assert_not_called()


def test_forward_oversized_svg_fits_proportionally_or_rejects(mocker) -> None:
    renderer = mocker.patch(
        "markweave.conversion.images.render_svg_with_cairo",
        side_effect=_blank_svg_renderer,
    )
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" height="2in" width="4in"/>'
    path = PurePosixPath("art.svg")
    limits = replace(LIMITS, max_width_pixels=100, max_height_pixels=100)
    with pytest.raises(ConversionError, match="configured limits"):
        normalize_conversion_image(path, svg, limits, "reject")
    renderer.assert_not_called()
    result = normalize_conversion_image(path, svg, limits, "resize")
    assert result.warning == (
        "[image_resize] Image 'art.svg' resized from 384\u00d7192 to 100\u00d750."
    )
    with Image.open(io.BytesIO(result.content)) as raster:
        assert raster.size == (100, 50)
