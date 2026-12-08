"""FastAPI application composition root."""

from fastapi import FastAPI

from markweave.auth.api_tokens import ApiTokenError
from markweave.config import Settings
from markweave.http.api_token_auth import ApiTokenAuthentication, token_error_response
from markweave.http.components import AppComponents, build_components
from markweave.http.dependencies import HttpDependencies
from markweave.http.errors import (
    install_error_handlers,
    install_webhook_error_handlers,
)
from markweave.http.lifecycle import build_lifespan, resolve_components
from markweave.http.middleware import (
    BoundedRequestBody,
    ConversionUploadLifetime,
    PublicBasePath,
)
from markweave.http.openapi import document_openapi_contract
from markweave.http.routers import (
    administration,
    api_tokens,
    audit_observability,
    authentication,
    composer_admin_policy,
    composer_authors,
    composer_connections,
    composer_docx_edits,
    composer_drafts,
    composer_fill_templates,
    composer_fills,
    composer_generations,
    composer_library,
    composer_model_steps,
    composer_office_edit_steps,
    composer_office_structure,
    composer_revisions,
    conversions,
    oidc,
    presentations,
    reversions,
    templates,
    webhooks,
)
from markweave.jobs.runner import EmbeddedWorker
from markweave.malware import UploadScanner
from markweave.observability import CorrelationMiddleware
from markweave.version import VERSION


def create_app(  # noqa: PLR0913 - explicit lifecycle composition inputs
    settings: Settings | None = None,
    *,
    components: AppComponents | None = None,
    scanner: UploadScanner | None = None,
    embedded_worker: EmbeddedWorker | None = None,
    embedded_worker_stop_timeout_seconds: float = 30.0,
    manage_components: bool = False,
) -> FastAPI:
    """Create a configured application or fail before serving requests."""

    resolved_settings = settings if settings is not None else Settings.load()
    resolved_components, owns_components = resolve_components(
        resolved_settings,
        components=components,
        scanner=scanner,
        manage_components=manage_components,
        component_builder=build_components,
    )
    lifespan = build_lifespan(
        resolved_components,
        owns_components=owns_components,
        embedded_worker=embedded_worker,
        embedded_worker_stop_timeout_seconds=embedded_worker_stop_timeout_seconds,
    )
    app = FastAPI(
        title="Markdown Converter API",
        version=VERSION,
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(
        BoundedRequestBody,
        reversion_maximum_bytes=(
            resolved_settings.reversion_request_max_bytes
            if resolved_components.reversions is not None
            else None
        ),
        template_maximum_bytes=resolved_settings.template_request_max_bytes,
        template_metadata_maximum_bytes=(
            resolved_settings.template_metadata_request_max_bytes
        ),
        composer_maximum_bytes=resolved_settings.composer_http_request_max_bytes,
    )
    app.add_middleware(ConversionUploadLifetime)
    app.add_middleware(
        ApiTokenAuthentication,
        routes=app.router.routes,
        store=resolved_components.api_tokens,
        cookie_name=resolved_settings.session_cookie_name,
    )
    app.add_middleware(
        CorrelationMiddleware,
        metrics=resolved_components.metrics,
    )
    if resolved_settings.public_base_path:
        # Outermost, so every inner middleware and route sees the public path.
        app.add_middleware(PublicBasePath, base_path=resolved_settings.public_base_path)
    app.state.components = resolved_components
    app.state.conversion_retry_after_seconds = (
        resolved_settings.conversion_retry_after_seconds
    )
    app.state.composer_retry_after_seconds = (
        resolved_settings.composer_retry_after_seconds
        if resolved_settings.composer_retry_after_seconds is not None
        else resolved_settings.conversion_retry_after_seconds
    )
    app.state.reversion_retry_after_seconds = (
        resolved_settings.reversion_retry_after_seconds
    )
    install_error_handlers(app)
    install_webhook_error_handlers(app)

    @app.exception_handler(ApiTokenError)
    def handle_api_token_error(_request, error: ApiTokenError):
        return token_error_response(error)

    public_origin = (
        str(resolved_settings.public_origin).rstrip("/").casefold()
        if resolved_settings.public_origin is not None
        else None
    )
    dependencies = HttpDependencies(
        settings=resolved_settings,
        components=resolved_components,
        authentication=resolved_components.authentication,
        public_origin=public_origin,
    )
    conversion_upload_route = conversions.upload_route(dependencies)
    routers = (
        audit_observability.build_router(dependencies, embedded_worker),
        authentication.build_router(dependencies),
        oidc.build_router(dependencies),
        api_tokens.build_router(dependencies),
        composer_admin_policy.build_router(dependencies),
        composer_authors.build_router(dependencies),
        composer_connections.build_router(dependencies),
        composer_docx_edits.build_router(dependencies),
        composer_drafts.build_router(dependencies),
        composer_generations.build_router(dependencies),
        composer_fill_templates.build_router(dependencies),
        composer_fills.build_router(dependencies),
        composer_library.build_router(dependencies),
        composer_model_steps.build_router(dependencies),
        composer_office_edit_steps.build_router(dependencies),
        composer_office_structure.build_router(dependencies),
        composer_revisions.build_router(dependencies),
        administration.build_router(dependencies),
        conversions.build_router(dependencies, conversion_upload_route),
        presentations.build_router(dependencies, conversion_upload_route),
        reversions.build_router(dependencies),
        templates.build_router(dependencies),
        templates.build_router(dependencies, citation_styles=True),
        webhooks.build_router(dependencies),
    )
    for router in routers:
        app.router.routes.extend(router.routes)
    document_openapi_contract(
        app, session_cookie_name=resolved_settings.session_cookie_name
    )
    return app
