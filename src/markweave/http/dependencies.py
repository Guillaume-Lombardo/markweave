"""Per-application authentication, authorization, and runtime dependencies."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Header, Request
from starlette.requests import cookie_parser

from markweave.auth.api_tokens import Principal, invalid_token
from markweave.auth.errors import LOGIN_ORIGIN_INVALID
from markweave.auth.models import User
from markweave.auth.service import AuthenticationService
from markweave.config import Settings
from markweave.reversion_jobs.errors import ReversionServiceUnavailableError
from markweave.reversion_jobs.service import ReversionService
from markweave.templates.service import TemplateService

from .api_token_auth import require_scope, token_principal
from .components import AppComponents


def first_cookie(request: Request, name: str) -> str | None:
    """Return the first value the browser sent for a cookie name.

    Browsers list the cookie with the longest matching path first (RFC 6265
    section 5.4). ``request.cookies`` keeps the last duplicate instead, so a
    stale or foreign ``Path=/`` cookie would shadow the one scoped to the
    public path prefix.
    """
    for chunk in request.headers.get("cookie", "").split(";"):
        value = cookie_parser(chunk).get(name)
        if value is not None:
            return value
    return None


@dataclass(frozen=True, slots=True)
class HttpDependencies:
    """Request dependencies bound to one application composition."""

    settings: Settings
    components: AppComponents
    authentication: AuthenticationService
    public_origin: str | None

    def session_token(self, request: Request) -> str | None:
        return first_cookie(request, self.settings.session_cookie_name)

    def authenticated_user(self, request: Request) -> User:
        return self.authentication.authenticate(
            self.session_token(request), allow_password_change=True
        )

    def current_user(self, request: Request) -> User:
        return self.principal(request).user

    def principal(self, request: Request) -> Principal:
        return token_principal(request) or Principal(
            self.authentication.authenticate(self.session_token(request))
        )

    def enforce_login_origin(self, request: Request) -> None:
        if self.settings.insecure_evaluation_mode:
            return
        origin = request.headers.get("Origin")
        if origin is None:
            return
        # The base URL includes any public path prefix; an Origin never does.
        expected = (
            self.public_origin
            or f"{request.url.scheme}://{request.url.netloc}".casefold()
        )
        if origin.rstrip("/").casefold() != expected:
            raise LOGIN_ORIGIN_INVALID.new()

    def mutation_actor(
        self,
        request: Request,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> User:
        principal = token_principal(request)
        if principal is not None:
            return principal.user
        token = self.session_token(request)
        user = self.authentication.authenticate(token)
        self.authentication.validate_csrf(token, csrf_token)
        return user

    def recheck_mutation_actor(self, request: Request, csrf_token: str | None) -> User:
        principal = token_principal(request)
        if principal is None:
            return self.mutation_actor(request, csrf_token)
        return self.recheck_token_actor(request)

    def recheck_token_actor(self, request: Request) -> User:
        store = self.components.api_tokens
        if store is None:
            raise invalid_token()
        principal = store.authenticate(
            request.headers["authorization"].split()[1], recheck=True
        )
        require_scope(principal, request.state.api_token_scope)
        return principal.user

    def password_change_actor(
        self,
        request: Request,
        csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> User:
        token = self.session_token(request)
        user = self.authentication.authenticate(token, allow_password_change=True)
        self.authentication.validate_csrf(token, csrf_token)
        return user

    def template_runtime(self) -> TemplateService:
        if self.components.templates is None:
            raise RuntimeError("Template API runtime is not configured")
        return self.components.templates

    def reversion_runtime(self) -> ReversionService:
        if self.components.reversions is None:
            raise ReversionServiceUnavailableError
        return self.components.reversions
