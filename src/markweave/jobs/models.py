"""Storage-neutral conversion job models and invariants."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid5

from markweave.conversion.document_options import DocumentOptions
from markweave.conversion.errors import ConversionErrorDetail
from markweave.conversion.size_policy import SizeLimit
from markweave.conversion.source_format import MARKDOWN_SUFFIXES
from markweave.observability import require_correlation_id
from markweave.presentations.models import PresentationOptions

SHA256_CHARACTERS = 64
COMPLETE_PROGRESS = 100
RESULT_OBJECT_NAME_PREFIX = "result-attempt:"
RESULT_MANIFEST_OBJECT_NAME_PREFIX = "result-manifest-attempt:"
MAX_SOURCE_FILENAME_CHARACTERS = 255
MAX_JOB_ERROR_MESSAGE_CHARACTERS = 1024
DEFAULT_MAX_LEASE_RECOVERIES = 3
# Cleanup enumerates each attempt's result and manifest keys.
MAX_LEASE_RECOVERIES = 1000
MAX_TEMPLATE_VERSION_CHARACTERS = 255
FIRST_CONTROL_CODEPOINT = 32
DELETE_CODEPOINT = 127
COMPOSER_GENERATION_JOB_KEY_PREFIX = "composer-generation:"


def result_object_id(job_id: UUID, attempt: int) -> UUID:
    """Derive a fenced, retry-cleanable object identifier for one attempt."""

    if attempt <= 0:
        raise ValueError("Result attempts must be positive")
    return uuid5(job_id, f"{RESULT_OBJECT_NAME_PREFIX}{attempt}")


def result_manifest_object_id(job_id: UUID, attempt: int) -> UUID:
    """Derive the fenced traceability sidecar identifier for one attempt."""

    if attempt <= 0:
        raise ValueError("Result attempts must be positive")
    return uuid5(job_id, f"{RESULT_MANIFEST_OBJECT_NAME_PREFIX}{attempt}")


class JobState(StrEnum):
    """Persisted conversion lifecycle."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class JobStep(StrEnum):
    """Safe current-step vocabulary exposed to clients."""

    QUEUED = "queued"
    VALIDATING = "validating"
    RENDERING = "rendering"
    DOCX = "docx"
    PPTX = "pptx"
    PDF = "pdf"
    PUBLISHING = "publishing"
    COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class LeaseRecoveryResult:
    """Committed queue transitions, requeues, and jobs that exhausted recovery."""

    progressed: int
    requeued: int
    exhausted_job_ids: tuple[UUID, ...] = ()


class JobOutputFamily(StrEnum):
    """Stable conversion-list grouping shared by document and presentation UIs."""

    DOCUMENT = "document"
    PRESENTATION = "presentation"


class JobOutput(StrEnum):
    """Requested immutable result format."""

    DOCX = "docx"
    PPTX = "pptx"
    PDF = "pdf"
    BOTH = "both"
    PPTX_BUNDLE = "pptx-bundle"
    HTML = "html"
    ODT = "odt"

    @property
    def is_presentation(self) -> bool:
        return self in {JobOutput.PPTX, JobOutput.PPTX_BUNDLE}


class TemplateMode(StrEnum):
    """Immutable document-style mode selected for one conversion."""

    PANDOC_DEFAULT = "pandoc-default"
    VERSIONED = "versioned"


class SourceKind(StrEnum):
    """Persisted source interpretation selected from the admitted filename."""

    MARKDOWN = "markdown"
    ARCHIVE = "archive"


def source_kind_for_filename(filename: str) -> SourceKind:
    """Validate one private leaf filename and return its immutable source kind."""

    if (
        not filename
        or len(filename) > MAX_SOURCE_FILENAME_CHARACTERS
        or filename in {".", ".."}
        or any(character in filename for character in ("/", "\\", "\0"))
        or any(
            ord(character) < FIRST_CONTROL_CODEPOINT
            or ord(character) == DELETE_CODEPOINT
            for character in filename
        )
    ):
        raise ValueError("Source filename is invalid")
    _, dot, extension = filename.rpartition(".")
    suffix = dot + extension.casefold() if dot else ""
    if suffix in MARKDOWN_SUFFIXES:
        return SourceKind.MARKDOWN
    if suffix == ".zip":
        return SourceKind.ARCHIVE
    raise ValueError("Source filename must end in .md, .markdown, .mkd, or .zip")


def _validate_sha256(value: str) -> None:
    if len(value) != SHA256_CHARACTERS or any(
        character not in "0123456789abcdef" for character in value
    ):
        raise ValueError("Job digests must be lowercase SHA-256")


def _validate_template_pair(
    template_id: UUID | None, template_version_id: UUID | None
) -> None:
    if (template_id is None) is not (template_version_id is None):
        raise ValueError("Template identifiers must both be present or both be absent")


def _template_mode(
    template_id: UUID | None, template_version_id: UUID | None
) -> TemplateMode:
    _validate_template_pair(template_id, template_version_id)
    return (
        TemplateMode.PANDOC_DEFAULT if template_id is None else TemplateMode.VERSIONED
    )


