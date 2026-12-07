"""Template catalog, version, download, and preference routes."""

from functools import partial
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
)
from starlette.concurrency import run_in_threadpool

from markweave.auth.models import User
from markweave.conversion.document_options import (
    MAX_TOC_DEPTH,
    DocumentOptions,
    PdfProfile,
)
from markweave.http.api_token_auth import token_principal
from markweave.http.dependencies import HttpDependencies
from markweave.http.errors import error_responses
from markweave.http.responses import (
    citation_style_response,
    expected_revision,
    template_etag,
    template_response,
)
from markweave.http.schemas import (
    CitationStylePageResponse,
    CitationStyleResponse,
    TemplateAdministrationContextResponse,
    TemplateMetadataRequest,
    TemplatePageResponse,
    TemplateResponse,
    TemplateVersionResponse,
)
from markweave.templates.errors import (
    TemplateRequestError,
    TemplateValidationError,
    TemplateValidationErrorCode,
)
from markweave.templates.models import (
    TemplateCreate,
    TemplateIdentity,
    TemplateKind,
    TemplatePage,
    TemplateSearch,
    TemplateStatus,
)
from markweave.templates.service import TemplateService

_TEMPLATE_MEDIA_TYPES = {
    TemplateKind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    TemplateKind.PPTX: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "csl": "application/vnd.citationstyles.style+xml",
}
_TEMPLATE_CONTENT = {
    media_type: {"schema": {"type": "string", "format": "binary"}}
    for media_type in _TEMPLATE_MEDIA_TYPES.values()
}


def _expected_fonts_from_form(values: list[str]) -> tuple[str, ...]:
    """Decode the explicit multipart sentinel used to clear a declaration."""

    if values == [""]:
        return ()
    return tuple(values)


