"""Storage-neutral template identity and search models."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from markweave.conversion.document_options import DocumentOptions

SHA256_CHARACTERS = 64


class TemplateKind(StrEnum):
    """Immutable reference document family."""

    DOCX = "docx"
    PPTX = "pptx"


TemplateAssetKind = TemplateKind | Literal["csl"]


class TemplateStatus(StrEnum):
    """Visibility lifecycle available before T15 adds version mutations."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class TemplatePublicationState(StrEnum):
    """Internal crash-recovery state for template content."""

    PENDING = "pending"
    PUBLISHED = "published"
    DELETING = "deleting"


class TemplateSelectionSource(StrEnum):
    """Authoritative source of the template selected for a conversion."""

    PANDOC_DEFAULT = "pandoc_default"
    PREFERRED = "preferred"
    SYSTEM_FALLBACK = "system_fallback"


def normalize_template_text(value: str) -> str:
    """Normalize searchable text consistently across SQLite and PostgreSQL."""
    return unicodedata.normalize("NFKC", value).strip().casefold()


@dataclass(frozen=True, slots=True)
class TemplateIdentity:
    """A stable template identity whose owner cannot be reassigned."""

    id: UUID
    owner_id: UUID
    name: str
    description: str
    status: TemplateStatus
    revision: int = 1
    current_version_id: UUID | None = None
    kind: TemplateAssetKind = TemplateKind.DOCX
    document_options: DocumentOptions | None = None

    def __post_init__(self) -> None:
        if self.document_options is not None and self.kind is not TemplateKind.DOCX:
            raise ValueError("Document options require a Word template")
        if not self.normalized_name:
            raise ValueError("Template name must not be blank")
        if self.revision <= 0:
            raise ValueError("Template revision must be positive")

    @property
    def normalized_name(self) -> str:
        return normalize_template_text(self.name)

    @property
    def normalized_description(self) -> str:
        return normalize_template_text(self.description)


@dataclass(frozen=True, slots=True)
class TemplateCreate:
    """Actor-owned template input that deliberately carries no owner identifier."""

    id: UUID
    name: str
    description: str
    status: TemplateStatus = TemplateStatus.ACTIVE
    kind: TemplateAssetKind = TemplateKind.DOCX
    document_options: DocumentOptions | None = None


@dataclass(frozen=True, slots=True)
class TemplateSearch:
    """Deterministic paginated template filters."""

    name: str | None = None
    description: str | None = None
    owner_id: UUID | None = None
    status: TemplateStatus | None = None
    offset: int = 0
    limit: int = 20
    kind: TemplateAssetKind | None = None

    def __post_init__(self) -> None:
        if self.offset < 0:
            raise ValueError("Template search offset must not be negative")
        if self.limit <= 0:
            raise ValueError("Template search limit must be positive")


@dataclass(frozen=True, slots=True)
class TemplatePage:
    """One deterministic page plus the complete visible match count."""

    items: tuple[TemplateIdentity, ...]
    total: int
    offset: int
    limit: int


@dataclass(frozen=True, slots=True)
class TemplateVersion:
    """Immutable validated content snapshot."""

    id: UUID
    template_id: UUID
    number: int
    object_owner_id: UUID
    sha256: str
    size: int
    created_at: datetime
    created_by: UUID
    restored_from_version_id: UUID | None = None
    declared_fonts: tuple[str, ...] = ()
    resolved_fonts: tuple[tuple[str, str], ...] = ()
    validation_trace: tuple[str, ...] = ()
    publication_state: TemplatePublicationState = TemplatePublicationState.PUBLISHED
    publication_token: UUID | None = None
    publication_lease_expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.number <= 0 or self.size <= 0:
            raise ValueError("Template version number and size must be positive")
        if len(self.sha256) != SHA256_CHARACTERS or any(
            c not in "0123456789abcdef" for c in self.sha256
        ):
            raise ValueError("Template version digest must be lowercase SHA-256")
        if self.created_at.tzinfo is None:
            raise ValueError("Template version timestamp must include a timezone")
        object.__setattr__(self, "created_at", self.created_at.astimezone(UTC))
        if self.publication_lease_expires_at is not None:
            if self.publication_lease_expires_at.tzinfo is None:
                raise ValueError("Publication lease timestamp must include a timezone")
            object.__setattr__(
                self,
                "publication_lease_expires_at",
                self.publication_lease_expires_at.astimezone(UTC),
            )
        if self.publication_state is TemplatePublicationState.PENDING and (
            self.publication_token is None or self.publication_lease_expires_at is None
        ):
            raise ValueError("Pending template versions require a publication lease")


@dataclass(frozen=True, slots=True)
class TemplateAuditRecord:
    """Content-free record of a sensitive template mutation."""

    id: UUID
    actor_id: UUID
    owner_id: UUID
    template_id: UUID
    operation: str
    version_id: UUID | None
    administrator_intervention: bool
    created_at: datetime