TERMINAL_JOB_STATES = frozenset(
    {JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED, JobState.EXPIRED}
)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Job timestamps must include a timezone")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class JobSubmission:
    """Validated owner-bound input used to create one durable job."""

    id: UUID
    owner_id: UUID
    source_object_id: UUID
    template_id: UUID | None
    template_version_id: UUID | None
    output: JobOutput
    component_versions: tuple[tuple[str, str], ...]
    request_digest: str
    idempotency_digest: str | None
    created_at: datetime
    correlation_id: str = ""
    source_filename: str = "source.md"
    source_kind: SourceKind = SourceKind.MARKDOWN
    source_sha256: str = "0" * SHA256_CHARACTERS
    source_size: int = 1
    presentation_options: PresentationOptions | None = None
    document_options: DocumentOptions | None = None
    size_override: tuple[SizeLimit, ...] = ()
    strict: bool = False
    citation_style: tuple[UUID, UUID] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "created_at", _utc(self.created_at))
        correlation_id = self.correlation_id or str(self.id)
        object.__setattr__(
            self, "correlation_id", require_correlation_id(correlation_id)
        )
        _validate_component_versions(self.component_versions)
        _validate_template_pair(self.template_id, self.template_version_id)
        if self.presentation_options is not None and not self.output.is_presentation:
            raise ValueError("Presentation options require a PowerPoint output")
        if self.document_options is not None and self.output.is_presentation:
            raise ValueError("Document options require a document output")
        if source_kind_for_filename(self.source_filename) is not self.source_kind:
            raise ValueError("Source filename and kind do not match")
        _validate_sha256(self.source_sha256)
        if self.source_size <= 0:
            raise ValueError("Source size must be positive")
        for digest in (self.request_digest, self.idempotency_digest):
            if digest is not None:
                _validate_sha256(digest)


@dataclass(frozen=True, slots=True)
class ConversionJob:
    """Complete persistent job snapshot."""

    id: UUID
    owner_id: UUID
    source_object_id: UUID
    template_id: UUID | None
    template_version_id: UUID | None
    output: JobOutput
    component_versions: tuple[tuple[str, str], ...]
    state: JobState
    step: JobStep
    progress: int
    request_digest: str
    idempotency_digest: str | None
    created_at: datetime
    updated_at: datetime
    correlation_id: str = ""
    attempt: int = 0
    source_ready: bool = True
    lease_owner: str | None = None
    lease_token: UUID | None = None
    lease_expires_at: datetime | None = None
    heartbeat_at: datetime | None = None
    cancel_requested: bool = False
    result_object_id: UUID | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_detail: str | None = None
    expires_at: datetime | None = None
    source_filename: str | None = None
    source_kind: SourceKind | None = None
    source_sha256: str | None = None
    source_size: int | None = None
    result_manifest_object_id: UUID | None = None
    presentation_options: PresentationOptions | None = None
    document_options: DocumentOptions | None = None
    large_archive_confirmed: bool = False
    composer_archive: bool = False
    warnings: tuple[str, ...] = ()
    strict: bool = False
    citation_style_version_id: UUID | None = None

    def __post_init__(self) -> None:
        correlation_id = self.correlation_id or str(self.id)
        object.__setattr__(
            self, "correlation_id", require_correlation_id(correlation_id)
        )
        self._normalize_timestamps()
        self._validate_progress()
        _validate_component_versions(self.component_versions)
        _validate_template_pair(self.template_id, self.template_version_id)
        if self.presentation_options is not None and not self.output.is_presentation:
            raise ValueError("Presentation options require a PowerPoint output")
        if self.document_options is not None and self.output.is_presentation:
            raise ValueError("Document options require a document output")
        self._validate_source()
        self._validate_lease()
        self._validate_result()
        self._validate_error()

    def _validate_source(self) -> None:
        filename = self.source_filename
        kind = self.source_kind
        sha256 = self.source_sha256
        size = self.source_size
        metadata = (filename, kind, sha256, size)
        if all(value is None for value in metadata):
            return
        if filename is None or kind is None or sha256 is None or size is None:
            raise ValueError("Source integrity metadata must be complete")
        if source_kind_for_filename(filename) is not kind:
            raise ValueError("Source filename and kind do not match")
        _validate_sha256(sha256)
        if size <= 0:
            raise ValueError("Source size must be positive")

    def _normalize_timestamps(self) -> None:
        object.__setattr__(self, "created_at", _utc(self.created_at))
        object.__setattr__(self, "updated_at", _utc(self.updated_at))
        for field_name in ("lease_expires_at", "heartbeat_at", "expires_at"):
            value = getattr(self, field_name)
            if value is not None:
                object.__setattr__(self, field_name, _utc(value))

    def _validate_progress(self) -> None:
        if not 0 <= self.progress <= COMPLETE_PROGRESS:
            raise ValueError("Job progress must be between zero and one hundred")
        if self.attempt < 0:
            raise ValueError("Job attempt must not be negative")

    def _validate_lease(self) -> None:
        if self.state is JobState.RUNNING:
            if (
                self.lease_owner is None
                or self.lease_token is None
                or self.lease_expires_at is None
            ):
                raise ValueError("Running jobs require an active lease")
        elif any(
            value is not None
            for value in (
                self.lease_owner,
                self.lease_token,
                self.lease_expires_at,
                self.heartbeat_at,
            )
        ):
            raise ValueError("Only running jobs may carry lease state")

    def _validate_result(self) -> None:
        if self.state is JobState.SUCCEEDED:
            if self.result_object_id is None or self.progress != COMPLETE_PROGRESS:
                raise ValueError("Succeeded jobs require a complete result")
        elif (
            self.result_object_id is not None
            or self.result_manifest_object_id is not None
        ):
            raise ValueError("Only succeeded jobs may expose a result")

    def _validate_error(self) -> None:
        if self.state is JobState.FAILED:
            if self.error_code is None or self.error_message is None:
                raise ValueError("Failed jobs require a safe error")
            if (
                self.error_detail is not None
                and self.error_detail not in ConversionErrorDetail
            ):
                raise ValueError("Job error detail is invalid")
        elif (
            self.error_code is not None
            or self.error_message is not None
            or self.error_detail is not None
        ):
            raise ValueError("Only failed jobs may expose an error")

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_JOB_STATES

    @property
    def template_mode(self) -> TemplateMode:
        """Return the persisted style mode without inventing template identifiers."""

        return _template_mode(self.template_id, self.template_version_id)


