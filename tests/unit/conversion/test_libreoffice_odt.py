"""Unit and security coverage for isolated LibreOffice ODT export."""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pytest_mock import MockerFixture

from markweave.conversion import libreoffice
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.libreoffice import LibreOfficePdfConverter
from tests.unit.conversion.test_libreoffice import (
    LIMITS,
    TOC_DOCUMENT,
    _config,
    _converter,
    _docx,
)

pytestmark = pytest.mark.unit

_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
_DRAW = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
_TABLE = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
_META = "urn:oasis:names:tc:opendocument:xmlns:meta:1.0"
_MANIFEST = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"
_XLINK = "http://www.w3.org/1999/xlink"


def _content(body: str = "<text:p>safe</text:p>") -> str:
    return (
        f'<office:document-content xmlns:office="{_OFFICE}" xmlns:text="{_TEXT}" '
        f'xmlns:draw="{_DRAW}" xmlns:table="{_TABLE}" xmlns:xlink="{_XLINK}" '
        f'xmlns:meta="{_META}">'
        "<office:body><office:text>"
        f"{body}</office:text></office:body></office:document-content>"
    )


def _odt(  # noqa: PLR0913 - package shape variations
    body: str = "<text:p>safe</text:p>",
    *,
    extra: dict[str, bytes] | None = None,
    mimetype: bytes = b"application/vnd.oasis.opendocument.text",
    mimetype_first: bool = True,
    mimetype_compression: int = zipfile.ZIP_STORED,
    omit: str | None = None,
) -> bytes:
    parts: dict[str, bytes] = {
        "content.xml": _content(body).encode(),
        "styles.xml": f'<office:document-styles xmlns:office="{_OFFICE}"/>'.encode(),
        "META-INF/manifest.xml": b"<manifest/>",
        "Pictures/image.png": b"png",
        **(extra or {}),
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if mimetype_first:
            archive.writestr("mimetype", mimetype, compress_type=mimetype_compression)
        for name, value in parts.items():
            if name != omit:
                archive.writestr(name, value)
        if not mimetype_first:
            archive.writestr("mimetype", mimetype, compress_type=mimetype_compression)
    return output.getvalue()


def _odt_process(mocker: MockerFixture, odt: bytes | None = None) -> Any:
    process = mocker.Mock(pid=321)
    process.wait.return_value = 0

    def start(arguments: list[str], **kwargs: object) -> Any:
        workspace = Path(str(kwargs["cwd"]))
        target = (
            workspace / "source.odt"
            if arguments[-1] == "--prepare-odt"
            else workspace / "output" / "source.odt"
        )
        target.write_bytes(_odt() if odt is None else odt)
        return process

    popen = mocker.patch.object(libreoffice.subprocess, "Popen", side_effect=start)
    mocker.patch.object(libreoffice, "_terminate_group")
    return popen


def test_odt_export_uses_fixed_writer_filter_and_validates_output(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    expected = _odt()
    popen = _odt_process(mocker, expected)
    converter = _converter(tmp_path)

    assert converter.convert_odt(_docx()) == expected
    assert converter.version == "LibreOffice 26.2.5.2 approved-build"
    arguments = popen.call_args.args[0]
    assert "odt:writer8" in arguments
    assert "pdf:writer_pdf_Export" not in arguments
    assert popen.call_args.kwargs["shell"] is False
    assert popen.call_args.kwargs["start_new_session"] is True
    assert not tuple(tmp_path.iterdir())


def test_odt_export_with_toc_saves_populated_writer_indexes(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    mocker.patch.object(libreoffice, "_UNO_PIPE_BASES", (tmp_path,))
    mocker.patch.object(libreoffice.shutil, "which", return_value="/trusted/soffice")
    popen = _odt_process(mocker)

    _converter(tmp_path).convert_odt(_docx(TOC_DOCUMENT), populate_indexes=True)

    arguments = popen.call_args.args[0]
    assert arguments[-1] == "--prepare-odt"
    assert str(libreoffice._INDEX_EXPORT_SCRIPT) in arguments
    assert popen.call_count == 1


@pytest.mark.parametrize(
    ("docx", "limits", "expected"),
    [
        (b"", LIMITS, ConversionErrorCode.INVALID_DOCX),
        (b"invalid", LIMITS, ConversionErrorCode.INVALID_DOCX),
        (
            _docx(),
            replace(LIMITS, max_docx_bytes=1),
            ConversionErrorCode.ODT_LIMIT_EXCEEDED,
        ),
    ],
)
def test_odt_input_is_validated_before_engine_start(
    mocker: MockerFixture,
    tmp_path: Path,
    docx: bytes,
    limits: Any,
    expected: ConversionErrorCode,
) -> None:
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    converter = LibreOfficePdfConverter(_config(tmp_path), limits, {})
    with pytest.raises(ConversionError) as captured:
        converter.convert_odt(docx)
    assert captured.value.code is expected
    popen.assert_not_called()


def test_odt_cancellation_timeout_and_failure_use_odt_codes(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    converter = _converter(tmp_path)
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    with pytest.raises(ConversionError) as cancelled:
        converter.convert_odt(_docx(), lambda: True)
    assert cancelled.value.code is ConversionErrorCode.ODT_CANCELLED
    assert str(cancelled.value) == "ODT conversion was cancelled."
    popen.assert_not_called()

    terminate = mocker.patch.object(libreoffice, "_terminate_group")
    process = mocker.Mock(pid=321)
    popen.return_value = process
    mocker.patch.object(libreoffice.time, "monotonic", side_effect=(0.0, 3.0))
    with pytest.raises(ConversionError) as timed_out:
        converter.convert_odt(_docx())
    assert timed_out.value.code is ConversionErrorCode.ODT_TIMEOUT
    terminate.assert_called_once_with(process, 0.2)

    process.wait.return_value = 7
    mocker.patch.object(libreoffice.time, "monotonic", side_effect=(0.0, 0.1))
    with pytest.raises(ConversionError) as failed:
        converter.convert_odt(_docx())
    assert failed.value.code is ConversionErrorCode.ODT_FAILURE
    assert str(failed.value) == "LibreOffice ODT conversion failed."
    assert not tuple(tmp_path.iterdir())


def test_odt_output_limit_and_missing_output_fail_closed(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    _odt_process(mocker, _odt())
    converter = LibreOfficePdfConverter(
        _config(tmp_path), replace(LIMITS, max_docx_bytes=len(_docx()) + 10), {}
    )
    with pytest.raises(ConversionError) as oversized:
        converter.convert_odt(_docx())
    assert oversized.value.code is ConversionErrorCode.ODT_LIMIT_EXCEEDED

    _odt_process(mocker, b"")
    with pytest.raises(ConversionError) as empty:
        _converter(tmp_path).convert_odt(_docx())
    assert empty.value.code is ConversionErrorCode.INVALID_ODT


def test_odt_workspace_failures_are_stable(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    mocker.patch.object(libreoffice.tempfile, "TemporaryDirectory", side_effect=OSError)
    with pytest.raises(ConversionError) as creation:
        _converter(tmp_path).convert_odt(_docx())
    assert creation.value.code is ConversionErrorCode.WORKSPACE_FAILURE

    for output in (_odt(), b"not an odt"):
        temporary = mocker.Mock()
        temporary.name = str(tmp_path / f"workspace-{len(output)}")
        Path(temporary.name).mkdir()
        temporary.cleanup.side_effect = OSError
        mocker.patch.object(
            libreoffice.tempfile, "TemporaryDirectory", return_value=temporary
        )
        _odt_process(mocker, output)
        with pytest.raises(ConversionError) as cleanup:
            _converter(tmp_path).convert_odt(_docx())
        assert cleanup.value.code is ConversionErrorCode.WORKSPACE_FAILURE


def test_odt_workspace_preparation_failure_is_stable(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    mocker.patch.object(Path, "mkdir", side_effect=OSError)
    with pytest.raises(ConversionError) as preparation:
        _converter(tmp_path).convert_odt(_docx())
    assert preparation.value.code is ConversionErrorCode.WORKSPACE_FAILURE
    popen.assert_not_called()
    assert not tuple(tmp_path.iterdir())


@pytest.mark.parametrize(
    "body",
    [
        '<text:p><text:a xlink:href="#__RefHeading__1">toc</text:a></text:p>',
        '<text:p><text:a xlink:href="https://example.com/">web</text:a></text:p>',
        '<text:p><draw:frame><draw:image xlink:href="Pictures/image.png"/>'
        "</draw:frame></text:p>",
        '<text:p><draw:image xlink:href="./Pictures/"/></text:p>',
    ],
)
def test_odt_validator_accepts_internal_and_safe_navigation(body: str) -> None:
    libreoffice._validate_odt(_odt(body), LIMITS)


def test_odt_validator_accepts_libreoffice_empty_template_reference() -> None:
    xml = _content('<meta:template xlink:href=""/>')
    libreoffice._validate_odt(_odt(extra={"meta.xml": xml.encode()}), LIMITS)


@pytest.mark.parametrize(
    ("odt", "limits"),
    [
        (b"not a zip", LIMITS),
        (_odt(mimetype_first=False), LIMITS),
        (_odt(mimetype_compression=zipfile.ZIP_DEFLATED), LIMITS),
        (_odt(mimetype=b"application/vnd.oasis.opendocument.spreadsheet"), LIMITS),
        (_odt(omit="styles.xml"), LIMITS),
        (_odt(extra={"Basic/script-lc.xml": b"<x/>"}), LIMITS),
        (_odt(extra={"Scripts/python/x.py": b"print(1)"}), LIMITS),
        (_odt(extra={"../escape": b"x"}), LIMITS),
        (_odt(), replace(LIMITS, max_docx_entries=3)),
        (_odt(), replace(LIMITS, max_docx_total_uncompressed_bytes=100)),
        (_odt("<text:p>unclosed"), LIMITS),
        (
            _odt(
                extra={
                    "content.xml": b"<!DOCTYPE x [<!ENTITY e 'x'>]><x>&e;</x>",
                }
            ),
            LIMITS,
        ),
        (_odt("<office:script/>"), LIMITS),
        (_odt("<office:event-listeners/>"), LIMITS),
        (_odt("<draw:object-ole/>"), LIMITS),
        (_odt('<text:a xlink:href="javascript:alert(1)">x</text:a>'), LIMITS),
        (_odt('<text:a xlink:href="file:///etc/passwd">x</text:a>'), LIMITS),
        (_odt('<draw:image xlink:href="https://example.com/x.png"/>'), LIMITS),
        (_odt('<draw:image xlink:href="Pictures/missing.png"/>'), LIMITS),
        (_odt('<draw:image xlink:href="../Pictures/image.png"/>'), LIMITS),
        (_odt('<draw:image xlink:href="/Pictures/image.png"/>'), LIMITS),
        (_odt('<draw:image xlink:href=""/>'), LIMITS),
        (_odt(extra={"Pictures/vector.svg": b"<x/>"}), LIMITS),
        (_odt(extra={"Pictures/vector.SVGZ": b"x"}), LIMITS),
        (
            _odt(extra={"Pictures/sniffed": b"\xef\xbb\xbf <?xml?><SVG onload=''/>"}),
            LIMITS,
        ),
    ],
)
def test_odt_validator_rejects_unsafe_or_unbounded_packages(
    odt: bytes, limits: Any
) -> None:
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_odt(odt, limits)
    assert captured.value.code is ConversionErrorCode.INVALID_ODT
    assert str(captured.value) == "LibreOffice produced an invalid ODT."


@pytest.mark.parametrize(
    ("part", "xml"),
    [
        ("meta.xml", _content("<text:execute-macro/>")),
        ("settings.xml", _content("<text:dde-connection-decl/>")),
        ("Object 1/content.xml", _content("<table:dde-link/>")),
        ("Object 1/styles.xml", _content("<office:dde-source/>")),
        ("META-INF/manifest.xml", _content("<office:event-listeners/>")),
        ("Object 1/content.XML", _content("<office:script/>")),
        ("manifest.rdf", "<unclosed>"),
        ("settings.xml", "<unclosed>"),
        ("meta.xml", "<!DOCTYPE x><x/>"),
        ("meta.xml", _content('<meta:template xlink:href="https://example.com/"/>')),
        ("meta.xml", '<root xml:base="https://example.com/"/>'),
        (
            "Object 1/content.xml",
            _content('<draw:image xlink:href="https://example.com/image.png"/>'),
        ),
    ],
)
def test_odt_validator_checks_every_xml_part(part: str, xml: str) -> None:
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_odt(_odt(extra={part: xml.encode()}), LIMITS)

    assert captured.value.code is ConversionErrorCode.INVALID_ODT


@pytest.mark.parametrize(
    "media_type", ["application/xml", "text/xml", "application/rdf+xml"]
)
def test_odt_validator_checks_manifest_declared_xml(media_type: str) -> None:
    manifest = (
        f'<manifest:manifest xmlns:manifest="{_MANIFEST}">'
        '<manifest:file-entry manifest:full-path="metadata" '
        f'manifest:media-type="{media_type}"/></manifest:manifest>'
    )
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_odt(
            _odt(
                extra={
                    "META-INF/manifest.xml": manifest.encode(),
                    "metadata": b"<open>",
                }
            ),
            LIMITS,
        )

    assert captured.value.code is ConversionErrorCode.INVALID_ODT


_SVG_EXTENSION = (
    b'<a:extLst><a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}">'
    b'<asvg:svgBlip r:embed="rId9"/></a:ext></a:extLst>'
)


def test_svg_blip_extensions_are_removed_before_odt_export() -> None:
    document = (
        b'<w:document><a:blip r:embed="rId8">' + _SVG_EXTENSION + b"</a:blip>"
        b'<a:ext uri="{28A0092B-C50C-407E-A947-70E740481C1C}"/></w:document>'
    )
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr("word/header1.xml", b"<w:hdr>" + _SVG_EXTENSION + b"</w:hdr>")
        archive.writestr("word/media/image.svg", b"<svg><script/></svg>")
    cleaned = libreoffice._without_svg_blips(source.getvalue())

    with zipfile.ZipFile(io.BytesIO(cleaned)) as archive:
        assert archive.read("word/document.xml") == (
            b'<w:document><a:blip r:embed="rId8"><a:extLst></a:extLst></a:blip>'
            b'<a:ext uri="{28A0092B-C50C-407E-A947-70E740481C1C}"/></w:document>'
        )
        assert (
            archive.read("word/header1.xml") == b"<w:hdr><a:extLst></a:extLst></w:hdr>"
        )
        assert archive.read("word/media/image.svg") == b"<svg><script/></svg>"
    unchanged = _docx()
    assert libreoffice._without_svg_blips(unchanged) is unchanged


def test_odt_export_receives_the_docx_without_svg_blips(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    exported: list[bytes] = []
    popen = _odt_process(mocker)
    start = popen.side_effect

    def capture(arguments: list[str], **kwargs: object) -> Any:
        exported.append((Path(str(kwargs["cwd"])) / "source.docx").read_bytes())
        return start(arguments, **kwargs)

    popen.side_effect = capture
    _converter(tmp_path).convert_odt(_docx(_SVG_EXTENSION.decode()))

    with zipfile.ZipFile(io.BytesIO(exported[0])) as archive:
        assert archive.read("word/document.xml") == b"<a:extLst></a:extLst>"


def test_odt_validation_accepts_png_metadata_that_mentions_svg() -> None:
    picture = b"\x89PNG\r\n\x1a\n" + b"tEXtDescription\x00<svg> sample"
    libreoffice._validate_odt(
        _odt(
            '<draw:image xlink:href="Pictures/a.png"/>',
            extra={"Pictures/a.png": picture},
        ),
        LIMITS,
    )


@pytest.mark.parametrize(
    "extension",
    [
        "<a:ext uri='{96DAC541-7B7A-43D3-8B79-37D633B846F1}'><asvg:svgBlip/></a:ext>",
        '<ext uri = "{96dac541-7b7a-43d3-8b79-37d633b846f1}" ><svgBlip/></ext >',
    ],
)
def test_svg_blip_extensions_match_any_quote_case_and_spacing(extension: str) -> None:
    source = _docx(f"<a:blip>{extension}</a:blip>")
    with zipfile.ZipFile(io.BytesIO(libreoffice._without_svg_blips(source))) as archive:
        assert archive.read("word/document.xml") == b"<a:blip></a:blip>"


def test_svg_blip_pattern_ignores_self_closing_extensions() -> None:
    document = (
        '<a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}"/><w:t>kept</w:t></a:ext>'
    )
    source = _docx(document)
    assert libreoffice._without_svg_blips(source) is source


@pytest.mark.parametrize(
    ("document", "expected"),
    [("safe", []), (_SVG_EXTENSION.decode(), [libreoffice.ODT_SVG_FALLBACK_WARNING])],
)
def test_odt_export_warns_only_when_an_svg_fallback_is_used(
    mocker: MockerFixture, tmp_path: Path, document: str, expected: list[str]
) -> None:
    _odt_process(mocker)
    warnings: list[str] = []

    _converter(tmp_path).convert_odt(_docx(document), warnings=warnings)

    assert warnings == expected
