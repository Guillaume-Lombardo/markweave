"""Session-only token management and scoped identity discovery."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from markweave.auth.api_tokens import Principal, TokenScope
from markweave.auth.models import Role, User
from markweave.auth.service import AuthorizationService
from markweave.http.dependencies import HttpDependencies
from markweave.http.errors import error_responses
from markweave.persistence.api_tokens import SqlApiTokens
from markweave.persistence.errors import PersistenceError

TokenId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


class CreateApiTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    scopes: list[TokenScope] = Field(min_length=1, max_length=len(TokenScope))
    expires_in_days: int | None = Field(default=None, strict=True, ge=1, le=365)


class ApiTokenResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: UUID
    name: str
    scopes: tuple[TokenScope, ...]
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class CreatedApiTokenResponse(ApiTokenResponse):
    token: str = Field(repr=False)


class ApiTokenListResponse(BaseModel):
    enabled: bool
    maximum_lifetime_days: int
    tokens: list[ApiTokenResponse]


class ApiTokenPolicyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(strict=True)


class WhoAmIResponse(BaseModel):
    id: UUID
    username: str
    role: Role
    password_change_required: bool
    authentication: Literal["session", "token"]
    token_id: str | None
    scopes: list[TokenScope]


def build_router(dependencies: HttpDependencies) -> APIRouter:
    router = APIRouter(tags=["api tokens"])

    def store() -> SqlApiTokens:
        if dependencies.components.api_tokens is None:
            raise PersistenceError
        return dependencies.components.api_tokens

    def prevent_cache(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    private_response = [Depends(prevent_cache)]

    @router.get(
        "/api/v1/whoami",
        dependencies=private_response,
        responses=error_responses(401, 403, 429, 503),
    )
    def whoami(
        principal: Annotated[Principal, Depends(dependencies.principal)],
    ) -> WhoAmIResponse:
        return WhoAmIResponse(
            id=principal.user.id,
            username=principal.user.username,
            role=principal.user.role,
            password_change_required=principal.user.password_change_required,
            authentication="token" if principal.token_id else "session",
            token_id=principal.token_id,
            scopes=sorted(principal.scopes),
        )

    @router.get(
        "/api/v1/tokens",
        dependencies=private_response,
        responses=error_responses(401, 403, 422, 503),
    )
    def list_api_tokens(
        user: Annotated[User, Depends(dependencies.current_user)],
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> ApiTokenListResponse:
        tokens = store()
        return ApiTokenListResponse(
            enabled=tokens.enabled(),
            maximum_lifetime_days=tokens.maximum_lifetime_days,
            tokens=[
                ApiTokenResponse.model_validate(token)
                for token in tokens.list_owned(user, offset=offset, limit=limit)
            ],
        )

    @router.post(
        "/api/v1/tokens",
        status_code=201,
        dependencies=private_response,
        responses=error_responses(401, 403, 409, 422, 503),
    )
    def create_api_token(
        payload: CreateApiTokenRequest,
        user: Annotated[User, Depends(dependencies.mutation_actor)],
    ) -> CreatedApiTokenResponse:
        metadata, raw = store().create(
            user,
            payload.name,
            frozenset(payload.scopes),
            payload.expires_in_days,
        )
        return CreatedApiTokenResponse(
            **ApiTokenResponse.model_validate(metadata).model_dump(),
            token=raw,
        )

    @router.delete(
        "/api/v1/tokens",
        status_code=204,
        dependencies=private_response,
        responses=error_responses(401, 403, 503),
    )
    def revoke_all_api_tokens(
        user: Annotated[User, Depends(dependencies.mutation_actor)],
    ) -> None:
        store().revoke_all(user)

    @router.delete(
        "/api/v1/tokens/{token_id}",
        status_code=204,
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 422, 503),
    )
    def revoke_api_token(
        token_id: TokenId,
        user: Annotated[User, Depends(dependencies.mutation_actor)],
    ) -> None:
        store().revoke(user, token_id)

    @router.put(
        "/api/v1/admin/api-token-policy",
        dependencies=private_response,
        responses=error_responses(401, 403, 422, 503),
    )
    def set_api_token_policy(
        payload: ApiTokenPolicyResponse,
        user: Annotated[User, Depends(dependencies.mutation_actor)],
    ) -> ApiTokenPolicyResponse:
        AuthorizationService.require_admin(user)
        return ApiTokenPolicyResponse(
            enabled=store().set_enabled(user, payload.enabled)
        )

    return router
