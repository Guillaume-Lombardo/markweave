"""Data exchanged between the OIDC provider and account persistence."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from markweave.auth.models import Role


class OidcLoginError(Exception):
    """The authorization request or verified account cannot be accepted."""


class OidcUserInfoConflict(OidcLoginError):
    """The provider must refresh its mutable claims before attempting login."""

    def __init__(
        self, *, claim_version: int, role_ceiling: Role, admitted: bool
    ) -> None:
        super().__init__()
        self.claim_version = claim_version
        self.role_ceiling = role_ceiling
        self.admitted = admitted


@dataclass(frozen=True, slots=True)
class OidcLink:
    user_id: UUID
    auth_version: int
    session_digest: str


@dataclass(frozen=True, slots=True)
class OidcFlow:
    nonce: str
    verifier: str
    expires_at: datetime
    link: OidcLink | None


@dataclass(frozen=True, slots=True)
class OidcIdentity:
    issuer: str
    subject: str
    role: Role
    issued_at: int
    admitted: bool = True
    userinfo_version: int | None = None
