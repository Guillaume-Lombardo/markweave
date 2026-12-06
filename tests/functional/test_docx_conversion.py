"""Functional contract tests for assembled DOCX conversion behavior."""

from collections.abc import Callable

import pytest

from markweave.conversion.service import DocxConversionService
from markweave.conversion.validation import ApprovedMarkdown

pytestmark = pytest.mark.light_coverage


class RecordingConverter:
    def __init__(self) -> None:
        self.received: tuple[ApprovedMarkdown, bytes | None] | None = None
        self.deadline_monotonic: float | None = None

    def convert(
        self,
        markdown: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        warnings: list[str] | None = None,
    ) -> bytes:
        assert cancellation_requested is None
        if warnings is not None:
            warnings.append("Some cross-references could not be resolved.")
        self.deadline_monotonic = deadline_monotonic
        self.received = (markdown, reference_docx)
        return b"converted-docx"


@pytest.mark.functional
def test_service_passes_only_approved_markdown_to_engine() -> None:
    converter = RecordingConverter()
    service = DocxConversionService(converter)
    result = service.convert("# Approved\n\nFootnote.[^1]\n\n[^1]: Note.", b"reference")
    assert result == b"converted-docx"
    assert converter.received == (
        ApprovedMarkdown("# Approved\n\nFootnote.[^1]\n\n[^1]: Note."),
        b"reference",
    )


@pytest.mark.functional
def test_service_propagates_worker_deadline_to_docx_engine() -> None:
    converter = RecordingConverter()
    warnings: list[str] = []

    assert (
        DocxConversionService(converter).convert(
            "# Approved",
            b"reference",
            deadline_monotonic=123.5,
            warnings=warnings,
        )
        == b"converted-docx"
    )
    assert converter.deadline_monotonic == 123.5
    assert warnings == ["Some cross-references could not be resolved."]


@pytest.mark.functional
def test_service_converts_with_pandoc_default_when_reference_is_absent() -> None:
    converter = RecordingConverter()

    result = DocxConversionService(converter).convert("# Pandoc default", None)

    assert result == b"converted-docx"
    assert converter.received == (ApprovedMarkdown("# Pandoc default"), None)
