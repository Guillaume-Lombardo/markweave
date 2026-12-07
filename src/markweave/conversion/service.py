"""Application service for synchronous Markdown-to-DOCX component execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Protocol

from markweave.conversion.archive import (
    ApprovedDocument,
    ArchiveLimits,
    prepare_archive,
)
from markweave.conversion.citations import StyleResolver, select_citation_inputs
from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import validation_error
from markweave.conversion.html_output import HTML_ATTRIBUTES_WARNING
from markweave.conversion.html_policy import HtmlPolicy
from markweave.conversion.images import ImageLimits
from markweave.conversion.validation import (
    ApprovedMarkdown,
    validate_document,
    validate_markdown,
)
from markweave.jobs.policy import ArchiveResourceBudget


class DocxConverter(Protocol):
    """Document-engine port used by the future asynchronous worker."""

    def convert(
        self,
        markdown: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        warnings: list[str] | None = None,
    ) -> bytes: ...


class DocxConversionService:
    """Validate Markdown before delegating to the configured DOCX engine."""

    def __init__(
        self,
        converter: DocxConverter,
        archive_budget: ArchiveResourceBudget | None = None,
        *,
        html_policy: HtmlPolicy = "sanitize",
        resolve_csl_style: StyleResolver | None = None,
    ) -> None:
        self._converter = converter
        self._archive_budget = archive_budget
        self._html_policy = html_policy
        self._resolve_csl_style = resolve_csl_style

    def convert(  # noqa: PLR0913 - explicit conversion options
        self,
        markdown: str,
        reference_docx: bytes | None,
        *,
        document_options: DocumentOptions | None = None,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        strict: bool = False,
        warnings: list[str] | None = None,
    ) -> bytes:
        approved = replace(
            validate_markdown(markdown, html_policy=self._html_policy, strict=strict),
            document_options=document_options,
        )
        return self._delegate(
            approved,
            reference_docx,
            strict=strict,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=warnings,
        )

    def convert_document(  # noqa: PLR0913 - explicit conversion options
        self,
        document: ApprovedDocument,
        reference_docx: bytes | None,
        *,
        document_options: DocumentOptions | None = None,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        strict: bool = False,
        warnings: list[str] | None = None,
    ) -> bytes:
        """Convert an already bounded package after binding every local image."""

        approved = replace(
            validate_document(document, html_policy=self._html_policy, strict=strict),
            document_options=document_options,
            citations=select_citation_inputs(document, self._resolve_csl_style),
        )
        return self._delegate(
            approved,
            reference_docx,
            strict=strict,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=warnings,
        )

    def _delegate(  # noqa: PLR0913 - explicit conversion options
        self,
        approved: ApprovedMarkdown,
        reference_docx: bytes | None,
        *,
        strict: bool,
        deadline_monotonic: float | None,
        cancellation_requested: Callable[[], bool] | None,
        warnings: list[str] | None,
    ) -> bytes:
        if warnings is not None:
            warnings.extend(approved.warnings)
        # Strict jobs fail instead of publishing HTML with neutralized attributes.
        collected = [] if strict and warnings is None else warnings
        if (
            deadline_monotonic is None
            and cancellation_requested is None
            and collected is None
        ):
            return self._converter.convert(approved, reference_docx)
        content = self._converter.convert(
            approved,
            reference_docx,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=collected,
        )
        if strict and collected is not None and HTML_ATTRIBUTES_WARNING in collected:
            raise validation_error(
                "Markdown attributes are not supported in HTML output.",
                category="html_attributes_removed",
            )
        return content

    def convert_archive(  # noqa: PLR0913 - explicit archive and runtime policy
        self,
        archive: bytes,
        reference_docx: bytes | None,
        archive_limits: ArchiveLimits,
        image_limits: ImageLimits,
        *,
        deadline_monotonic: float | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        warnings: list[str] | None = None,
    ) -> bytes:
        """Prepare and convert one untrusted Markdown resource archive."""

        if self._archive_budget is not None:
            archive_limits = self._archive_budget.constrain(archive_limits)
        document = prepare_archive(archive, archive_limits, image_limits)
        return self.convert_document(
            document,
            reference_docx,
            deadline_monotonic=deadline_monotonic,
            cancellation_requested=cancellation_requested,
            warnings=warnings,
        )
