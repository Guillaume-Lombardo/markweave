"""Unit and security coverage for isolated LibreOffice PDF conversion."""

from __future__ import annotations

import io
import json
import signal
import stat
import zipfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from pypdf import PdfWriter, get_configuration
from pypdf import filters as pypdf_filters
from pypdf.errors import LimitReachedError, PyPdfError
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    ContentStream,
    DecodedStreamObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    TextStringObject,
)
from pytest_mock import MockerFixture

from markweave.conversion import libreoffice
from markweave.conversion.document_options import DocumentOptions, PdfProfile
from markweave.conversion.engine_launcher import ENGINE_UNAVAILABLE_EXIT_STATUS
from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.libreoffice import (
    LibreOfficeConfig,
    LibreOfficePdfConverter,
    PdfLimits,
    PdfTraceabilityContext,
)

pytestmark = pytest.mark.unit
LIMITS = PdfLimits(
    max_docx_bytes=1_000_000,
    max_docx_entries=1_000,
    max_docx_member_uncompressed_bytes=1_000_000,
    max_docx_total_uncompressed_bytes=2_000_000,
    max_docx_compression_ratio=100.0,
    max_pdf_bytes=1_000_000,
    max_pdf_decoded_stream_bytes=1_000_000,
    max_pages=10,
    max_pdf_objects=1_000,
    max_pdf_object_depth=40,
)
TRACE = PdfTraceabilityContext(
    application_version="0.1.0",
    conversion_contract_version="1",
    template_id="template-id",
    template_version="template-version",
    template_sha256="1" * 64,
    pandoc_version="3.10.2",
    pandoc_reader="commonmark_x",
    mermaid_version="11.12.0",
    chromium_version="140.0.7339.207",
    font_manifest_sha256="2" * 64,
)


def _docx(document: str = "safe") -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name in ("[Content_Types].xml", "_rels/.rels"):
            archive.writestr(name, b"safe")
        archive.writestr("word/document.xml", document)
    return output.getvalue()


def _pdf(*, pages: int = 1, active: bool = False, encrypted: bool = False) -> bytes:
    output = io.BytesIO()
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    if active:
        writer.root_object[NameObject("/OpenAction")] = TextStringObject("unsafe")
    if encrypted:
        writer.encrypt("secret")
    writer.write(output)
    return output.getvalue()


_PDFA_PURPOSE = NameObject("/GTS_PDFA1")


def _profile_pdf(
    *,
    tagged: bool = False,
    empty_tags: bool = False,
    xmp: bytes | None = None,
    output_intent: PdfObject | None = _PDFA_PURPOSE,
    font: str = "embedded",
) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    if tagged:
        writer.root_object[NameObject("/MarkInfo")] = writer._add_object(
            DictionaryObject({NameObject("/Marked"): BooleanObject(True)})
        )
        elements = ArrayObject()
        if not empty_tags:
            elements.append(
                writer._add_object(
                    DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/StructElem"),
                            NameObject("/S"): NameObject("/Document"),
                        }
                    )
                )
            )
        writer.root_object[NameObject("/StructTreeRoot")] = writer._add_object(
            DictionaryObject({NameObject("/K"): elements})
        )
    if xmp is not None:
        metadata = DecodedStreamObject()
        metadata.set_data(xmp)
        writer.root_object[NameObject("/Metadata")] = writer._add_object(metadata)
        if output_intent is not None:
            color_profile = DecodedStreamObject()
            color_profile.set_data(b"fixture color profile")
            intent = DictionaryObject(
                {
                    NameObject("/S"): writer._add_object(output_intent),
                    NameObject("/DestOutputProfile"): writer._add_object(color_profile),
                }
            )
            writer.root_object[NameObject("/OutputIntents")] = ArrayObject([intent])
    font_dictionary = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
        }
    )
    if font == "embedded":
        stream = DecodedStreamObject()
        stream.set_data(b"fixture font content")
        font_dictionary[NameObject("/FontDescriptor")] = writer._add_object(
            DictionaryObject({NameObject("/FontFile"): writer._add_object(stream)})
        )
    elif font == "type3":
        font_dictionary[NameObject("/Subtype")] = NameObject("/Type3")
    writer.pages[0][NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_dictionary})}
    )
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


_PDF_A_XMP = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
    xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/">
  <rdf:Description pdfaid:part="2"><pdfaid:conformance>B</pdfaid:conformance></rdf:Description>
