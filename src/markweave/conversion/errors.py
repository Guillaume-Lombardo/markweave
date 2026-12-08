"""Stable, content-free conversion errors."""

from enum import StrEnum

_REFERENCE_PREVIEW_CHARACTERS = 80


def reference_preview(value: str) -> str:
    """Bound a reference before escaping it for a user-facing diagnostic."""
    if len(value) <= _REFERENCE_PREVIEW_CHARACTERS:
        return value
    return value[:_REFERENCE_PREVIEW_CHARACTERS] + "…"


class ConversionErrorCode(StrEnum):
    """Stable machine-readable failure categories."""

    VALIDATION = "validation"
    WORKSPACE_FAILURE = "workspace_failure"
    PANDOC_UNAVAILABLE = "pandoc_unavailable"
    PANDOC_TIMEOUT = "pandoc_timeout"
    PANDOC_FAILURE = "pandoc_failure"
    INVALID_PPTX = "invalid_pptx"
    INVALID_DOCX = "invalid_docx"
    MERMAID_UNAVAILABLE = "mermaid_unavailable"
    MERMAID_TIMEOUT = "mermaid_timeout"
    MERMAID_FAILURE = "mermaid_failure"
    INVALID_MERMAID_OUTPUT = "invalid_mermaid_output"
    LIBREOFFICE_UNAVAILABLE = "libreoffice_unavailable"
    PDF_TIMEOUT = "pdf_timeout"
    PDF_CANCELLED = "pdf_cancelled"
    PDF_FAILURE = "pdf_failure"
    PDF_LIMIT_EXCEEDED = "pdf_limit_exceeded"
    INVALID_PDF = "invalid_pdf"
    INVALID_HTML = "invalid_html"
    HTML_LIMIT_EXCEEDED = "html_limit_exceeded"
    ODT_TIMEOUT = "odt_timeout"
    ODT_CANCELLED = "odt_cancelled"
    ODT_FAILURE = "odt_failure"
    ODT_LIMIT_EXCEEDED = "odt_limit_exceeded"
    INVALID_ODT = "invalid_odt"
    TEMPLATE_INTEGRITY = "template_integrity"
    SOURCE_INTEGRITY = "source_integrity"
    RUNTIME_VERSION_MISMATCH = "runtime_version_mismatch"


class ConversionErrorDetail(StrEnum):
    """Stable content-free sub-codes that refine one failure category."""

    RAW_HTML = "raw_html"
    BLOCKQUOTE_COMPLEXITY = "markdown_blockquote_complexity"
    INVALID_PANDOC_AST = "invalid_pandoc_ast"
    MEMORY_LIMIT = "memory_limit"
    TEMPLATE_INVALID_PACKAGE = "template_invalid_package"
    TEMPLATE_LIMIT_EXCEEDED = "template_limit_exceeded"
    TEMPLATE_ACTIVE_CONTENT = "template_active_content"
    TEMPLATE_EXTERNAL_RELATIONSHIP = "template_external_relationship"
    TEMPLATE_REQUIRED_STYLES = "template_required_styles"
    TEMPLATE_FONT_CONTRACT = "template_font_contract"
    TEMPLATE_ENGINE_UNAVAILABLE = "template_engine_unavailable"
    TEMPLATE_ENGINE_TIMEOUT = "template_engine_timeout"
    TEMPLATE_ENGINE_FAILURE = "template_engine_failure"


class ConversionError(RuntimeError):
    """A safe conversion failure suitable for later job/API translation."""

    def __init__(
        self,
        code: ConversionErrorCode,
        message: str,
        *,
        detail: ConversionErrorDetail | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail
        self.category = code.value
        self.reason = message
        self.location: tuple[int, int | None] | None = None


def diagnostic(
    category: str, message: str, location: tuple[int, int | None] | None = None
) -> str:
    marker = ""
    if location is not None:
        line, column = location
        marker = f" at {line}" if column is None else f" at {line}:{column}"
    return f"[{category}{marker}] {message}"


def validation_error(
    message: str,
    *,
    category: str = "validation",
    location: tuple[int, int | None] | None = None,
    detail: ConversionErrorDetail | None = None,
) -> ConversionError:
    summary = (
        diagnostic(category, message, location)
        if category != "validation" or location is not None
        else message
    )
    error = ConversionError(ConversionErrorCode.VALIDATION, summary, detail=detail)
    error.reason = message
    error.category = category
    error.location = location
    return error


def invalid_pandoc_ast() -> ConversionError:
    """Report Pandoc output that breaks the AST contract as an engine fault."""
    return ConversionError(
        ConversionErrorCode.PANDOC_FAILURE,
        "Pandoc produced an invalid document structure.",
        detail=ConversionErrorDetail.INVALID_PANDOC_AST,
    )
