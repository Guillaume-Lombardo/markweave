"""Authenticated, scanned presentation planning and default reference download."""

from typing import Annotated

from anyio import sleep
from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.types import Receive

from markweave.auth.models import User
from markweave.http.dependencies import HttpDependencies
from markweave.http.errors import (
    ConversionValidationHTTPError,
    capacity_error_responses,
    error_responses,
)
from markweave.http.middleware import CONVERSION_UPLOAD_RECEIVE
from markweave.http.routers.conversions import _admit_source
from markweave.jobs.errors import JobRequestError
from markweave.jobs.models import SourceKind, source_kind_for_filename
from markweave.presentations.models import PresentationDialect
from markweave.presentations.preview import (
    PreviewLimits,
    PreviewProcesses,
    PreviewRequest,
    PreviewWorkerFailed,
    PreviewWorkerUnavailable,
    log_preview_failure,
)
from markweave.presentations.runtime import default_reference, preparation_limits

_PREVIEW_MEMORY_MESSAGE = (
    "The presentation preview needs more memory than its configured limit."
)


def _disconnect_waiter(receive: Receive | None):
    """Return a coroutine function that finishes when the client disconnects."""

    async def disconnected() -> None:
        if receive is None:
            await sleep(float("inf"))
            return
        while (await receive())["type"] != "http.disconnect":
            # The body is already consumed; avoid spinning on stray messages.
            await sleep(0.05)

    return disconnected


class PresentationPlanResponse(BaseModel):
    dialect: PresentationDialect
    slide_level: int
    titles: tuple[str, ...]
    warnings: tuple[str, ...]
    explicit_breaks: bool


def build_router(
    dependencies: HttpDependencies, admission_route: type[APIRoute]
) -> APIRouter:
    router = APIRouter()
    settings = dependencies.settings
    previews = PreviewProcesses(
        PreviewLimits(
            max_processes=settings.presentation_preview_max_processes,
            max_per_user=settings.presentation_preview_max_per_user,
            timeout_seconds=settings.presentation_preview_timeout_seconds,
            memory_limit_bytes=settings.presentation_preview_memory_limit_bytes,
        )
    )

    async def preview_presentation(  # noqa: PLR0913, PLR0917 - HTTP form and context
        request: Request,
        actor: Annotated[User, Depends(dependencies.mutation_actor)],
        source: Annotated[UploadFile, File()],
        dialect: Annotated[PresentationDialect, Form()] = PresentationDialect.AUTO,
        slide_level: Annotated[int, Form(ge=1, le=6)] = 2,
        allow_large_archive: Annotated[bool, Form()] = False,
    ) -> PresentationPlanResponse:
        try:
            kind = source_kind_for_filename(source.filename or "")
        except ValueError:
            await source.close()
            raise JobRequestError from None
        with previews.admit(actor.id):
            content, size_override = await _admit_source(
                dependencies, source, kind, confirmed=allow_large_archive
            )
            archive_limits, image_limits = preparation_limits(settings)
            # Markdown parsing is CPU-bound Python. Keep it off the API process so
            # large previews cannot hold the interpreter lock that serves requests.
            preview = PreviewRequest(
                content,
                archive=kind is SourceKind.ARCHIVE,
                archive_limits=archive_limits.for_confirmed_archive(
                    bool(size_override)
                ),
                image_limits=image_limits,
                raster_policy=settings.conversion_image_oversize_policy,
                dialect=dialect,
                slide_level=slide_level,
                html_policy=settings.conversion_html_policy,
                blockquote_max_line_visits=settings.conversion_blockquote_max_line_visits,
                blockquote_timeout_seconds=settings.conversion_blockquote_timeout_seconds,
                footnote_expansion_max_bytes=settings.footnote_expansion_max_bytes,
            )
            try:
                outcome = await previews.plan(
                    preview,
                    disconnected=_disconnect_waiter(
                        getattr(request.state, CONVERSION_UPLOAD_RECEIVE, None)
                    ),
                )
            except (PreviewWorkerUnavailable, PreviewWorkerFailed) as error:
                log_preview_failure(error, actor.id)
                if (
                    isinstance(error, PreviewWorkerFailed)
                    and error.exception_type == "MemoryError"
                ):
                    raise ConversionValidationHTTPError(
                        _PREVIEW_MEMORY_MESSAGE
                    ) from None
                raise
        if outcome.error is not None:
            raise ConversionValidationHTTPError(outcome.error)
        return PresentationPlanResponse(
            dialect=outcome.dialect,
            slide_level=slide_level,
            titles=outcome.titles,
            warnings=outcome.warnings,
            explicit_breaks=outcome.explicit_breaks,
        )

    router.add_api_route(
        "/api/v1/presentation-plan",
        preview_presentation,
        methods=["POST"],
        route_class_override=admission_route,
        response_model=PresentationPlanResponse,
        tags=["presentations"],
        responses=capacity_error_responses(401, 403, 408, 413, 422, 429, 503),
    )

    @router.get(
        "/api/v1/presentation-reference",
        tags=["presentations"],
        responses={
            200: {
                "description": "Native Pandoc PowerPoint reference",
                "content": {
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            },
            **error_responses(401, 503),
        },
        response_class=Response,
    )
    def download_presentation_reference(
        actor: Annotated[User, Depends(dependencies.current_user)],
    ) -> Response:
        return Response(
            default_reference(settings),
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            headers={
                "Content-Disposition": 'attachment; filename="reference.pptx"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    return router
