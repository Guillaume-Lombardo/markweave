"""PowerPoint output finalization shares the conversion cancellation signal."""

import io
import zipfile

import pytest

from markweave.conversion.errors import ConversionError, ConversionErrorCode
from markweave.conversion.pandoc import PandocConfig
from markweave.presentations.pandoc import PandocPptxConverter

pytestmark = pytest.mark.unit


def test_pptx_finalization_checks_cancellation_after_writing_the_last_member(
    mocker,
) -> None:
    slide = (
        '<a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:r><a:rPr lang="x-markweave-html-start"/><a:t/></a:r>'
        "<a:r><a:t>Marked text</a:t></a:r>"
        '<a:r><a:rPr lang="x-markweave-html-end"/><a:t/></a:r>'
        "</a:p>"
    )
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("ppt/slides/slide1.xml", slide)

    cancelled = False
    writestr = zipfile.ZipFile.writestr

    def write_last_member(archive, member, data):
        nonlocal cancelled
        writestr(archive, member, data)
        cancelled = True

    mocker.patch.object(zipfile.ZipFile, "writestr", write_last_member)
    converter = PandocPptxConverter(PandocConfig("pandoc", 5.0, 0.5), {})

    def check_progress() -> None:
        if cancelled:
            converter._check_engine_progress(float("inf"), lambda: True)

    with pytest.raises(ConversionError, match="was interrupted") as caught:
        converter._finalize_output(source.getvalue(), check_progress)
    assert caught.value.code is ConversionErrorCode.PANDOC_FAILURE
