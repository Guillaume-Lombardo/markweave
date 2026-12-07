"""Unit tests for HTML and ODT outputs of the serverless local pipeline."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any

import pytest

from markweave.conversion import local as local_module
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.html_output import HTML_TEMPLATE_WARNING
from markweave.conversion.libreoffice import ODT_SVG_FALLBACK_WARNING
from markweave.conversion.local import LocalConverter, LocalOutput
from markweave.conversion.processor import build_document_engines
from markweave.jobs.models import SourceKind
from tests.settings import local_conversion_settings
from tests.unit.conversion.test_local_conversion import (
    TEMPLATE,
    FakeDocx,
    FakePdf,
    FakeProbe,
    archive,
    request,
)

pytestmark = pytest.mark.unit
_SHARED_WARNING = "[image_resized] One image was resized."


class WarningDocx(FakeDocx):
    """Report one source warning, as both writers do for the same source."""

    def convert(self, markdown: str, reference: bytes | None, **options: Any) -> bytes:
        options["warnings"].append(_SHARED_WARNING)
        return super().convert(markdown, reference, **options)


class OdtPdf(FakePdf):
    def __init__(self) -> None:
        super().__init__()
        self.odt_calls: list[tuple[bytes, dict[str, Any]]] = []

    def convert_odt(self, docx: bytes, cancelled, **options: Any) -> bytes:
        assert callable(cancelled)
        self.odt_calls.append((docx, options))
        options["warnings"].append(ODT_SVG_FALLBACK_WARNING)
        return b"odt-bytes"


@pytest.fixture
def engines(mocker):
    docx, html, pdf = WarningDocx(), WarningDocx(b"<html>"), OdtPdf()
    built: list[dict[str, Any]] = []

    def build(settings, **options):
        built.append(options)
        return replace(
            build_document_engines(settings, **options), docx=docx, html=html, pdf=pdf
        )

    mocker.patch.object(local_module, "build_document_engines", side_effect=build)
    return docx, html, pdf, built


def test_html_only_skips_word_and_libreoffice(engines) -> None:
    docx, html, pdf, built = engines
    probe = FakeProbe()
    result = LocalConverter(local_conversion_settings(), {}, probe=probe).convert(
        request(outputs=(LocalOutput.HTML,), template=TEMPLATE)
    )

    assert probe.calls == [("pandoc", "pandoc")]
    assert built[0]["libreoffice_version"] == "not-used"
    assert docx.calls == []
    assert html.calls == [("markdown", "# Local\n", None)]
    assert pdf.odt_calls == []
    assert result.outputs == {LocalOutput.HTML: b"<html>"}
    assert result.warnings == (HTML_TEMPLATE_WARNING, _SHARED_WARNING)
    manifest = json.loads(result.manifest)
    assert manifest["outputs"] == [
        {
            "bytes": 6,
            "format": "html",
            "sha256": hashlib.sha256(b"<html>").hexdigest(),
        }
    ]
    assert manifest["template"]["mode"] == "local-file"
    assert manifest["pdf"] is None


def test_all_document_outputs_share_one_word_conversion(engines) -> None:
    docx, html, pdf, _ = engines
    probe = FakeProbe()
    options = DocumentOptions(True, 2, False)
    result = LocalConverter(local_conversion_settings(), {}, probe=probe).convert(
        request(
            outputs=(LocalOutput.ODT, LocalOutput.HTML, LocalOutput.DOCX),
            document_options=options,
        )
    )

    assert probe.calls == [("pandoc", "pandoc"), ("libreoffice", "soffice")]
    assert len(docx.calls) == 1
    assert len(html.calls) == 1
    assert pdf.contexts == []
    assert pdf.odt_calls == [
        (
            b"docx-bytes",
            {
                "deadline_monotonic": None,
                "large_archive_confirmed": False,
                "populate_indexes": True,
                "warnings": [_SHARED_WARNING, ODT_SVG_FALLBACK_WARNING],
            },
        )
    ]
    assert result.outputs == {
        LocalOutput.DOCX: b"docx-bytes",
        LocalOutput.HTML: b"<html>",
        LocalOutput.ODT: b"odt-bytes",
    }
    assert result.warnings == (_SHARED_WARNING, ODT_SVG_FALLBACK_WARNING)
    manifest = json.loads(result.manifest)
    assert [output["format"] for output in manifest["outputs"]] == [
        "docx",
        "html",
        "odt",
    ]


def test_odt_from_confirmed_archive_without_toc(engines) -> None:
    docx, html, pdf, _ = engines
    LocalConverter(local_conversion_settings(), {}, probe=FakeProbe()).convert(
        request(
            archive(b"# Packaged\n"),
            SourceKind.ARCHIVE,
            outputs=(LocalOutput.ODT,),
            allow_large_archive=True,
        )
    )
    assert docx.calls[0][0] == "document"
    assert html.calls == []
    assert pdf.odt_calls[0][1]["large_archive_confirmed"] is True
    assert pdf.odt_calls[0][1]["populate_indexes"] is False


def test_html_from_archive_uses_the_approved_document(engines) -> None:
    _docx, html, _pdf, _ = engines
    LocalConverter(local_conversion_settings(), {}, probe=FakeProbe()).convert(
        request(archive(b"# Packaged\n"), SourceKind.ARCHIVE, (LocalOutput.HTML,))
    )
    kind, document, reference = html.calls[0]
    assert (kind, document.markdown, reference) == ("document", "# Packaged\n", None)