def build_router(  # noqa: PLR0915 - route declarations are intentionally grouped
    dependencies: HttpDependencies, *, citation_styles: bool = False
) -> APIRouter:
    """Build template routes bound to one application."""

    router = APIRouter(tags=["citation-styles" if citation_styles else "templates"])
    settings = dependencies.settings
    components = dependencies.components
    auth = dependencies.authentication
    base = "/api/v1/citation-styles" if citation_styles else "/api/v1/templates"
    identity_schema = CitationStyleResponse if citation_styles else TemplateResponse
    page_schema = CitationStylePageResponse if citation_styles else TemplatePageResponse
    media_types = (
        ("application/vnd.citationstyles.style+xml",)
        if citation_styles
        else (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
    )
    content_schema = {key: _TEMPLATE_CONTENT[key] for key in media_types}

    def runtime() -> TemplateService:
        service = dependencies.template_runtime()
        return service.for_citation_styles() if citation_styles else service

    def identity(
        template: TemplateIdentity,
    ) -> TemplateResponse | CitationStyleResponse:
        if citation_styles:
            return citation_style_response(template, auth)
        return template_response(template, auth)

    if not citation_styles:

        @router.get(
            "/api/v1/template-context",
            response_model=TemplateAdministrationContextResponse,
            responses=error_responses(401, 503),
        )
        def get_template_administration_context(
            response: Response,
            actor: Annotated[User, Depends(dependencies.current_user)],
        ) -> TemplateAdministrationContextResponse:
            response.headers["Cache-Control"] = "no-store"
            preferred_id, fallback_id = runtime().selection_context(actor)
            return TemplateAdministrationContextResponse(
                preferred_template_id=preferred_id,
                system_fallback_template_id=fallback_id,
                template_max_archive_bytes=settings.template_max_archive_bytes,
            )

    @router.get(
        base,
        response_model=page_schema,
        responses=error_responses(401, 422, 503),
    )
    def list_templates(  # noqa: PLR0913, PLR0917 - explicit query contract
        actor: Annotated[User, Depends(dependencies.current_user)],
        name: str | None = None,
        description: str | None = None,
        owner_id: UUID | None = None,
        template_status: Annotated[TemplateStatus | None, Query(alias="status")] = None,
        kind: TemplateKind | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> TemplatePageResponse | CitationStylePageResponse:
        page: TemplatePage = runtime().search(
            actor,
            TemplateSearch(
                name=name,
                kind=kind,
                description=description,
                owner_id=owner_id,
                status=template_status,
                offset=offset,
                limit=limit,
            ),
        )
        return page_schema.model_validate(
            {
                "items": tuple(identity(item) for item in page.items),
                "total": page.total,
                "offset": page.offset,
                "limit": page.limit,
            }
        )

    @router.post(
        base,
        response_model=identity_schema,
        status_code=201,
        responses=error_responses(401, 403, 413, 422, 503),
    )
    async def create_template(  # noqa: PLR0913, PLR0917 - explicit multipart contract
        request: Request,
        response: Response,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        name: Annotated[str, Form()],
        description: Annotated[str, Form()],
        expected_fonts: Annotated[list[str], Form()],
        content: Annotated[UploadFile, File()],
        kind: Annotated[TemplateKind, Form()] = TemplateKind.DOCX,
        toc: Annotated[bool | None, Form()] = None,
        toc_depth: Annotated[int | None, Form(ge=1, le=MAX_TOC_DEPTH)] = None,
        number_sections: Annotated[bool | None, Form()] = None,
        pdf_profile: Annotated[
            PdfProfile | None, Form(description="Default export profile for PDF jobs.")
        ] = None,
    ) -> TemplateResponse | CitationStyleResponse:
        try:
            data = await content.read(settings.template_max_archive_bytes + 1)
        finally:
            await content.close()
        if len(data) > settings.template_max_archive_bytes:
            raise TemplateValidationError(
                code=TemplateValidationErrorCode.LIMIT_EXCEEDED,
                message="Word template exceeds configured limits.",
            )
        if not data:
            raise TemplateValidationError(
                code=TemplateValidationErrorCode.INVALID_PACKAGE,
                message="Word template package is invalid.",
            )
        await run_in_threadpool(components.scanner.scan, data)
        if (
            len(name) > settings.template_max_name_characters
            or len(description) > settings.template_max_description_characters
        ):
            raise TemplateRequestError
        try:
            template, _version = await run_in_threadpool(
                runtime().create_versioned,
                actor,
                TemplateCreate(
                    uuid4(),
                    name,
                    description,
                    kind="csl" if citation_styles else kind,
                    document_options=(
                        DocumentOptions(toc, toc_depth, number_sections, pdf_profile)
                        if any(
                            value is not None
                            for value in (toc, toc_depth, number_sections, pdf_profile)
                        )
                        else None
                    ),
                ),
                data,
                _expected_fonts_from_form(expected_fonts),
                recheck_actor=(
                    partial(dependencies.recheck_token_actor, request)
                    if token_principal(request) is not None
                    else None
                ),
            )
        except ValueError:
            raise TemplateRequestError from None
        response.headers["ETag"] = template_etag(template)
        response.headers["Location"] = f"{base}/{template.id}"
        return identity(template)

    @router.get(
        f"{base}/{{template_id}}",
        response_model=identity_schema,
        responses=error_responses(401, 404, 422, 503),
    )
    def get_template(
        template_id: UUID,
        response: Response,
        actor: Annotated[User, Depends(dependencies.current_user)],
    ) -> TemplateResponse | CitationStyleResponse:
        template = runtime().get_visible(actor, template_id)
        response.headers["ETag"] = template_etag(template)
        return identity(template)

    @router.patch(
        f"{base}/{{template_id}}",
        response_model=identity_schema,
        responses=error_responses(401, 403, 404, 412, 422, 428, 503),
    )
    def update_template(
        template_id: UUID,
        payload: TemplateMetadataRequest,
        response: Response,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> TemplateResponse | CitationStyleResponse:
        if (
            len(payload.name) > settings.template_max_name_characters
            or len(payload.description) > settings.template_max_description_characters
        ):
            raise TemplateRequestError
        try:
            template = runtime().update_metadata(
                actor,
                template_id,
                expected_revision=expected_revision(template_id, if_match),
                name=payload.name,
                description=payload.description,
                document_options=(
                    payload.document_options.to_domain()
                    if payload.document_options is not None
                    else None
                ),
            )
        except ValueError:
            raise TemplateRequestError from None
        response.headers["ETag"] = template_etag(template)
        return identity(template)

    @router.put(
        f"{base}/{{template_id}}/content",
        response_model=TemplateVersionResponse,
        status_code=201,
        responses=error_responses(401, 403, 404, 412, 413, 422, 428, 503),
    )
    async def replace_template(  # noqa: PLR0913, PLR0917 - explicit multipart contract
        request: Request,
        template_id: UUID,
        response: Response,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        content: Annotated[UploadFile, File()],
        expected_fonts: Annotated[list[str], Form()],
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> TemplateVersionResponse:
        try:
            data = await content.read(settings.template_max_archive_bytes + 1)
        finally:
            await content.close()
        if len(data) > settings.template_max_archive_bytes:
            raise TemplateValidationError(
                TemplateValidationErrorCode.LIMIT_EXCEEDED,
                "Word template exceeds configured limits.",
            )
        if not data:
            raise TemplateValidationError(
                TemplateValidationErrorCode.INVALID_PACKAGE,
                "Word template package is invalid.",
            )
        await run_in_threadpool(components.scanner.scan, data)
        template, version = await run_in_threadpool(
            runtime().replace,
            actor,
            template_id,
            expected_revision=expected_revision(template_id, if_match),
            content=data,
            expected_fonts=_expected_fonts_from_form(expected_fonts),
            recheck_actor=(
                partial(dependencies.recheck_token_actor, request)
                if token_principal(request) is not None
                else None
            ),
        )
        response.headers["ETag"] = template_etag(template)
        return TemplateVersionResponse.model_validate(version)

    @router.get(
        f"{base}/{{template_id}}/versions",
        response_model=tuple[TemplateVersionResponse, ...],
        responses=error_responses(401, 404, 422, 503),
    )
    def list_template_versions(
        template_id: UUID,
        actor: Annotated[User, Depends(dependencies.current_user)],
    ) -> tuple[TemplateVersionResponse, ...]:
        return tuple(
            TemplateVersionResponse.model_validate(version)
            for version in runtime().list_versions(actor, template_id)
        )

    def template_download_response(
        actor: User, template_id: UUID, version_id: UUID | None
    ) -> Response:
        _template, version, data = runtime().download(actor, template_id, version_id)
        return Response(
            data,
            media_type=_TEMPLATE_MEDIA_TYPES[_template.kind],
            headers={
                "Content-Disposition": (
                    f'attachment; filename="template-{template_id}-v'
                    f'{version.number}.{_template.kind}"'
                ),
                "Cache-Control": "private, no-store",
                "ETag": f'"sha256-{version.sha256}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get(
        f"{base}/{{template_id}}/content",
        response_class=Response,
        responses={
            200: {
                "description": "Immutable current citation style"
                if citation_styles
                else "Immutable current Word template",
                "content": content_schema,
            },
            **error_responses(401, 404, 422, 503),
        },
    )
    def download_current_template(
        template_id: UUID,
        actor: Annotated[User, Depends(dependencies.current_user)],
    ) -> Response:
        return template_download_response(actor, template_id, None)

    @router.get(
        f"{base}/{{template_id}}/versions/{{version_id}}/content",
        response_class=Response,
        responses={
            200: {
                "description": "Immutable historical citation style"
                if citation_styles
                else "Immutable historical Word template",
                "content": content_schema,
            },
            **error_responses(401, 404, 422, 503),
        },
    )
    def download_template_version(
        template_id: UUID,
        version_id: UUID,
        actor: Annotated[User, Depends(dependencies.current_user)],
    ) -> Response:
        return template_download_response(actor, template_id, version_id)

    @router.post(
        f"{base}/{{template_id}}/versions/{{version_id}}/restore",
        response_model=TemplateVersionResponse,
        status_code=201,
        responses=error_responses(401, 403, 404, 412, 422, 428, 503),
    )
    def restore_template_version(
        template_id: UUID,
        version_id: UUID,
        response: Response,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> TemplateVersionResponse:
        template, version = runtime().restore(
            actor,
            template_id,
            version_id,
            expected_revision=expected_revision(template_id, if_match),
        )
        response.headers["ETag"] = template_etag(template)
        return TemplateVersionResponse.model_validate(version)

    @router.post(
        f"{base}/{{template_id}}/archive",
        response_model=identity_schema,
        responses=error_responses(401, 403, 404, 412, 422, 428, 503),
    )
    def archive_template(
        template_id: UUID,
        response: Response,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> TemplateResponse | CitationStyleResponse:
        template = runtime().archive(
            actor,
            template_id,
            expected_revision=expected_revision(template_id, if_match),
        )
        response.headers["ETag"] = template_etag(template)
        return identity(template)

    @router.delete(
        f"{base}/{{template_id}}",
        status_code=204,
        responses=error_responses(401, 403, 404, 412, 422, 428, 503),
    )
    def delete_template(
        template_id: UUID,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> None:
        runtime().delete(
            actor,
            template_id,
            expected_revision=expected_revision(template_id, if_match),
        )

    if not citation_styles:

        @router.put(
            f"{base}/{{template_id}}/preferred",
            status_code=204,
            responses=error_responses(401, 403, 404, 422, 503),
        )
        def set_preferred_template(
            template_id: UUID,
            actor: Annotated[User, Depends(dependencies.mutation_actor)],
        ) -> None:
            runtime().set_preferred(actor, template_id)

        @router.delete(
            "/api/v1/template-preference",
            status_code=204,
            responses=error_responses(401, 403, 422, 503),
        )
        def clear_preferred_template(
            actor: Annotated[User, Depends(dependencies.mutation_actor)],
        ) -> None:
            runtime().clear_preferred(actor)

        @router.put(
            f"{base}/{{template_id}}/system-fallback",
            status_code=204,
            responses=error_responses(401, 403, 404, 422, 503),
        )
        def set_system_fallback_template(
            template_id: UUID,
            actor: Annotated[User, Depends(dependencies.mutation_actor)],
        ) -> None:
            runtime().set_system_fallback(actor, template_id)

    return router