@dataclass(frozen=True, slots=True)
class JobPage:
    """Deterministic owner-visible page."""

    items: tuple[ConversionJob, ...]
    total: int
    offset: int
    limit: int


@dataclass(frozen=True, slots=True)
class JobProcessResult:
    """Immutable worker output awaiting atomic publication."""

    content: bytes
    progress_manifest: bytes | None = None
    template_version: str | None = None
    template_sha256: str | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (self.template_version is None) is not (self.template_sha256 is None):
            raise ValueError("Result template traceability metadata must be complete")
        if self.template_version is not None:
            if (
                not self.template_version
                or len(self.template_version) > MAX_TEMPLATE_VERSION_CHARACTERS
            ):
                raise ValueError("Result template version is invalid")
            template_sha256 = self.template_sha256
            if template_sha256 is None:
                raise ValueError(
                    "Result template traceability metadata must be complete"
                )
            _validate_sha256(template_sha256)


@dataclass(frozen=True, slots=True)
class JobRequest:
    """Application input before stable job and source object identifiers exist."""

    owner_id: UUID
    source: bytes
    template_id: UUID | None
    template_version_id: UUID | None
    output: JobOutput
    component_versions: tuple[tuple[str, str], ...]
    now: datetime
    correlation_id: str = ""
    source_filename: str = "source.md"
    source_kind: SourceKind = SourceKind.MARKDOWN
    presentation_options: PresentationOptions | None = None
    document_options: DocumentOptions | None = None
    size_override: tuple[SizeLimit, ...] = ()
    strict: bool = False
    citation_style: tuple[UUID, UUID] | None = None

    def __post_init__(self) -> None:
        if self.correlation_id:
            require_correlation_id(self.correlation_id)
        _validate_template_pair(self.template_id, self.template_version_id)
        if self.presentation_options is not None and not self.output.is_presentation:
            raise ValueError("Presentation options require a PowerPoint output")
        if self.document_options is not None and self.output.is_presentation:
            raise ValueError("Document options require a document output")
        if not self.source:
            raise ValueError("Conversion source must not be empty")
        if source_kind_for_filename(self.source_filename) is not self.source_kind:
            raise ValueError("Source filename and kind do not match")

    @property
    def template_mode(self) -> TemplateMode:
        return _template_mode(self.template_id, self.template_version_id)


@dataclass(frozen=True, slots=True)
class LeaseHeartbeat:
    """Atomic lease extension and safe progress update."""

    job_id: UUID
    worker_id: str
    lease_token: UUID
    now: datetime
    lease_expires_at: datetime
    step: JobStep
    progress: int


@dataclass(frozen=True, slots=True)
class JobFailure:
    """Safe terminal failure transition owned by one worker."""

    job_id: UUID
    worker_id: str
    lease_token: UUID
    code: str
    message: str
    now: datetime
    expires_at: datetime
    detail: str | None = None

    def __post_init__(self) -> None:
        if self.detail is not None and self.detail not in ConversionErrorDetail:
            raise ValueError("Job error detail is invalid")


@dataclass(frozen=True, slots=True)
class ExpiredJobObjects:
    """Stable object identifiers returned by an atomic expiration transition."""

    job_id: UUID
    cleanup_token: UUID
    owner_id: UUID
    source_object_id: UUID
    result_object_ids: tuple[UUID, ...]
    result_manifest_object_ids: tuple[UUID, ...] = ()


def _validate_component_versions(values: tuple[tuple[str, str], ...]) -> None:
    if not values or tuple(sorted(values)) != values:
        raise ValueError("Component versions must be non-empty and sorted")
    names = [name for name, _version in values]
    if len(set(names)) != len(names) or any(
        not name or not version for name, version in values
    ):
        raise ValueError("Component versions must be unique and non-empty")
