"""Browser login and explicit account linking through OpenID Connect."""

import re
import secrets
from contextlib import suppress
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from markweave.auth.errors import AuthenticationError
from markweave.auth.models import User, normalize_username
from markweave.auth.oidc_models import OidcFlow, OidcLink, OidcLoginError
from markweave.auth.oidc_provider import CALLBACK_PATH
from markweave.auth.security import digest_token
from markweave.http.dependencies import HttpDependencies, first_cookie
from markweave.http.errors import error_responses
from markweave.http.responses import set_csrf_cookie, set_session_cookie
from markweave.public_base_path import (
    ROOT_OIDC_FLOW_COOKIE_NAME,
    cookie_path,
    oidc_flow_cookie_name,
)

FLOW_SECONDS = 300
MAX_AUTHORIZATION_CODE_LENGTH = 4096
FLOW_COOKIE = ROOT_OIDC_FLOW_COOKIE_NAME
FLOW_HANDLE = re.compile(r"[A-Za-z0-9_-]{43}")
BASE_PATH = "/api/v1/auth/oidc"
HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


class OidcAvailability(BaseModel):
    enabled: bool
    can_link: bool


class OidcAuthorization(BaseModel):
    authorization_url: str


def build_router(dependencies: HttpDependencies) -> APIRouter:  # noqa: PLR0915
    """Expose browser redirects while keeping flow material and tokens on the server."""
    router = APIRouter(tags=["authentication"])
    auth = dependencies.authentication
    runtime = dependencies.components.oidc
    flow_cookie = oidc_flow_cookie_name(dependencies.settings.public_base_path)
    flow_cookie_path = cookie_path(dependencies.settings.public_base_path)
    normalized_admin = normalize_username(dependencies.settings.initial_admin_username)

    def can_link(user: User) -> bool:
        return (
            user.last_sso_at is None
            and user.password_hash is not None
            and user.normalized_username != normalized_admin
        )

    @router.get(BASE_PATH)
    def oidc_availability(request: Request, response: Response) -> OidcAvailability:
        response.headers.update(HEADERS)
        if runtime is None:
            return OidcAvailability(enabled=False, can_link=False)
        token = dependencies.session_token(request)
        if token is not None:
            try:
                return OidcAvailability(
                    enabled=True, can_link=can_link(auth.authenticate(token))
                )
            except AuthenticationError:
                pass
        return OidcAvailability(enabled=True, can_link=False)

    def start_flow(link: OidcLink | None) -> tuple[str, str]:
        if runtime is None:
            raise HTTPException(404, "Single sign-on is unavailable.")
        provider, repository = runtime
        state = secrets.token_urlsafe(32)
        browser = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(32)
        now = auth.clock.now()
        repository.begin(
            state,
            browser,
            OidcFlow(nonce, verifier, now + timedelta(seconds=FLOW_SECONDS), link),
            now,
        )
        try:
            target = provider.authorization_url(
                state=state, nonce=nonce, verifier=verifier
            )
        except OidcLoginError:
            with suppress(OidcLoginError):
                repository.consume(state, browser)
            raise
        return target, browser

    def set_flow_cookie(response: Response, browser: str) -> None:
        response.headers.update(HEADERS)
        response.set_cookie(
            flow_cookie,
            browser,
            max_age=FLOW_SECONDS,
            secure=True,
            httponly=True,
            samesite="lax",
            path=flow_cookie_path,
        )

    @router.get(
        BASE_PATH + "/login",
        response_class=RedirectResponse,
        status_code=303,
        responses=error_responses(404),
    )
    def oidc_login() -> Response:
        try:
            target, browser = start_flow(None)
        except OidcLoginError:
            return RedirectResponse(
                "/login?sso=failed", status_code=303, headers=HEADERS
            )
        result = RedirectResponse(target, status_code=303)
        set_flow_cookie(result, browser)
        return result

    @router.post(
        BASE_PATH + "/link",
        responses=error_responses(401, 403, 404, 503),
    )
    def oidc_link(
        request: Request,
        response: Response,
        user: Annotated[User, Depends(dependencies.password_change_actor)],
    ) -> OidcAuthorization:
        token = dependencies.session_token(request)
        if token is None or user.password_change_required or not can_link(user):
            raise HTTPException(403, "This account cannot be linked.")
        try:
            target, browser = start_flow(
                OidcLink(user.id, user.auth_version, digest_token(token))
            )
        except OidcLoginError:
            raise HTTPException(503, "Single sign-on is unavailable.") from None
        set_flow_cookie(response, browser)
        return OidcAuthorization(authorization_url=target)

    @router.get(
        CALLBACK_PATH,
        response_class=RedirectResponse,
        status_code=303,
        responses=error_responses(404),
    )
    def oidc_callback(request: Request) -> Response:
        if runtime is None:
            raise HTTPException(404, "Single sign-on is unavailable.")
        provider, repository = runtime
        current_session = dependencies.session_token(request)
        result = RedirectResponse("/login?sso=failed", status_code=303, headers=HEADERS)
        result.delete_cookie(
            flow_cookie,
            path=flow_cookie_path,
            secure=True,
            httponly=True,
            samesite="lax",
        )
        query = request.query_params
        state = query.get("state", "")
        browser = first_cookie(request, flow_cookie) or ""
        try:
            if len(query.getlist("state")) != 1 or not (
                FLOW_HANDLE.fullmatch(state) and FLOW_HANDLE.fullmatch(browser)
            ):
                raise OidcLoginError
            flow = repository.consume(state, browser)
            if flow.link is not None:
                if current_session is None:
                    raise OidcLoginError
                actor = auth.authenticate(current_session)
                if OidcLink(
                    actor.id, actor.auth_version, digest_token(current_session)
                ) != flow.link or not can_link(actor):
                    raise OidcLoginError
                result.headers["Location"] = "/tokens?sso=failed"
            codes = query.getlist("code")
            if (
                len(codes) != 1
                or not codes[0]
                or len(codes[0]) > MAX_AUTHORIZATION_CODE_LENGTH
                or "error" in query
                or query.getlist("iss") not in ([], [provider.issuer])
            ):
                raise OidcLoginError
            user = provider.verify(
                code=codes[0],
                nonce=flow.nonce,
                verifier=flow.verifier,
                read_claim_version=repository.claim_version,
                reconcile=lambda identity: repository.reconcile(identity, flow.link),
            )
        except OidcLoginError, AuthenticationError:
            return result
        login = auth.issue_session(user)
        auth.logout(current_session)
        set_session_cookie(result, dependencies.settings, login.session_token)
        set_csrf_cookie(result, dependencies.settings, login.csrf_token)
        if user.password_change_required:
            result.headers["Location"] = "/change-password"
        else:
            result.headers["Location"] = "/tokens" if flow.link else "/convert"
        return result

    return router
