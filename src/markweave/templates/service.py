"""Template visibility, selection, and future-mutation authorization services."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from functools import partial
from uuid import UUID, uuid4

from markweave.auth.models import Role, User
from markweave.auth.service import AuthorizationService
from markweave.conversion.document_options import DocumentOptions
from markweave.storage import (
    ObjectKey,
    ObjectNotFoundError,
    ObjectScope,
    ObjectStore,
    ObjectStoreError,
)
from markweave.templates.errors import (
    TemplateConflictError,
    TemplateIntegrityError,
    TemplateRequestError,
    TemplateStorageError,
    TemplateUnavailableError,
)
from markweave.templates.models import (
    TemplateAssetKind,
    TemplateAuditRecord,
    TemplateCreate,
    TemplateIdentity,
    TemplateKind,
    TemplatePage,
    TemplatePublicationState,
    TemplateSearch,
    TemplateSelectionSource,
    TemplateStatus,
    TemplateVersion,
)
from markweave.templates.ports import (
    TemplateCatalogRepository,
    TemplateSelectionRepository,
)
from markweave.templates.validation import TemplateFontDeclaration, ValidatedTemplate


class TemplateOperation(StrEnum):
    """Template operations recorded by the audit adapter."""

    MUTATE = "mutate"
    SET_SYSTEM_FALLBACK = "set_system_fallback"
    CREATE = "create"
    UPDATE_METADATA = "update_metadata"
    REPLACE = "replace"
    RESTORE = "restore"
    ARCHIVE = "archive"
    DELETE = "delete"
    SET_PREFERRED = "set_preferred"
    CLEAR_PREFERRED = "clear_preferred"


@dataclass(frozen=True, slots=True)
class TemplateAuthorization:
    """Audit context that must accompany a later sensitive mutation."""

    actor_id: UUID
    owner_id: UUID
    template_id: UUID
    operation: TemplateOperation
    administrator_intervention: bool
    kind: TemplateAssetKind


@dataclass(frozen=True, slots=True)
class TemplateRecoveryPolicy:
    """Configured lease duration for template publication."""

    pending_publication_stale_seconds: float

    def __post_init__(self) -> None:
        if isinstance(self.pending_publication_stale_seconds, bool) or not (
            0 < self.pending_publication_stale_seconds < float("inf")
        ):
            raise ValueError(
                "Template publication lease duration must be finite and positive"
            )


class TemplateService:
    """Authorize template access and manage metadata, content versions, and preferences."""

    def __init__(  # noqa: PLR0913 - explicit application ports
        self,
        *,
        catalog: TemplateCatalogRepository,
        selections: TemplateSelectionRepository,
        objects: ObjectStore | None = None,
        validate_content: Callable[[bytes, TemplateFontDeclaration], ValidatedTemplate]
        | None = None,
        validate_csl: Callable[[bytes], ValidatedTemplate] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], UUID] = uuid4,
        new_token: Callable[[], UUID] = uuid4,
        recovery_policy: TemplateRecoveryPolicy | None = None,
    ) -> None:
        self._catalog = catalog
        self._citation_styles = False
        self._selections = selections
        self._objects = objects
        self._validate_content = validate_content
        self._validate_csl = validate_csl
        self._clock = clock
        self._new_id = new_id
        self._new_token = new_token
        self._recovery_policy = recovery_policy

    def for_citation_styles(self) -> TemplateService:
        """Share the publication runtime with the dedicated CSL catalogue."""
        service = copy(self)
        service._citation_styles = True
        return service

    def create(self, actor: User, request: TemplateCreate) -> TemplateIdentity:
        """Create an identity whose immutable owner is always the authenticated actor."""
        if self._citation_styles != (request.kind == "csl"):
            raise TemplateRequestError
        if self._citation_styles:
            AuthorizationService.require_admin(actor)
        template = TemplateIdentity(
            id=request.id,
            owner_id=actor.id,
            name=request.name,
            description=request.description,
            status=request.status,
            kind=request.kind,
            document_options=request.document_options,
        )
        self._catalog.add(template)
        return template

    def create_versioned(
        self,
        actor: User,
        request: TemplateCreate,
        content: bytes,
        expected_fonts: tuple[str, ...],
        *,
        recheck_actor: Callable[[], User] | None = None,
    ) -> tuple[TemplateIdentity, TemplateVersion]:
        """Validate and atomically publish the initial immutable content version."""
        if self._citation_styles != (request.kind == "csl"):
            raise TemplateRequestError
        if self._citation_styles:
            AuthorizationService.require_admin(actor)
        objects, validator = self._runtime()
        version_id = self._new_id()
        template = TemplateIdentity(
            request.id,
            actor.id,
            request.name,
            request.description,
            TemplateStatus.ACTIVE,
            1,
            version_id,
            request.kind,
            request.document_options,
        )
        validated = self._validate_version_content(
            template.kind, content, expected_fonts, validator
        )
        if validated.kind is not template.kind:
            raise TemplateRequestError("Template content must match its immutable type")
        if recheck_actor is not None:
            actor = recheck_actor()
            if request.kind == "csl":
                AuthorizationService.require_admin(actor)
        version = self._new_version(
            actor,
            template,
            version_id,
            content,
            validated,
            number=1,
        )
        key = self._key(version)
        self._catalog.reserve_create(template, version)
        try:
            self._put(objects, key, content)
            if recheck_actor is not None:
                actor = recheck_actor()
                if request.kind == "csl":
                    AuthorizationService.require_admin(actor)
            persisted = self._catalog.finalize_version(
                template.id,
                expected_revision=1,
                version_id=version.id,
                publication_token=self._publication_token(version),
                audit=self._audit(
                    actor, template, TemplateOperation.CREATE, version.id
                ),
            )
        except BaseException:
            self._compensate_pending(objects, version)
            raise
        return persisted, replace(
            version,
            publication_state=TemplatePublicationState.PUBLISHED,
            publication_token=None,
            publication_lease_expires_at=None,
        )

    def update_metadata(  # noqa: PLR0913 - explicit template metadata and CAS
        self,
        actor: User,
        template_id: UUID,
        *,
        expected_revision: int,
        name: str,
        description: str,
        document_options: DocumentOptions | None = None,
    ) -> TemplateIdentity:
        authorization = self.authorize_mutation(actor, template_id)
        candidate = TemplateIdentity(
            template_id,
            authorization.owner_id,
            name,
            description,
            TemplateStatus.ACTIVE,
            kind=authorization.kind,
            document_options=document_options,
        )
        return self._catalog.update_metadata(
            template_id,
            expected_revision=expected_revision,
            name=candidate.name,
            description=candidate.description,
            document_options=candidate.document_options,
            audit=self._audit_from_authorization(
                authorization, TemplateOperation.UPDATE_METADATA
            ),
        )

    def replace(  # noqa: PLR0913 - explicit publication inputs
        self,
        actor: User,
        template_id: UUID,
        *,
        expected_revision: int,
        content: bytes,
        expected_fonts: tuple[str, ...],
        recheck_actor: Callable[[], User] | None = None,
    ) -> tuple[TemplateIdentity, TemplateVersion]:
        objects, validator = self._runtime()
        template = self.get_visible(actor, template_id)
        authorization = self.authorize_mutation(actor, template_id)
        if template.status is not TemplateStatus.ACTIVE:
            raise TemplateConflictError
        validated = self._validate_version_content(
            template.kind, content, expected_fonts, validator
        )
        if validated.kind is not template.kind:
            raise TemplateRequestError("Template content must match its immutable type")

        def authorize_publication(recheck: Callable[[], User]) -> None:
            self.authorize_mutation(recheck(), template_id)

        if recheck_actor is not None:
            actor = recheck_actor()
            authorization = self.authorize_mutation(actor, template_id)
        version = self._new_version(
            actor,
            template,
            self._new_id(),
            content,
            validated,
            number=1,
        )
        version = self._catalog.reserve_version(
            template_id, expected_revision=expected_revision, version=version
        )
        return self._publish_reserved(
            objects,
            template,
            version,
            content,
            expected_revision,
            self._audit_from_authorization(
                authorization, TemplateOperation.REPLACE, version.id
            ),
            before_finalize=(
                partial(authorize_publication, recheck_actor)
                if recheck_actor is not None
                else None
            ),
        )

    def restore(
        self,
        actor: User,
        template_id: UUID,
        source_version_id: UUID,
        *,
        expected_revision: int,
    ) -> tuple[TemplateIdentity, TemplateVersion]:
        objects, _validator = self._runtime()
        template = self.get_visible(actor, template_id)
        authorization = self.authorize_mutation(actor, template_id)
        source = self._catalog.get_version(template_id, source_version_id)
        if source is None or template.status is not TemplateStatus.ACTIVE:
            raise TemplateUnavailableError
        content = self._verified_get(objects, source)
        version = replace(
            source,
            id=self._new_id(),
            number=1,
            object_owner_id=template.owner_id,
            created_at=self._clock(),
            created_by=actor.id,
            restored_from_version_id=source.id,
            publication_state=TemplatePublicationState.PENDING,
            publication_token=self._new_token(),
            publication_lease_expires_at=self._clock()
            + timedelta(
                seconds=self._required_recovery_policy().pending_publication_stale_seconds
            ),
        )
        version = self._catalog.reserve_version(
            template_id, expected_revision=expected_revision, version=version
        )
        return self._publish_reserved(
            objects,
            template,
            version,
            content,
            expected_revision,
            self._audit_from_authorization(
                authorization, TemplateOperation.RESTORE, version.id
            ),
        )

    def archive(
        self, actor: User, template_id: UUID, *, expected_revision: int
    ) -> TemplateIdentity:
        authorization = self.authorize_mutation(actor, template_id)
        return self._catalog.set_status(
            template_id,
            expected_revision=expected_revision,
            status=TemplateStatus.ARCHIVED.value,
            audit=self._audit_from_authorization(
                authorization, TemplateOperation.ARCHIVE
            ),
        )

    def delete(self, actor: User, template_id: UUID, *, expected_revision: int) -> None:
        objects, _validator = self._runtime()
        authorization = self.authorize_mutation(actor, template_id)
        versions = self._catalog.begin_delete(
            template_id,
            expected_revision=expected_revision,
            audit=self._audit_from_authorization(
                authorization, TemplateOperation.DELETE
            ),
        )
        for version in versions:
            self._delete(objects, self._key(version))
        self._catalog.finalize_delete(template_id)

    def list_versions(
        self, actor: User, template_id: UUID
    ) -> tuple[TemplateVersion, ...]:
        self.get_visible(actor, template_id)
        return self._catalog.list_versions(template_id)

    def download(
        self, actor: User, template_id: UUID, version_id: UUID | None = None
    ) -> tuple[TemplateIdentity, TemplateVersion, bytes]:
        objects, _validator = self._runtime()
        template = self.get_visible(actor, template_id)
        selected_id = version_id or template.current_version_id
        if selected_id is None:
            raise TemplateUnavailableError
        version = self._catalog.get_version(template_id, selected_id)
        if version is None:
            raise TemplateUnavailableError
        return template, version, self._verified_get(objects, version)

    def resolve_frozen_version(
        self, template_id: UUID, version_id: UUID
    ) -> tuple[TemplateVersion, bytes]:
        """Give a processor the exact immutable version frozen on its job."""
        objects, _validator = self._runtime()
        version = self._catalog.get_version(template_id, version_id)
        if version is None:
            raise TemplateUnavailableError
        return version, self._verified_get(objects, version)

    def _validate_version_content(
        self,
        kind: TemplateAssetKind,
        content: bytes,
        expected_fonts: tuple[str, ...],
        office_validator: Callable[[bytes, TemplateFontDeclaration], ValidatedTemplate],
    ) -> ValidatedTemplate:
        if kind == "csl":
            if expected_fonts:
                raise TemplateRequestError("CSL styles cannot declare fonts")
            if self._validate_csl is None:
                raise TemplateStorageError
            return self._validate_csl(content)
        return office_validator(content, TemplateFontDeclaration(expected_fonts))

    def resolve_csl_style(self, template_id: UUID, version_id: UUID) -> bytes:
        """Resolve a published style version already pinned by job admission."""
        template = self._catalog.get(template_id)
        if template is None or template.kind != "csl":
            raise TemplateUnavailableError
        return self.resolve_frozen_version(template_id, version_id)[1]

    def search(self, actor: User, query: TemplateSearch) -> TemplatePage:
        return self._catalog.search(
            replace(query, kind="csl") if self._citation_styles else query,
            viewer_id=actor.id,
            viewer_is_admin=actor.role is Role.ADMIN,
        )

    def get_visible(self, actor: User, template_id: UUID) -> TemplateIdentity:
        template = self._catalog.get(template_id)
        if (
            template is None
            or (template.kind == "csl") != self._citation_styles
            or not self._is_visible(actor, template)
        ):
            raise TemplateUnavailableError
        return template

    def authorize_mutation(
        self, actor: User, template_id: UUID
    ) -> TemplateAuthorization:
        template = self._catalog.get(template_id)
        if template is None or (template.kind == "csl") != self._citation_styles:
            raise TemplateUnavailableError
        if self._citation_styles:
            AuthorizationService.require_admin(actor)
        else:
            AuthorizationService.require_owner_or_admin(actor, template.owner_id)
        return self._authorization(actor, template, TemplateOperation.MUTATE)

    def set_preferred(self, actor: User, template_id: UUID) -> None:
        template = self.get_visible(actor, template_id)
        if template.status is not TemplateStatus.ACTIVE:
            raise TemplateUnavailableError
        if template.kind is not TemplateKind.DOCX:
            raise TemplateRequestError(
                "PowerPoint templates are selected explicitly per presentation"
            )
        self._selections.set_preferred_audited(
            actor.id,
            template_id,
            self._audit(actor, template, TemplateOperation.SET_PREFERRED),
        )

    def clear_preferred(self, actor: User) -> None:
        self._selections.clear_preferred_audited(
            actor.id,
            TemplateAuditRecord(
                self._new_id(),
                actor.id,
                actor.id,
                UUID(int=0),
                TemplateOperation.CLEAR_PREFERRED.value,
                None,
                False,
                self._clock(),
            ),
        )

    def set_system_fallback(
        self, actor: User, template_id: UUID
    ) -> TemplateAuthorization:
        AuthorizationService.require_admin(actor)
        template = self._catalog.get(template_id)
        if template is None or template.status is not TemplateStatus.ACTIVE:
            raise TemplateUnavailableError
        if template.kind is not TemplateKind.DOCX:
            raise TemplateRequestError(
                "PowerPoint templates are selected explicitly per presentation"
            )
        authorization = self._authorization(
            actor, template, TemplateOperation.SET_SYSTEM_FALLBACK
        )
        if self._objects is None:
            self._selections.set_system_fallback(template_id)
        else:
            self._selections.set_system_fallback_audited(
                template_id,
                self._audit_from_authorization(
                    authorization, TemplateOperation.SET_SYSTEM_FALLBACK
                ),
            )
        return authorization

    def resolve(self, actor: User) -> TemplateIdentity | None:
        return self._selections.resolve(actor.id)

    def resolve_with_source(
        self, actor: User
    ) -> tuple[TemplateIdentity | None, TemplateSelectionSource]:
        """Resolve the current immutable template and its authoritative source."""
        return self._selections.resolve_with_source(actor.id)

    def selection_context(self, actor: User) -> tuple[UUID | None, UUID | None]:
        """Return the actor preference and system fallback identifiers together."""
        return self._selections.context(actor.id)

    def selection_label(self, actor: User, template: TemplateIdentity) -> str:
        """Describe whether the resolved active template is personal or system-wide."""
        if self._selections.preferred_id(actor.id) == template.id:
            return "Preferred template"
        return "System fallback template"

    @staticmethod
    def _is_visible(actor: User, template: TemplateIdentity) -> bool:
        return (
            template.status is TemplateStatus.ACTIVE
            or template.owner_id == actor.id
            or actor.role is Role.ADMIN
        )

    @staticmethod
    def _authorization(
        actor: User,
        template: TemplateIdentity,
        operation: TemplateOperation,
    ) -> TemplateAuthorization:
        return TemplateAuthorization(
            actor_id=actor.id,
            owner_id=template.owner_id,
            template_id=template.id,
            operation=operation,
            kind=template.kind,
            administrator_intervention=(
                actor.role is Role.ADMIN
                and (
                    actor.id != template.owner_id
                    or operation is TemplateOperation.SET_SYSTEM_FALLBACK
                )
            ),
        )

    def _runtime(
        self,
    ) -> tuple[
        ObjectStore,
        Callable[[bytes, TemplateFontDeclaration], ValidatedTemplate],
    ]:
        if self._objects is None or self._validate_content is None:
            raise RuntimeError("Template version runtime is not configured")
        return self._objects, self._validate_content

    def _required_recovery_policy(self) -> TemplateRecoveryPolicy:
        if self._recovery_policy is None:
            raise RuntimeError("Template recovery policy is not configured")
        return self._recovery_policy

    def _new_version(  # noqa: PLR0913 - immutable version fields are explicit
        self,
        actor: User,
        template: TemplateIdentity,
        version_id: UUID,
        content: bytes,
        validated: ValidatedTemplate,
        *,
        number: int,
    ) -> TemplateVersion:
        policy = self._required_recovery_policy()
        created_at = self._clock()
        return TemplateVersion(
            version_id,
            template.id,
            number,
            template.owner_id,
            validated.sha256,
            len(content),
            created_at,
            actor.id,
            None,
            validated.declared_fonts,
            validated.resolved_fonts,
            ("static_csl", "pandoc_citeproc")
            if template.kind == "csl"
            else ("static_ooxml", "pandoc_blank_conversion", "libreoffice_open_save"),
            TemplatePublicationState.PENDING,
            self._new_token(),
            created_at + timedelta(seconds=policy.pending_publication_stale_seconds),
        )

    @staticmethod
    def _key(version: TemplateVersion) -> ObjectKey:
        return ObjectKey(
            ObjectScope.TEMPLATE_VERSION, version.object_owner_id, version.id
        )

    def _publish_reserved(  # noqa: PLR0913, PLR0917
        self,
        objects: ObjectStore,
        template: TemplateIdentity,
        version: TemplateVersion,
        content: bytes,
        expected_revision: int,
        audit: TemplateAuditRecord,
        *,
        before_finalize: Callable[[], None] | None = None,
    ) -> tuple[TemplateIdentity, TemplateVersion]:
        key = self._key(version)
        try:
            self._put(objects, key, content)
            if before_finalize is not None:
                before_finalize()
            updated = self._catalog.finalize_version(
                template.id,
                expected_revision=expected_revision,
                version_id=version.id,
                publication_token=self._publication_token(version),
                audit=audit,
            )
        except BaseException:
            self._compensate_pending(objects, version)
            raise
        return updated, replace(
            version,
            publication_state=TemplatePublicationState.PUBLISHED,
            publication_token=None,
            publication_lease_expires_at=None,
        )

    def reclaim_pending(self) -> int:
        """Claim and retry stale unpublished objects plus deletion tombstones."""
        objects, _validator = self._runtime()
        policy = self._required_recovery_policy()
        now = self._clock()
        token = self._new_token()
        reclaimed = 0
        for version in self._catalog.claim_stale_pending(
            stale_before=now,
            lease_expires_at=now
            + timedelta(seconds=policy.pending_publication_stale_seconds),
            publication_token=token,
        ):
            try:
                objects.delete(self._key(version))
            except ObjectStoreError:
                self._catalog.release_pending_claim(
                    version.template_id,
                    version.id,
                    token,
                    retry_at=now,
                )
                continue
            if self._catalog.abort_pending(version.template_id, version.id, token):
                reclaimed += 1
        for template_id, versions in self._catalog.pending_deletions():
            try:
                for version in versions:
                    objects.delete(self._key(version))
            except ObjectStoreError:
                continue
            self._catalog.finalize_delete(template_id)
            reclaimed += 1
        return reclaimed

    def _compensate_pending(
        self, objects: ObjectStore, version: TemplateVersion
    ) -> None:
        try:
            objects.delete(self._key(version))
        except ObjectStoreError:
            return
        self._catalog.abort_pending(
            version.template_id,
            version.id,
            self._publication_token(version),
        )

    @staticmethod
    def _publication_token(version: TemplateVersion) -> UUID:
        if version.publication_token is None:  # guarded by the domain model
            raise TemplateConflictError
        return version.publication_token

    def _audit(
        self,
        actor: User,
        template: TemplateIdentity,
        operation: TemplateOperation,
        version_id: UUID | None = None,
    ) -> TemplateAuditRecord:
        authorization = self._authorization(actor, template, operation)
        return self._audit_from_authorization(authorization, operation, version_id)

    def _audit_from_authorization(
        self,
        authorization: TemplateAuthorization,
        operation: TemplateOperation,
        version_id: UUID | None = None,
    ) -> TemplateAuditRecord:
        return TemplateAuditRecord(
            self._new_id(),
            authorization.actor_id,
            authorization.owner_id,
            authorization.template_id,
            operation.value,
            version_id,
            authorization.administrator_intervention,
            self._clock(),
        )

    @staticmethod
    def _put(objects: ObjectStore, key: ObjectKey, content: bytes) -> None:
        try:
            objects.put(key, content)
        except ObjectStoreError:
            raise TemplateStorageError from None

    @staticmethod
    def _get(objects: ObjectStore, key: ObjectKey) -> bytes:
        try:
            return objects.get(key)
        except ObjectNotFoundError, ObjectStoreError:
            raise TemplateStorageError from None

    def _verified_get(self, objects: ObjectStore, version: TemplateVersion) -> bytes:
        content = self._get(objects, self._key(version))
        if (
            len(content) != version.size
            or hashlib.sha256(content).hexdigest() != version.sha256
        ):
            raise TemplateIntegrityError from None
        return content

    @staticmethod
    def _delete(objects: ObjectStore, key: ObjectKey) -> None:
        try:
            objects.delete(key)
        except ObjectStoreError:
            raise TemplateStorageError from None
