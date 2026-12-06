"""Shared transactional API credential store for both storage profiles."""

from __future__ import annotations

import hashlib
import secrets
from contextlib import contextmanager
from datetime import timedelta
from math import ceil
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from markweave.api_token_format import API_TOKEN_RE
from markweave.auth.api_tokens import (
    ApiToken,
    ApiTokenError,
    Principal,
    TokenAuditOperation,
    TokenScope,
    invalid_token,
    token_owner_eligible,
)
from markweave.auth.errors import AUTHENTICATION_REQUIRED, FORBIDDEN
from markweave.auth.models import Role
from markweave.persistence.errors import PersistenceError
from markweave.persistence.schema import ApiTokenPolicyRow, ApiTokenRow, UserRow
from markweave.persistence.sql import _user, _utc, serialize_sqlite_write
from markweave.persistence.token_audit import (
    SYSTEM_ID,
    TokenRequestEvidence,
    add_token_audit,
    revoke_user_api_tokens,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from datetime import datetime

    from sqlalchemy import Engine

    from markweave.auth.models import User
    from markweave.auth.ports import Clock
    from markweave.config import Settings

ACTIVE_TOKEN_LIMIT = 25
DEFAULT_LIFETIME_DAYS = 90
ADMIN_LIFETIME_DAYS = 90
RATE_WINDOW = timedelta(minutes=1)
LAST_USED_INTERVAL = timedelta(minutes=5)
DUMMY_DIGEST = bytes(32)


class SqlApiTokens:
    """Use account row locks for issuance, revocation and rate-limit accounting."""

    def __init__(self, engine: Engine, settings: Settings, clock: Clock) -> None:
        self._engine = engine
        self._settings = settings
        self._clock = clock

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Generator[Session]:
        try:
            with Session(self._engine) as database, database.begin():
                if write:
                    serialize_sqlite_write(database, self._engine)
                yield database
        except SQLAlchemyError:
            raise PersistenceError from None

    @staticmethod
    def _lock_owner(database: Session, owner_id: str) -> UserRow | None:
        return database.scalar(
            select(UserRow).where(UserRow.id == owner_id).with_for_update()
        )

    @staticmethod
    def _policy(database: Session) -> ApiTokenPolicyRow:
        policy = database.get(ApiTokenPolicyRow, 1)
        if policy is None:
            raise PersistenceError
        return policy

    def _enabled(self, database: Session) -> bool:
        return self._settings.api_tokens_enabled and self._policy(database).enabled

    def enabled(self) -> bool:
        with self._transaction(write=False) as database:
            return self._enabled(database)

    def set_enabled(self, actor: User, enabled: bool) -> bool:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            if actor.role is not Role.ADMIN:
                raise FORBIDDEN.new()
            policy = database.scalar(
                select(ApiTokenPolicyRow)
                .where(ApiTokenPolicyRow.id == 1)
                .with_for_update()
            )
            if policy is None:
                raise PersistenceError
            if policy.enabled != enabled:
                policy.enabled = enabled
                add_token_audit(
                    database,
                    TokenAuditOperation.POLICY_ENABLED
                    if enabled
                    else TokenAuditOperation.POLICY_DISABLED,
                    self._clock.now(),
                    actor_id=str(actor.id),
                    target_id=str(actor.id),
                    admin=True,
                )
            return self._settings.api_tokens_enabled and enabled

    @property
    def maximum_lifetime_days(self) -> int:
        return self._settings.api_token_max_lifetime_days

    @staticmethod
    def _assert_current_actor(database: Session, actor: User) -> None:
        owner = SqlApiTokens._lock_owner(database, str(actor.id))
        if (
            owner is None
            or not token_owner_eligible(_user(owner))
            or owner.auth_version != actor.auth_version
            or owner.role != actor.role.value
        ):
            raise AUTHENTICATION_REQUIRED.new()

    def create(
        self, actor: User, name: str, scopes: frozenset[TokenScope], days: int | None
    ) -> tuple[ApiToken, str]:
        limit = self.maximum_lifetime_days
        if TokenScope.ADMIN in scopes:
            if actor.role is not Role.ADMIN:
                raise FORBIDDEN.new()
            limit = min(limit, ADMIN_LIFETIME_DAYS)
        lifetime = min(limit, DEFAULT_LIFETIME_DAYS) if days is None else days
        if not 1 <= lifetime <= limit:
            raise ApiTokenError(
                422, "API_TOKEN_LIFETIME", "Token lifetime exceeds the allowed range."
            )

        token_id = uuid4().hex
        secret = secrets.token_urlsafe(32)
        owner_id = str(actor.id)
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            if not self._enabled(database):
                raise ApiTokenError(
                    403, "API_TOKENS_DISABLED", "API tokens are disabled."
                )
            now = self._clock.now()
            count = database.scalar(
                select(func.count())
                .select_from(ApiTokenRow)
                .where(
                    ApiTokenRow.owner_id == owner_id,
                    ApiTokenRow.revoked_at.is_(None),
                    ApiTokenRow.expires_at > now,
                )
            )
            if count is not None and count >= ACTIVE_TOKEN_LIMIT:
                raise ApiTokenError(
                    409, "API_TOKEN_LIMIT", "The active token limit has been reached."
                )
            row = ApiTokenRow(
                id=token_id,
                owner_id=owner_id,
                name=name,
                scopes=" ".join(sorted(scopes)),
                secret_digest=_digest(secret),
                created_at=now,
                expires_at=now + timedelta(days=lifetime),
            )
            database.add(row)
            add_token_audit(
                database,
                TokenAuditOperation.CREATED,
                now,
                actor_id=owner_id,
                owner_id=owner_id,
                target_id=token_id,
                admin=TokenScope.ADMIN in scopes,
            )
            return _token(row), f"mwk_{token_id}_{secret}"

    def list_owned(self, actor: User, *, offset: int, limit: int) -> list[ApiToken]:
        with self._transaction(write=False) as database:
            rows = database.scalars(
                select(ApiTokenRow)
                .where(ApiTokenRow.owner_id == str(actor.id))
                .order_by(ApiTokenRow.created_at.desc(), ApiTokenRow.id.desc())
                .offset(offset)
                .limit(limit)
            )
            return [_token(row) for row in rows]

    def revoke(self, actor: User, token_id: str) -> None:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            row = database.scalar(
                select(ApiTokenRow).where(ApiTokenRow.id == token_id).with_for_update()
            )
            if row is None or (
                row.owner_id != str(actor.id) and actor.role is not Role.ADMIN
            ):
                raise ApiTokenError(404, "API_TOKEN_NOT_FOUND", "API token not found.")
            if row.revoked_at is None:
                now = self._clock.now()
                row.revoked_at = now
                add_token_audit(
                    database,
                    TokenAuditOperation.REVOKED,
                    now,
                    actor_id=str(actor.id),
                    owner_id=row.owner_id,
                    target_id=row.id,
                    admin=row.owner_id != str(actor.id),
                )

    def revoke_all(self, actor: User) -> None:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            identifier = str(actor.id)
            revoke_user_api_tokens(
                database,
                identifier,
                identifier,
                self._clock.now(),
                admin=False,
                record_empty=True,
            )

    def authenticate(self, credential: str, *, recheck: bool = False) -> Principal:
        match = API_TOKEN_RE.fullmatch(credential)
        if match is None:
            raise invalid_token()
        token_id, secret = match.groups()
        with self._transaction(write=False) as database:
            lookup = database.execute(
                select(ApiTokenRow.owner_id, ApiTokenRow.secret_digest).where(
                    ApiTokenRow.id == token_id
                )
            ).one_or_none()
            digest = lookup.secret_digest if lookup is not None else DUMMY_DIGEST
            if not secrets.compare_digest(_digest(secret), digest) or lookup is None:
                raise invalid_token()
            owner_id = str(lookup.owner_id)
        with self._transaction(write=not recheck) as database:
            owner_row = (
                database.get(UserRow, owner_id)
                if recheck
                else self._lock_owner(database, owner_id)
            )
            row = database.get(ApiTokenRow, token_id)
            if row is None or owner_row is None or row.owner_id != owner_id:
                raise invalid_token()
            owner = _user(owner_row)
            now = self._clock.now()
            if (
                row.revoked_at is not None
                or _utc(row.expires_at) <= now
                or not token_owner_eligible(owner)
                or not self._enabled(database)
            ):
                raise invalid_token()
            principal = Principal.from_token(owner, _token(row))
            if not recheck:
                try:
                    self._record_use(row, now)
                except ApiTokenError as error:
                    error.principal = principal
                    raise
            return principal

    def _record_use(self, row: ApiTokenRow, now: datetime) -> None:
        started = row.window_started_at
        if started is None or _utc(started) + RATE_WINDOW <= now:
            row.window_started_at = now
            row.window_requests = 0
        elif row.window_requests >= self._settings.api_token_requests_per_minute:
            wait = ceil((_utc(started) + RATE_WINDOW - now).total_seconds())
            raise ApiTokenError(
                429,
                "API_TOKEN_RATE_LIMIT",
                "The API token rate limit has been reached.",
                retry_after=max(1, wait),
            )
        row.window_requests += 1
        if (
            row.last_used_at is None
            or _utc(row.last_used_at) + LAST_USED_INTERVAL <= now
        ):
            row.last_used_at = now

    def audit_request(
        self,
        operation: TokenAuditOperation,
        evidence: TokenRequestEvidence,
        principal: Principal | None,
    ) -> None:
        owner = str(principal.user.id) if principal else SYSTEM_ID
        with self._transaction() as database:
            add_token_audit(
                database,
                operation,
                self._clock.now(),
                actor_id=owner,
                owner_id=owner,
                target_id=(principal.token_id if principal else None) or SYSTEM_ID,
                admin=principal is not None and principal.user.role is Role.ADMIN,
                evidence=evidence,
            )


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("ascii")).digest()


def _token(row: ApiTokenRow) -> ApiToken:
    return ApiToken(
        id=row.id,
        owner_id=UUID(row.owner_id),
        name=row.name,
        scopes=tuple(TokenScope(value) for value in row.scopes.split()),
        created_at=_utc(row.created_at),
        expires_at=_utc(row.expires_at),
        last_used_at=_utc(row.last_used_at) if row.last_used_at is not None else None,
        revoked_at=_utc(row.revoked_at) if row.revoked_at is not None else None,
    )
