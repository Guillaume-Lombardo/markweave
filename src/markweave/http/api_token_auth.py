"""Opt-in Bearer authorization for explicitly scoped HTTP operations."""

from __future__ import annotations

import re
from dataclasses import replace
from http import HTTPStatus
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.requests import cookie_parser
from starlette.routing import Match

from markweave.auth.api_tokens import (
    ApiTokenError,
    Principal,
    TokenAuditOperation,
    TokenScope,
    invalid_token,
)
from markweave.observability import CORRELATION_STATE_KEY, log_event
from markweave.persistence.errors import PersistenceError
from markweave.persistence.token_audit import TokenRequestEvidence

if TYPE_CHECKING:
    from collections.abc import Sequence

    from starlette.routing import BaseRoute
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from markweave.auth.api_tokens import TokenIdentity
    from markweave.persistence.api_tokens import SqlApiTokens

# Entries use FastAPI's registered route templates and explicitly list their methods.
# Unlisted routes, including all reverse conversion and Composer, stay session-only.
TOKEN_OPERATIONS: dict[tuple[str, str], TokenScope | None] = {
    ("/api/v1/whoami", "GET"): None,
    ("/api/v1/conversion-options", "GET"): TokenScope.CONVERSIONS,
    ("/api/v1/conversions", "GET"): TokenScope.CONVERSIONS,
    ("/api/v1/conversions", "POST"): TokenScope.CONVERSIONS,
    ("/api/v1/conversions/{job_id}", "GET"): TokenScope.CONVERSIONS,
    ("/api/v1/conversions/{job_id}", "DELETE"): TokenScope.CONVERSIONS,
    ("/api/v1/conversions/{job_id}/result", "GET"): TokenScope.CONVERSIONS,
    ("/api/v1/conversions/{job_id}/result/manifest", "GET"): TokenScope.CONVERSIONS,
    ("/api/v1/presentation-plan", "POST"): TokenScope.CONVERSIONS,
    ("/api/v1/presentation-reference", "GET"): TokenScope.CONVERSIONS,
    ("/api/v1/template-context", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/templates", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/templates", "POST"): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/templates/{template_id}", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/templates/{template_id}", "PATCH"): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/templates/{template_id}", "DELETE"): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/templates/{template_id}/versions", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/templates/{template_id}/content", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/templates/{template_id}/content", "PUT"): TokenScope.TEMPLATES_WRITE,
    (
        "/api/v1/templates/{template_id}/versions/{version_id}/content",
        "GET",
    ): TokenScope.TEMPLATES_READ,
    (
        "/api/v1/templates/{template_id}/versions/{version_id}/restore",
        "POST",
    ): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/templates/{template_id}/archive", "POST"): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/templates/{template_id}/preferred", "PUT"): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/template-preference", "DELETE"): TokenScope.TEMPLATES_WRITE,
    (
        "/api/v1/templates/{template_id}/system-fallback",
        "PUT",
    ): TokenScope.TEMPLATES_WRITE,
    ("/api/v1/citation-styles", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/citation-styles", "POST"): TokenScope.ADMIN,
    ("/api/v1/citation-styles/{template_id}", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/citation-styles/{template_id}", "PATCH"): TokenScope.ADMIN,
    ("/api/v1/citation-styles/{template_id}", "DELETE"): TokenScope.ADMIN,
    (
        "/api/v1/citation-styles/{template_id}/versions",
        "GET",
    ): TokenScope.TEMPLATES_READ,
    ("/api/v1/citation-styles/{template_id}/content", "GET"): TokenScope.TEMPLATES_READ,
    ("/api/v1/citation-styles/{template_id}/content", "PUT"): TokenScope.ADMIN,
    (
        "/api/v1/citation-styles/{template_id}/versions/{version_id}/content",
        "GET",
    ): TokenScope.TEMPLATES_READ,
    (
        "/api/v1/citation-styles/{template_id}/versions/{version_id}/restore",
        "POST",
    ): TokenScope.ADMIN,
    ("/api/v1/citation-styles/{template_id}/archive", "POST"): TokenScope.ADMIN,
    ("/api/v1/admin/users", "GET"): TokenScope.ADMIN,
    ("/api/v1/admin/users", "POST"): TokenScope.ADMIN,
    ("/api/v1/admin/users/{user_id}/active", "PATCH"): TokenScope.ADMIN,
    ("/api/v1/audit", "GET"): TokenScope.ADMIN,
    ("/api/v1/webhooks", "GET"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks", "POST"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks/{endpoint_id}", "GET"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks/{endpoint_id}", "PATCH"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks/{endpoint_id}", "DELETE"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks/{endpoint_id}/rotate-secret", "POST"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks/{endpoint_id}/test", "POST"): TokenScope.WEBHOOKS,
    ("/api/v1/webhooks/{endpoint_id}/deliveries", "GET"): TokenScope.WEBHOOKS,
    (
        "/api/v1/webhooks/{endpoint_id}/deliveries/{delivery_id}/redeliver",
        "POST",
    ): TokenScope.WEBHOOKS,
}

_BEARER_SCHEME = re.compile(r"(?:^|,)\s*bearer\b", re.IGNORECASE | re.ASCII)
_BEARER_VALUE = re.compile(
    r"[ \t]*bearer[ \t]+([^ \t]+)[ \t]*", re.IGNORECASE | re.ASCII
)


def token_principal(request: Request) -> Principal | None:
    return getattr(request.state, "api_token_principal", None)


def require_scope(principal: Principal, required: TokenScope | None) -> None:
    if required is not None and required not in principal.scopes:
        raise ApiTokenError(
            403, "API_TOKEN_SCOPE", "The API token lacks a required scope."
        )


def token_error_response(error: ApiTokenError) -> JSONResponse:
    headers = {"Cache-Control": "private, no-store"}
    if error.status == HTTPStatus.UNAUTHORIZED:
        headers["WWW-Authenticate"] = "Bearer"
    if error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    return JSONResponse(
        {"error": {"code": error.code, "message": str(error)}},
        status_code=error.status,
        headers=headers,
    )


class ApiTokenAuthentication:
    """Authenticate and authorize Bearer before routes can parse any body."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        routes: Sequence[BaseRoute],
        store: SqlApiTokens | None,
        cookie_name: str,
    ) -> None:
        self._app = app
        self._routes = routes
        self._store = store
        self._cookie_name = cookie_name

    def _route(self, scope: Scope) -> str | None:
        for route in self._routes:
            match, _ = route.matches(scope)
            if match == Match.FULL:
                return route.path_format if isinstance(route, APIRoute) else None
        return None

    async def _refusal_response(
        self,
        error: ApiTokenError,
        evidence: TokenRequestEvidence,
        identity: TokenIdentity | None,
    ) -> JSONResponse:
        if identity is None:
            log_event("api_token_refused", status_code=error.status)
        elif self._store is not None:
            try:
                await run_in_threadpool(
                    self._store.audit_request,
                    TokenAuditOperation.REFUSED,
                    replace(
                        evidence,
                        status=error.status,
                        rate_audit_id=error.rate_audit_id,
                    ),
                    identity,
                )
            except PersistenceError:
                return token_error_response(_persistence_error())
        return token_error_response(error)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request = Request(scope)
        authorization = request.headers.getlist("authorization")
        if not any(_BEARER_SCHEME.search(value) for value in authorization):
            await self._app(scope, receive, send)
            return
        route = self._route(scope)
        method = request.method
        operation = (route, method) if route is not None else None
        evidence = TokenRequestEvidence(
            getattr(request.state, CORRELATION_STATE_KEY),
            f"{method} {route}" if route is not None else None,
        )
        identity = None
        store = self._store
        try:
            if (
                len(authorization) != 1
                or any(
                    self._cookie_name in cookie_parser(value)
                    for value in request.headers.getlist("cookie")
                )
                or store is None
            ):
                raise invalid_token()
            bearer = _BEARER_VALUE.fullmatch(authorization[0])
            if bearer is None:
                raise invalid_token()
            principal = await run_in_threadpool(store.authenticate, bearer[1])
            identity = principal.token_identity()
            if (
                identity is None
                or operation is None
                or operation not in TOKEN_OPERATIONS
            ):
                raise invalid_token()
            required = TOKEN_OPERATIONS[operation]
            require_scope(principal, required)
            request.state.api_token_principal = principal
            request.state.api_token_scope = required
            is_admin = TokenScope.ADMIN in principal.scopes
            is_read = method in {"GET", "HEAD"}
            if not is_read or is_admin:
                audit = (
                    TokenAuditOperation.ADMIN_READ
                    if is_read
                    else TokenAuditOperation.MUTATION
                )
                await run_in_threadpool(store.audit_request, audit, evidence, identity)
        except ApiTokenError as error:
            response = await self._refusal_response(
                error,
                evidence,
                identity or error.token_identity,
            )
            await response(scope, receive, send)
            return
        except PersistenceError:
            await token_error_response(_persistence_error())(scope, receive, send)
            return

        async def audited_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status = message["status"]
                if status >= HTTPStatus.BAD_REQUEST:
                    await run_in_threadpool(
                        store.audit_request,
                        TokenAuditOperation.REFUSED,
                        replace(evidence, status=status),
                        identity,
                    )
                elif is_read and not is_admin:
                    log_event(
                        "api_token_read",
                        method=method,
                        status_code=status,
                        owner_id=str(identity.owner_id),
                        target_id=str(UUID(identity.token_id)),
                    )
            await send(message)

        await self._app(scope, receive, audited_send)


def _persistence_error() -> ApiTokenError:
    return ApiTokenError(503, "PERSISTENCE_UNAVAILABLE", "Persistence is unavailable.")
