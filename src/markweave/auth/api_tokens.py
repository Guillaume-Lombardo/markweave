"""Domain policy for scoped API credentials."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from markweave.auth.models import Role, User


class TokenScope(StrEnum):
    """Scopes issued by Markweave."""

    CONVERSIONS = "conversions"
    TEMPLATES_READ = "templates:read"
    TEMPLATES_WRITE = "templates:write"
    WEBHOOKS = "webhooks"
    ADMIN = "admin"


class TokenAuditOperation(StrEnum):
    CREATED = "api_token_create"
    REVOKED = "api_token_revoke"
    REVOKED_ALL = "api_token_revoke_all"
    POLICY_ENABLED = "api_token_policy_enable"
    POLICY_DISABLED = "api_token_policy_disable"
    REFUSED = "api_token_refused"
    MUTATION = "api_token_mutation"
    ADMIN_READ = "api_token_admin_read"


@dataclass(frozen=True, slots=True)
class ApiToken:
    id: str
    owner_id: UUID
    name: str
    scopes: tuple[TokenScope, ...]
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class TokenIdentity:
    """Public identifiers established by a matching credential digest."""

    token_id: str
    owner_id: UUID
    administrator: bool = False


@dataclass(frozen=True, slots=True)
class Principal:
    """A session or an authenticated API token with current effective rights."""

    user: User = field(repr=False)
    token_id: str | None = None
    scopes: frozenset[TokenScope] = frozenset()

    def token_identity(self) -> TokenIdentity | None:
        if self.token_id is None:
            return None
        return TokenIdentity(self.token_id, self.user.id, self.user.role is Role.ADMIN)

    @classmethod
    def from_token(cls, user: User, token: ApiToken) -> Principal:
        scopes = frozenset(token.scopes)
        if TokenScope.TEMPLATES_WRITE in scopes:
            scopes |= {TokenScope.TEMPLATES_READ}
        if user.role is not Role.ADMIN:
            scopes -= {TokenScope.ADMIN}
        if TokenScope.ADMIN not in scopes:
            user = replace(user, role=Role.USER)
        return cls(user, token.id, scopes)


def token_owner_eligible(user: User) -> bool:
    """Check current account state before issuing or accepting a token."""
    return user.active and not user.password_change_required


class ApiTokenError(Exception):
    """Safe HTTP failure raised by the token store or authorization boundary."""

    def __init__(
        self, status: int, code: str, message: str, *, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.token_identity: TokenIdentity | None = None
        self.rate_audit_id: UUID | None = None


def invalid_token(identity: TokenIdentity | None = None) -> ApiTokenError:
    error = ApiTokenError(401, "INVALID_API_TOKEN", "A valid API token is required.")
    error.token_identity = identity
    return error