</rdf:RDF>"""


@pytest.mark.parametrize(
    ("profile", "pdf", "applied"),
    [
        (PdfProfile.PDF_A_2B, _profile_pdf(xmp=_PDF_A_XMP), True),
        (PdfProfile.PDF_A_2B, _profile_pdf(xmp=_PDF_A_XMP, output_intent=None), False),
        (
            PdfProfile.PDF_A_2B,
            _profile_pdf(xmp=_PDF_A_XMP, output_intent=TextStringObject("/GTS_PDFA1")),
            False,
        ),
        (PdfProfile.PDF_A_2B, _profile_pdf(xmp=b"not an XMP packet"), False),
        (PdfProfile.PDF_A_2B, _profile_pdf(), False),
        (PdfProfile.TAGGED, _profile_pdf(tagged=True), True),
        (PdfProfile.TAGGED, _profile_pdf(tagged=True, font="type3"), True),
        (PdfProfile.TAGGED, _profile_pdf(tagged=True, font="missing"), False),
        (PdfProfile.TAGGED, _profile_pdf(tagged=True, empty_tags=True), False),
        (PdfProfile.TAGGED, _profile_pdf(), False),
    ],
)
def test_profile_checks_structure_and_embedding(
    profile: PdfProfile, pdf: bytes, applied: bool
) -> None:
    pages, profile_applied = libreoffice._validate_pdf(pdf, LIMITS, profile)
    assert len(pages) == 1
    assert profile_applied is applied


def test_unreadable_pdfa_metadata_leaves_the_safe_pdf_available(
    mocker: MockerFixture,
) -> None:
    pdf = _profile_pdf(xmp=_PDF_A_XMP)
    mocker.patch.object(
        DecodedStreamObject, "get_data", side_effect=NotImplementedError
    )
    pages, profile_applied = libreoffice._validate_pdf(pdf, LIMITS, PdfProfile.PDF_A_2B)
    assert len(pages) == 1
    assert profile_applied is False


@pytest.mark.parametrize(
    ("profile", "switch", "pdf"),
    [
        (PdfProfile.PDF_A_2B, ("SelectPdfVersion", "2"), _profile_pdf(xmp=_PDF_A_XMP)),
        (PdfProfile.TAGGED, ("UseTaggedPDF", "true"), _profile_pdf(tagged=True)),
        (PdfProfile.STANDARD, None, _pdf()),
    ],
)
def test_profile_uses_fixed_cli_filter_arguments(
    tmp_path: Path,
    mocker: MockerFixture,
    profile: PdfProfile,
    switch: tuple[str, str] | None,
    pdf: bytes,
) -> None:
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(arguments: list[str], workspace: Path) -> Any:
        assert Path(arguments[-1]) == workspace / "source.docx"
        export_filter = arguments[arguments.index("--convert-to") + 1]
        if switch is None:
            assert export_filter == "pdf:writer_pdf_Export"
            assert (
                f"-env:UserInstallation={(workspace / 'profile').as_uri()}" in arguments
            )
        else:
            assert (
                f"-env:UserInstallation={(workspace / 'profile-export').as_uri()}"
                in arguments
            )
            filter_data = json.loads(
                export_filter.removeprefix("pdf:writer_pdf_Export:")
            )
            name, value = switch
            assert filter_data[name]["value"] == value
            assert filter_data["EmbedStandardFonts"]["value"] == "true"
            assert "PDFUACompliance" not in filter_data
        outdir = Path(arguments[arguments.index("--outdir") + 1])
        (outdir / "source.pdf").write_bytes(pdf)
        return process

    mocker.patch.object(LibreOfficePdfConverter, "_start", side_effect=start)
    mocker.patch.object(libreoffice, "_terminate_group")
    result = _converter(tmp_path).convert(
        _docx(), replace(TRACE, document_options=DocumentOptions(pdf_profile=profile))
    )
    manifest = json.loads(result.manifest.canonical_json())
    assert result.warnings == ()
    assert manifest["document_options"]["pdf_profile"] == profile
    if profile is PdfProfile.STANDARD:
        assert "pdf_profile_applied" not in manifest
    else:
        assert manifest["schema_version"] == 4
        assert manifest["pdf_profile_applied"] is True


@pytest.mark.parametrize(
    ("attempt", "expects_retry"),
    [
        ("ignored-filter", False),
        ("unsafe", True),
        ("no-file", True),
        ("engine-error", True),
    ],
)
def test_unmet_pdf_profile_returns_safe_result_with_warning(
    tmp_path: Path, mocker: MockerFixture, attempt: str, expects_retry: bool
) -> None:
    def start(arguments: list[str], _workspace: Path) -> Any:
        process = mocker.Mock()
        outdir = Path(arguments[arguments.index("--outdir") + 1])
        process.wait.return_value = 0
        if outdir.name == "output" or attempt == "ignored-filter":
            (outdir / "source.pdf").write_bytes(_pdf())
        elif attempt == "unsafe":
            (outdir / "source.pdf").write_bytes(_pdf(active=True))
        elif attempt == "engine-error":
            process.wait.return_value = 7
        return process

    launched = mocker.patch.object(LibreOfficePdfConverter, "_start", side_effect=start)
    mocker.patch.object(libreoffice, "_terminate_group")
    result = _converter(tmp_path).convert(
        _docx(),
        replace(TRACE, document_options=DocumentOptions(pdf_profile=PdfProfile.TAGGED)),
    )
    assert launched.call_count == (2 if expects_retry else 1)
    assert result.manifest.pdf_profile_applied is False
    assert len(result.warnings) == 1
    assert "tagged" in result.warnings[0]
    assert libreoffice._validate_pdf(result.pdf, LIMITS)[0]


def test_pdf_profile_does_not_retry_engine_unavailability(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    process = mocker.Mock()
    process.wait.return_value = ENGINE_UNAVAILABLE_EXIT_STATUS
    start = mocker.patch.object(LibreOfficePdfConverter, "_start", return_value=process)
    mocker.patch.object(libreoffice, "_terminate_group")
    with pytest.raises(ConversionError) as error:
        _converter(tmp_path).convert(
            _docx(),
            replace(
                TRACE, document_options=DocumentOptions(pdf_profile=PdfProfile.TAGGED)
            ),
        )
    assert error.value.code is ConversionErrorCode.LIBREOFFICE_UNAVAILABLE
    start.assert_called_once()


def _config(tmp_path: Path) -> LibreOfficeConfig:
    return LibreOfficeConfig(
        "soffice",
        "LibreOffice 26.2.5.2 approved-build",
        2.0,
        0.2,
        0.05,
        tmp_path,
    )


def _converter(tmp_path: Path) -> LibreOfficePdfConverter:
    return LibreOfficePdfConverter(
        _config(tmp_path),
        LIMITS,
        {
            "PATH": "/bin",
            "FONTCONFIG_FILE": "/fonts.conf",
            "FONTCONFIG_PATH": "/fonts",
            "SECRET": "must-not-pass",
        },
    )


def _successful_process(
    mocker: MockerFixture, pdf: bytes | None = None
) -> tuple[Any, Any]:
    process = mocker.Mock(pid=321)
    process.wait.return_value = 0

    def start(*_: object, **kwargs: object) -> Any:
        workspace = Path(str(kwargs["cwd"]))
        (workspace / "output" / "source.pdf").write_bytes(pdf or _pdf())
        return process

    popen = mocker.patch.object(libreoffice.subprocess, "Popen", side_effect=start)
    mocker.patch.object(libreoffice, "_terminate_group")
    return process, popen


TOC_DOCUMENT = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:instrText>TOC \\o "1-2"</w:instrText></w:document>'
)


def test_profile_with_toc_exports_prepared_document_via_cli(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    mocker.patch.object(libreoffice, "_UNO_PIPE_BASES", (tmp_path,))
    mocker.patch.object(libreoffice.shutil, "which", return_value="/trusted/soffice")
    process = mocker.Mock()
    process.wait.return_value = 0

    def start(args: list[str], workspace: Path) -> Any:
        if args[-1] == "--prepare-odt":
            (workspace / "source.odt").write_bytes(b"prepared document")
        else:
            assert args[-1] == str(workspace / "source.odt")
            assert '"SelectPdfVersion":{"type":"long","value":"2"}' in args[-4]
            (workspace / "profile-output" / "source.pdf").write_bytes(
                _profile_pdf(xmp=_PDF_A_XMP)
            )
        return process

    launch = mocker.patch.object(LibreOfficePdfConverter, "_start", side_effect=start)
    mocker.patch.object(libreoffice, "_terminate_group")
    result = _converter(tmp_path).convert(
        _docx(TOC_DOCUMENT),
        replace(
            TRACE,
            document_options=DocumentOptions(toc=True, pdf_profile=PdfProfile.PDF_A_2B),
        ),
    )
    assert launch.call_count == 2
    assert result.manifest.pdf_profile_applied is True
    assert not result.warnings


@pytest.mark.parametrize("bundled", [True, False])
def test_pdf_index_export_uses_the_same_isolated_launcher(
    tmp_path: Path, mocker: MockerFixture, bundled: bool
) -> None:
    soffice = tmp_path / "soffice"
    interpreter = tmp_path / "python"
    if bundled:
        interpreter.touch()
    mocker.patch.object(libreoffice, "_UNO_PIPE_BASES", (tmp_path,))
    if not bundled:
        mocker.patch.object(libreoffice.pwd, "getpwuid", side_effect=KeyError)
    mocker.patch.object(libreoffice.shutil, "which", return_value=str(soffice))
    _process, popen = _successful_process(mocker)
    options = DocumentOptions(True, 2, False)

    result = _converter(tmp_path).convert(
        _docx(TOC_DOCUMENT), replace(TRACE, document_options=options)
    )

    argv = popen.call_args.args[0]
    assert argv[-4:-1] == [
        str(interpreter if bundled else Path("/usr/bin/python3")),
        str(libreoffice._INDEX_EXPORT_SCRIPT),
        str(soffice),
    ]
    assert argv[-1].startswith("markweave_") and argv[-1].endswith("/uno")
    assert not list(tmp_path.glob("OSL_PIPE_*"))
    assert "engine_launcher.py" in argv[3]
    assert popen.call_args.kwargs["start_new_session"] is True
    assert json.loads(result.manifest.canonical_json())["document_options"] == {
        "toc": True,
        "toc_depth": 2,
        "number_sections": False,
    }


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ("<document/>", ConversionErrorCode.INVALID_DOCX),
        (
            TOC_DOCUMENT.removesuffix("</w:document>") + "<broken",
            ConversionErrorCode.INVALID_DOCX,
        ),
        (
            "<!DOCTYPE bad [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><bad>&e;</bad>",
            ConversionErrorCode.INVALID_DOCX,
        ),
        (TOC_DOCUMENT, ConversionErrorCode.LIBREOFFICE_UNAVAILABLE),
    ],
)
def test_pdf_index_export_rejects_invalid_fields_before_starting(
    tmp_path: Path, mocker: MockerFixture, document: str, expected: ConversionErrorCode
) -> None:
    mocker.patch.object(libreoffice.shutil, "which", return_value=None)
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    with pytest.raises(ConversionError) as failure:
        _converter(tmp_path).convert(
            _docx(document),
            replace(TRACE, document_options=DocumentOptions(True, 2, False)),
        )
    assert failure.value.code is expected
    popen.assert_not_called()


def test_private_uno_pipe_directory_restricts_an_unregistered_uid(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    mocker.patch.object(libreoffice, "_UNO_PIPE_BASES", (tmp_path,))
    mocker.patch.object(libreoffice.pwd, "getpwuid", side_effect=KeyError)
    with libreoffice.ExitStack() as cleanup:
        name = libreoffice._private_uno_pipe(cleanup)
        directory = (tmp_path / f"OSL_PIPE_{name}").parent
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert not directory.exists()


@pytest.mark.parametrize(
    "arguments",
    (
        ("", "version", 1.0, 1.0, 0.1, None),
        ("bad\0path", "version", 1.0, 1.0, 0.1, None),
        ("soffice", " ", 1.0, 1.0, 0.1, None),
        ("soffice", "version", 0.0, 1.0, 0.1, None),
        ("soffice", "version", 1.0, float("inf"), 0.1, None),
        ("soffice", "version", 1.0, 1.0, True, None),
        ("soffice", "version", 1.0, 1.0, 0.1, Path("/absent")),
    ),
)
def test_configuration_rejects_unsafe_or_unbounded_values(
    arguments: tuple[str, str, float, float, float, Path | None],
) -> None:
    with pytest.raises(ValueError):
        LibreOfficeConfig(*arguments)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("max_docx_bytes", 0),
        ("max_docx_entries", 0),
        ("max_docx_member_uncompressed_bytes", 0),
        ("max_docx_total_uncompressed_bytes", 0),
        ("max_pdf_bytes", True),
        ("max_pdf_decoded_stream_bytes", 0),
        ("max_pages", -1),
        ("max_pdf_objects", 0),
        ("max_pdf_object_depth", 0),
    ),
)
def test_limits_require_positive_integers(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        replace(LIMITS, **{field: value})


@pytest.mark.parametrize("value", (0.99, float("inf"), True))
def test_docx_compression_ratio_must_be_explicit_and_bounded(value: object) -> None:
    with pytest.raises(ValueError):
        replace(LIMITS, max_docx_compression_ratio=value)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("application_version", ""),
        ("template_id", "bad\nvalue"),
        ("template_version", "x" * 257),
        ("template_sha256", "A" * 64),
        ("font_manifest_sha256", "0" * 63),
    ),
)
def test_traceability_context_rejects_unsafe_metadata(field: str, value: str) -> None:
    with pytest.raises(ValueError):
        replace(TRACE, **{field: value})


def test_traceability_context_accepts_only_consistent_pandoc_default_mode() -> None:
    default = replace(
        TRACE,
        template_mode="pandoc-default",
        template_id=None,
        template_version=None,
        template_sha256=None,
    )
    assert default.template_id is None
    with pytest.raises(ValueError, match="Invalid PDF template traceability mode"):
        replace(default, template_id="invented")


def test_traceability_context_accepts_only_digest_bound_local_file_mode() -> None:
    local = replace(
        TRACE,
        template_mode="local-file",
        template_id=None,
        template_version=None,
        template_sha256="a" * 64,
    )
    assert local.template_sha256 == "a" * 64
    for field in ("template_id", "template_version"):
        with pytest.raises(ValueError, match="Invalid PDF template traceability mode"):
            replace(local, **{field: "invented"})
    for digest in (None, "A" * 64):
        with pytest.raises(ValueError, match="lowercase SHA-256"):
            replace(local, template_sha256=digest)


def test_environment_is_allowlisted_and_workspace_scoped(tmp_path: Path) -> None:
    environment = libreoffice._environment(
        tmp_path,
        {
            "PATH": "/bin",
            "FONTCONFIG_FILE": "/fonts.conf",
            "FONTCONFIG_PATH": "/fonts",
            "SECRET": "hidden",
        },
    )
    assert environment == {
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "PATH": "/bin",
        "FONTCONFIG_FILE": "/fonts.conf",
        "FONTCONFIG_PATH": "/fonts",
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path / "tmp"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }


def test_success_uses_fixed_isolated_arguments_and_canonical_manifest(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    expected_pdf = _pdf()
    _, popen = _successful_process(mocker, expected_pdf)
    artifact = _converter(tmp_path).convert(_docx(), TRACE)
    assert artifact.pdf == expected_pdf
    manifest = artifact.manifest
    assert manifest.schema_version == 2
    assert manifest.output_pdf_bytes == len(expected_pdf)
    assert manifest.pages[0].width_points == 612
    decoded = json.loads(manifest.canonical_json())
    assert decoded["template_id"] == "template-id"
    assert decoded["template_mode"] == "versioned"
    assert decoded["export_filter"] == "pdf:writer_pdf_Export"
    assert decoded["output_format"] == "pdf"
    assert decoded["source_docx_sha256"] != decoded["output_pdf_sha256"]
    assert b"/tmp/" not in manifest.canonical_json()
    arguments = popen.call_args.args[0]
    assert arguments[5:9] == [
        "--headless",
        "--nologo",
        "--nodefault",
        "--nofirststartwizard",
    ]
    assert "pdf:writer_pdf_Export" in arguments
    assert popen.call_args.kwargs["shell"] is False
    assert popen.call_args.kwargs["start_new_session"] is True
    assert popen.call_args.kwargs["close_fds"] is True
    assert not tuple(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("docx", "limits", "expected"),
    (
        (b"invalid", LIMITS, ConversionErrorCode.INVALID_DOCX),
        (
            _docx(),
            replace(LIMITS, max_docx_bytes=1),
            ConversionErrorCode.PDF_LIMIT_EXCEEDED,
        ),
    ),
    ids=("invalid-docx", "docx-over-limit"),
)
def test_input_is_validated_before_engine_start(
    mocker: MockerFixture,
    tmp_path: Path,
    docx: bytes,
    limits: PdfLimits,
    expected: ConversionErrorCode,
) -> None:
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    converter = LibreOfficePdfConverter(_config(tmp_path), limits, {})
    with pytest.raises(ConversionError) as captured:
        converter.convert(docx, TRACE)
    assert captured.value.code is expected
    popen.assert_not_called()


@pytest.mark.parametrize("docx", (b"", cast(bytes, "not-bytes")))
def test_empty_and_non_byte_inputs_are_rejected(
    mocker: MockerFixture, tmp_path: Path, docx: bytes
) -> None:
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(docx, TRACE)
    assert captured.value.code is ConversionErrorCode.INVALID_DOCX
    popen.assert_not_called()


def test_oversized_input_is_rejected_before_zip_preflight(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    preflight = mocker.patch.object(libreoffice, "_safe_docx")
    converter = LibreOfficePdfConverter(
        _config(tmp_path), replace(LIMITS, max_docx_bytes=1), {}
    )
    with pytest.raises(ConversionError) as captured:
        converter.convert(_docx(), TRACE)
    assert captured.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED
    preflight.assert_not_called()


def test_docx_preflight_enforces_archive_structure_limits() -> None:
    assert not libreoffice._safe_docx(_docx(), replace(LIMITS, max_docx_entries=2))
    assert not libreoffice._safe_docx(
        _docx(), replace(LIMITS, max_docx_total_uncompressed_bytes=3)
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", b"x" * 10_000)
        archive.writestr("_rels/.rels", b"safe")
        archive.writestr("word/document.xml", b"safe")
    assert not libreoffice._safe_docx(
        output.getvalue(), replace(LIMITS, max_docx_compression_ratio=2.0)
    )


def test_cancellation_before_start_and_probe_failure_are_stable(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    popen = mocker.patch.object(libreoffice.subprocess, "Popen")
    converter = _converter(tmp_path)
    with pytest.raises(ConversionError) as cancelled:
        converter.convert(_docx(), TRACE, lambda: True)
    assert cancelled.value.code is ConversionErrorCode.PDF_CANCELLED

    def broken_probe() -> bool:
        raise RuntimeError("sensitive")

    with pytest.raises(ConversionError) as failed:
        converter.convert(_docx(), TRACE, broken_probe)
    assert failed.value.code is ConversionErrorCode.PDF_FAILURE
    assert "sensitive" not in str(failed.value)

    with pytest.raises(ConversionError) as non_boolean:
        converter.convert(_docx(), TRACE, cast(Callable[[], bool], lambda: 1))
    assert non_boolean.value.code is ConversionErrorCode.PDF_FAILURE
    popen.assert_not_called()


def test_cancellation_during_wait_terminates_the_group(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    process = mocker.Mock(pid=321)
    popen = mocker.patch.object(libreoffice.subprocess, "Popen", return_value=process)
    terminate = mocker.patch.object(libreoffice, "_terminate_group")
    probe = mocker.Mock(side_effect=(False, True))
    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(_docx(), TRACE, probe)
    assert captured.value.code is ConversionErrorCode.PDF_CANCELLED
    popen.assert_called_once()
    terminate.assert_called_once_with(process, 0.2)


def test_cancellation_probe_failure_during_wait_terminates_the_group(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    process = mocker.Mock(pid=321)
    mocker.patch.object(libreoffice.subprocess, "Popen", return_value=process)
    terminate = mocker.patch.object(libreoffice, "_terminate_group")

    probe_calls = 0

    def broken_probe() -> bool:
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls > 1:
            raise RuntimeError("sensitive")
        return False

    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(_docx(), TRACE, broken_probe)
    assert captured.value.code is ConversionErrorCode.PDF_FAILURE
    assert "sensitive" not in str(captured.value)
    terminate.assert_called_once_with(process, 0.2)


def test_cancellation_after_success_prevents_output_publication(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    _successful_process(mocker)
    probe = mocker.Mock(side_effect=(False, False, True))
    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(_docx(), TRACE, probe)
    assert captured.value.code is ConversionErrorCode.PDF_CANCELLED


def test_timeout_and_nonzero_exit_are_distinct(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    converter = _converter(tmp_path)
    terminate = mocker.patch.object(libreoffice, "_terminate_group")
    process = mocker.Mock(pid=321)
    mocker.patch.object(libreoffice.subprocess, "Popen", return_value=process)
    mocker.patch.object(libreoffice.time, "monotonic", side_effect=(0.0, 3.0))
    with pytest.raises(ConversionError) as timed_out:
        converter.convert(_docx(), TRACE)
    assert timed_out.value.code is ConversionErrorCode.PDF_TIMEOUT
    terminate.assert_called_once_with(process, 0.2)

    process.wait.return_value = 7
    mocker.patch.object(libreoffice.time, "monotonic", side_effect=(0.0, 0.1))
    terminate.reset_mock()
    with pytest.raises(ConversionError) as failed:
        converter.convert(_docx(), TRACE)
    assert failed.value.code is ConversionErrorCode.PDF_FAILURE
    terminate.assert_called_once_with(process, 0.2)


def test_worker_deadline_caps_libreoffice_poll_timeout(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    process, _popen = _successful_process(mocker)
    mocker.patch.object(libreoffice.time, "monotonic", side_effect=(10.0, 10.0))

    _converter(tmp_path).convert(
        _docx(),
        TRACE,
        deadline_monotonic=10.01,
    )

    process.wait.assert_called_once_with(timeout=pytest.approx(0.01))


def test_unavailable_engine_is_content_free(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    mocker.patch.object(libreoffice.subprocess, "Popen", side_effect=OSError("path"))
    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(_docx(), TRACE)
    assert captured.value.code is ConversionErrorCode.LIBREOFFICE_UNAVAILABLE
    assert "path" not in str(captured.value)


def test_launcher_missing_libreoffice_exit_is_unavailable_and_content_free(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    process = mocker.Mock(pid=321)
    process.wait.return_value = ENGINE_UNAVAILABLE_EXIT_STATUS
    mocker.patch.object(libreoffice.subprocess, "Popen", return_value=process)
    terminate = mocker.patch.object(libreoffice, "_terminate_group")

    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(_docx(), TRACE)

    assert captured.value.code is ConversionErrorCode.LIBREOFFICE_UNAVAILABLE
    assert str(captured.value) == "LibreOffice is unavailable."
    assert "must-not-pass" not in str(captured.value)
    process.wait.assert_called_once()
    terminate.assert_called_once_with(process, 0.2)


@pytest.mark.parametrize("mode", ("absent", "empty", "directory", "symlink"))
def test_invalid_output_files_fail_closed(
    mocker: MockerFixture, tmp_path: Path, mode: str
) -> None:
    process = mocker.Mock(pid=321)
    process.wait.return_value = 0

    def start(*_: object, **kwargs: object) -> Any:
        output = Path(str(kwargs["cwd"])) / "output" / "source.pdf"
        if mode == "empty":
            output.touch()
        elif mode == "directory":
            output.mkdir()
        elif mode == "symlink":
            output.symlink_to("/etc/passwd")
        return process

    mocker.patch.object(libreoffice.subprocess, "Popen", side_effect=start)
    mocker.patch.object(libreoffice, "_terminate_group")
    with pytest.raises(ConversionError) as captured:
        _converter(tmp_path).convert(_docx(), TRACE)
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


def test_oversized_and_malformed_pdf_outputs_are_rejected(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    oversized = _pdf()
    _successful_process(mocker, oversized)
    converter = LibreOfficePdfConverter(
        _config(tmp_path), replace(LIMITS, max_pdf_bytes=len(oversized) - 1), {}
    )
    with pytest.raises(ConversionError) as too_large:
        converter.convert(_docx(), TRACE)
    assert too_large.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED

    _successful_process(mocker, b"%PDF-1.7\ntruncated")
    with pytest.raises(ConversionError) as invalid:
        _converter(tmp_path).convert(_docx(), TRACE)
    assert invalid.value.code is ConversionErrorCode.INVALID_PDF


def test_pdf_structure_rejects_encryption_active_features_and_limits() -> None:
    for data in (_pdf(encrypted=True), _pdf(active=True)):
        with pytest.raises(ConversionError) as captured:
            libreoffice._validate_pdf(data, LIMITS)
        assert captured.value.code is ConversionErrorCode.INVALID_PDF
    with pytest.raises(ConversionError) as pages:
        libreoffice._validate_pdf(_pdf(pages=2), replace(LIMITS, max_pages=1))
    assert pages.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED
    with pytest.raises(ConversionError) as objects:
        libreoffice._validate_pdf(_pdf(), replace(LIMITS, max_pdf_objects=1))
    assert objects.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED


@pytest.mark.parametrize(
    "action_name", ("/Launch", "/SubmitForm", "/ImportData", "/Sound")
)
def test_pdf_structure_rejects_indirect_active_action_name(
    action_name: str,
) -> None:
    writer = PdfWriter()
    action = writer._add_object(NameObject(action_name))
    dictionary = DictionaryObject({NameObject("/S"): action})
    with pytest.raises(ConversionError) as captured:
        libreoffice._walk_pdf_dictionary(
            dictionary, libreoffice._PdfWalkState(LIMITS), 0
        )
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


def test_pdf_structure_allows_only_navigation_and_uri_actions() -> None:
    for action_name, extra in (
        ("/GoTo", {}),
        ("/URI", {NameObject("/URI"): TextStringObject("https://example.com/path")}),
    ):
        dictionary = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Action"),
                NameObject("/S"): NameObject(action_name),
                **extra,
            }
        )
        libreoffice._walk_pdf_dictionary(
            dictionary,
            libreoffice._PdfWalkState(LIMITS),
            0,
        )
    unknown = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Action"),
            NameObject("/S"): NameObject("/UnknownAction"),
        }
    )
    with pytest.raises(ConversionError) as captured:
        libreoffice._walk_pdf_dictionary(
            unknown,
            libreoffice._PdfWalkState(LIMITS),
            0,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


@pytest.mark.parametrize(
    "target",
    (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https:///missing-host",
        r"\\files.example.test\docs",
        "file://files.example.test/docs",
        "//files.example.test/docs",
        r"/\files.example.test/docs",
        "%2f%5cfiles.example.test/docs",
        "https://example.test/%250dmalformed",
        "https://example.test/%GG",
        "mailto:docs@example.test?subject=Header",
        "mailto:a@example.test,b@example.test",
        "tel:+1%0a555",
        "tel:+15550101010;ext=42",
    ),
)
def test_pdf_structure_rejects_unsafe_uri_actions(target: str) -> None:
    dictionary = DictionaryObject(
        {
            NameObject("/S"): NameObject("/URI"),
            NameObject("/URI"): TextStringObject(target),
        }
    )
    parent = DictionaryObject({NameObject("/A"): dictionary})
    with pytest.raises(ConversionError) as captured:
        libreoffice._walk_pdf_dictionary(
            parent,
            libreoffice._PdfWalkState(LIMITS),
            0,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


def test_pdf_structure_rejects_unknown_action_without_optional_type() -> None:
    action = DictionaryObject({NameObject("/S"): NameObject("/UnknownAction")})
    annotation = DictionaryObject({NameObject("/A"): action})
    with pytest.raises(ConversionError) as captured:
        libreoffice._walk_pdf_dictionary(
            annotation,
            libreoffice._PdfWalkState(LIMITS),
            0,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


@pytest.mark.parametrize(
    "action",
    (
        DictionaryObject({NameObject("/S"): NameObject("/UnknownAction")}),
        DictionaryObject(
            {
                NameObject("/S"): NameObject("/URI"),
                NameObject("/URI"): TextStringObject("file:///etc/passwd"),
            }
        ),
    ),
)
def test_pdf_structure_revalidates_shared_indirect_objects_as_actions(
    action: DictionaryObject,
) -> None:
    writer = PdfWriter()
    shared = writer._add_object(action)
    annotation = DictionaryObject(
        {
            NameObject("/X"): shared,
            NameObject("/A"): shared,
        }
    )
    with pytest.raises(ConversionError) as captured:
        libreoffice._walk_pdf_dictionary(
            annotation,
            libreoffice._PdfWalkState(LIMITS),
            0,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


@pytest.mark.parametrize(
    ("registered", "attribute_action", "indirect_type"),
    [
        (True, False, False),
        (True, False, True),
        (False, False, False),
        (True, True, False),
    ],
)
def test_pdf_structure_distinguishes_style_roles_from_actions(
    registered: bool, attribute_action: bool, indirect_type: bool
) -> None:
    attributes = DictionaryObject(
        {
            NameObject("/O"): NameObject("/Layout"),
            NameObject("/Placement"): NameObject("/Inline"),
        }
    )
    if attribute_action:
        attributes[NameObject("/S")] = NameObject("/UnknownAction")
    writer = PdfWriter()
    kind = NameObject("/StructElem")
    structure_element = DictionaryObject(
        {
            NameObject("/Type"): writer._add_object(kind) if indirect_type else kind,
            NameObject("/S"): NameObject("/Sound"),
            NameObject("/A"): attributes,
        }
    )
    if registered:
        writer.root_object[NameObject("/StructTreeRoot")] = DictionaryObject(
            {NameObject("/K"): writer._add_object(structure_element)}
        )
    state = libreoffice._PdfWalkState(
        LIMITS,
        structure_elements=libreoffice._pdf_structure_elements(
            writer.root_object, LIMITS
        ),
    )
    if not registered or attribute_action:
        with pytest.raises(ConversionError) as captured:
            libreoffice._walk_pdf_dictionary(structure_element, state, 0)
        assert captured.value.code is ConversionErrorCode.INVALID_PDF
        return
    libreoffice._walk_pdf_dictionary(structure_element, state, 0)
    with pytest.raises(ConversionError) as captured:
        libreoffice._walk_pdf_dictionary(
            DictionaryObject({NameObject("/A"): structure_element}),
            state,
            0,
        )
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


@pytest.mark.parametrize(
    ("limits", "resolutions"),
    [
        (replace(LIMITS, max_pdf_objects=3), 1),
        (replace(LIMITS, max_pdf_object_depth=1), 0),
    ],
)
def test_pdf_structure_tree_limits_indirect_scalars_before_resolution(
    mocker: MockerFixture, limits: PdfLimits, resolutions: int
) -> None:
    writer = PdfWriter()
    children = ArrayObject(
        [writer._add_object(NumberObject(index)) for index in range(3)]
    )
    writer.root_object[NameObject("/StructTreeRoot")] = DictionaryObject(
        {NameObject("/K"): children}
    )
    resolve = mocker.spy(IndirectObject, "get_object")
    with pytest.raises(ConversionError) as captured:
        libreoffice._pdf_structure_elements(writer.root_object, limits)
    assert captured.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED
    assert resolve.call_count == resolutions


def test_malformed_page_tree_is_normalized_to_invalid_pdf() -> None:
    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    del writer.root_object[NameObject("/Pages")]
    writer.write(output)
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_pdf(output.getvalue(), LIMITS)
    assert captured.value.code is ConversionErrorCode.INVALID_PDF


def test_pdf_parser_enforces_the_declared_stream_length() -> None:
    output = io.BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = ContentStream(None, None)
    stream.set_data(b"q Q\n" * 25)
    page.replace_contents(stream)
    writer.write(output)

    assert libreoffice._validate_pdf(output.getvalue(), LIMITS)[0]
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_pdf(
            output.getvalue(), replace(LIMITS, max_pdf_decoded_stream_bytes=99)
        )
    assert captured.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED


def test_pdf_stream_limit_ignores_legacy_pypdf_constants(
    mocker: MockerFixture,
) -> None:
    output = io.BytesIO()
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = ContentStream(None, None)
    stream.set_data(b"q Q\n" * 25)
    page.replace_contents(stream)
    writer.write(output)
    mocker.patch.object(pypdf_filters, "ZLIB_MAX_OUTPUT_LENGTH", 10**12)

    assert libreoffice._validate_pdf(output.getvalue(), LIMITS)[0]
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_pdf(
            output.getvalue(), replace(LIMITS, max_pdf_decoded_stream_bytes=99)
        )
    assert captured.value.code is ConversionErrorCode.PDF_LIMIT_EXCEEDED


@pytest.mark.parametrize(
    ("parser_error", "expected"),
    (
        (LimitReachedError("limit"), ConversionErrorCode.PDF_LIMIT_EXCEEDED),
        (PyPdfError("invalid"), ConversionErrorCode.INVALID_PDF),
    ),
)
def test_pdf_parser_errors_are_stable_and_filter_limits_are_restored(
    mocker: MockerFixture,
    parser_error: PyPdfError,
    expected: ConversionErrorCode,
) -> None:
    original = get_configuration()

    def failing_reader(*args: object, **kwargs: object) -> None:
        configuration = get_configuration()
        assert (
            configuration.zlib_maximum_output_length
            == LIMITS.max_pdf_decoded_stream_bytes
        )
        raise parser_error

    mocker.patch.object(libreoffice, "PdfReader", side_effect=failing_reader)
    with pytest.raises(ConversionError) as captured:
        libreoffice._validate_pdf(_pdf(), LIMITS)
    assert captured.value.code is expected
    assert get_configuration() is original


def test_process_group_termination_checks_descendants(
    mocker: MockerFixture,
) -> None:
    process = mocker.Mock(pid=321)
    process.poll.return_value = 0
    exists = mocker.patch.object(
        libreoffice, "_process_group_exists", side_effect=(True, True)
    )
    mocker.patch.object(libreoffice.time, "monotonic", side_effect=(0.0, 0.2))
    killpg = mocker.patch.object(libreoffice.os, "killpg")
    libreoffice._terminate_group(process, 0.2)
    assert killpg.call_args_list == [
        mocker.call(321, signal.SIGTERM),
        mocker.call(321, signal.SIGKILL),
    ]
    assert exists.call_count == 2


def test_process_group_lifecycle_handles_absent_and_graceful_exit(
    mocker: MockerFixture,
) -> None:
    killpg = mocker.patch.object(
        libreoffice.os, "killpg", side_effect=ProcessLookupError
    )
    assert not libreoffice._process_group_exists(321)
    process = mocker.Mock(pid=321)
    libreoffice._terminate_group(process, 0.2)
    assert killpg.call_count == 2

    killpg.side_effect = None
    exists = mocker.patch.object(
        libreoffice, "_process_group_exists", side_effect=(True, False, False)
    )
    process.poll.return_value = None
    process.wait.return_value = 0
    mocker.patch.object(libreoffice.time, "monotonic", return_value=0.0)
    libreoffice._terminate_group(process, 0.2)
    assert exists.call_count == 3
    process.wait.assert_called_once_with(timeout=0.2)


def test_workspace_and_cleanup_failures_are_stable(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    mocker.patch.object(libreoffice.tempfile, "TemporaryDirectory", side_effect=OSError)
    with pytest.raises(ConversionError) as creation:
        _converter(tmp_path).convert(_docx(), TRACE)
    assert creation.value.code is ConversionErrorCode.WORKSPACE_FAILURE

    temporary = mocker.Mock()
    temporary.name = str(tmp_path / "workspace")
    Path(temporary.name).mkdir()
    temporary.cleanup.side_effect = OSError
    mocker.patch.object(
        libreoffice.tempfile, "TemporaryDirectory", return_value=temporary
    )
    _successful_process(mocker)
    with pytest.raises(ConversionError) as cleanup:
        _converter(tmp_path).convert(_docx(), TRACE)
    assert cleanup.value.code is ConversionErrorCode.WORKSPACE_FAILURE


@pytest.mark.parametrize(
    "target", ("mailto:build+docs@example.test", "tel:+15550101010")
)
def test_pdf_audit_allows_valid_contact_uris(target: str) -> None:
    action = DictionaryObject(
        {
            NameObject("/S"): NameObject("/URI"),
            NameObject("/URI"): TextStringObject(target),
        }
    )
    libreoffice._walk_pdf_dictionary(
        DictionaryObject({NameObject("/A"): action}),
        libreoffice._PdfWalkState(LIMITS),
        0,
    )


def test_confirmed_archive_scales_only_docx_byte_limits() -> None:
    limits = replace(LIMITS, hard_docx_bytes=8_000_000)
    assert limits.for_confirmed_archive(False) == limits
    assert limits.for_confirmed_archive(True) == replace(
        limits,
        max_docx_bytes=8_000_000,
        max_docx_member_uncompressed_bytes=4_000_000,
        max_docx_total_uncompressed_bytes=8_000_000,
    )


def test_pdf_export_respects_confirmed_docx_ceiling(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    docx = _docx()
    maximum = len(docx) - 1
    converter = LibreOfficePdfConverter(
        _config(tmp_path),
        replace(LIMITS, max_docx_bytes=maximum, hard_docx_bytes=2 * len(docx)),
        {},
    )
    _process, popen = _successful_process(mocker)
    with pytest.raises(ConversionError, match="DOCX input exceeds configured limits"):
        converter.convert(docx, TRACE)
    popen.assert_not_called()
    assert converter.convert(docx, TRACE, large_archive_confirmed=True).pdf
    popen.assert_called_once()
