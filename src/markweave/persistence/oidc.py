"""Atomic OIDC flow consumption and account reconciliation."""

from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from markweave.auth.models import (
    AuthenticationAuditContext,
    AuthenticationAuditOperation,
    Role,
    User,
)
from markweave.auth.oidc_models import (
    OidcFlow,
    OidcIdentity,
    OidcLink,
    OidcLoginError,
)
from markweave.auth.security import digest_token
from markweave.persistence.errors import PersistenceError
from markweave.persistence.schema import (
    ExternalIdentityRow,
    OidcFlowRow,
    SessionRow,
    UserRow,
)
from markweave.persistence.sql import (
    SqlUserRepository,
    _user,
    _utc,
    serialize_sqlite_write,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy import Engine

    from markweave.auth.ports import Clock


class SqlOidcRepository:
    """Persist short-lived flow material and stable external identities."""

    def __init__(self, engine: Engine, clock: Clock) -> None:
        self.engine = engine
        self.clock = clock

    @contextmanager
    def _transaction(self) -> Generator[Session]:
        try:
            with Session(self.engine) as database, database.begin():
                serialize_sqlite_write(database, self.engine)
                yield database
        except SQLAlchemyError:
            raise PersistenceError from None

    def begin(self, state: str, browser: str, flow: OidcFlow, now: datetime) -> None:
        with self._transaction() as database:
            database.execute(delete(OidcFlowRow).where(OidcFlowRow.expires_at <= now))
            database.add(
                OidcFlowRow(
                    state_digest=digest_token(state),
                    browser_digest=digest_token(browser),
                    nonce=flow.nonce,
                    verifier=flow.verifier,
                    expires_at=flow.expires_at,
                    link_user_id=str(flow.link.user_id) if flow.link else None,
                    link_auth_version=flow.link.auth_version if flow.link else None,
                    link_session_digest=flow.link.session_digest if flow.link else None,
                )
            )

    def consume(self, state: str, browser: str) -> OidcFlow:
        with self._transaction() as database:
            row = database.scalar(
                select(OidcFlowRow)
                .where(
                    OidcFlowRow.state_digest == digest_token(state),
                    OidcFlowRow.browser_digest == digest_token(browser),
                )
                .with_for_update()
            )
            if row is None:
                raise OidcLoginError
            now = self.clock.now()
            database.delete(row)
            expires_at = _utc(row.expires_at)
            link = (
                OidcLink(
                    UUID(row.link_user_id),
                    row.link_auth_version,
                    row.link_session_digest,
                )
                if row.link_user_id is not None
                and row.link_auth_version is not None
                and row.link_session_digest is not None
                else None
            )
            flow = OidcFlow(row.nonce, row.verifier, expires_at, link)
        if expires_at <= now:
            raise OidcLoginError
        return flow

    def claim_version(self, issuer: str, subject: str) -> int:
        """Snapshot the verified subject before requesting UserInfo."""
        try:
            with Session(self.engine) as database:
                return (
                    database.scalar(
                        select(ExternalIdentityRow.claim_version).where(
                            ExternalIdentityRow.issuer == issuer,
                            ExternalIdentityRow.subject == subject,
                        )
                    )
                    or 0
                )
        except SQLAlchemyError:
            raise PersistenceError from None

    def reconcile(self, identity: OidcIdentity, link: OidcLink | None) -> User:
        with self._transaction() as database:
            if self.engine.dialect.name == "postgresql":
                # Serialize first provisioning for a subject before an identity row exists.
                database.execute(
                    text(
                        "SELECT pg_advisory_xact_lock(1296914259, hashtext(:identity))"
                    ),
                    {"identity": f"{identity.issuer} {identity.subject}"},
                )
            external = database.get(
                ExternalIdentityRow, (identity.issuer, identity.subject)
            )
            current_version = external.claim_version if external is not None else 0
            if (
                identity.userinfo_version is not None
                and identity.userinfo_version != current_version
            ):
                raise OidcLoginError
            if link is not None:
                if not identity.admitted:
                    raise OidcLoginError
                return self._link(database, identity, link, external)
            if external is None:
                if not identity.admitted:
                    raise OidcLoginError
                return self._provision(database, identity, self.clock.now())

            row = self._locked_user(database, external.user_id)
            if identity.issued_at < external.last_issued_at or (
                identity.issued_at == external.last_issued_at
                and (
                    (not external.last_admitted and identity.admitted)
                    or (row.role == Role.USER.value and identity.role is Role.ADMIN)
                )
            ):
                # When claims share a timestamp, keep the more restrictive decision.
                raise OidcLoginError
            external.last_issued_at = identity.issued_at
            external.last_admitted = identity.admitted
            external.claim_version += 1
            operation = None
            if row.role != identity.role.value:
                row.role = identity.role.value
                # Both upgrades and downgrades invalidate previously issued sessions.
                row.auth_version += 1
                operation = AuthenticationAuditOperation.OIDC_ROLE_CHANGE
            now = self.clock.now()
            if identity.admitted:
                row.last_sso_at = now
            user = self._finish(database, row, operation, now)
        if not identity.admitted:
            raise OidcLoginError
        return user

    @staticmethod
    def _locked_user(database: Session, user_id: str) -> UserRow:
        row = database.scalar(
            select(UserRow).where(UserRow.id == user_id).with_for_update()
        )
        if row is None or not row.active:
            raise OidcLoginError
        return row

    def _link(
        self,
        database: Session,
        identity: OidcIdentity,
        link: OidcLink,
        external: ExternalIdentityRow | None,
    ) -> User:
        row = self._locked_user(database, str(link.user_id))
        if (
            external is not None
            or row.last_sso_at is not None
            or row.auth_version != link.auth_version
            or row.password_hash is None
            or row.password_change_required
        ):
            raise OidcLoginError
        session = database.scalar(
            select(SessionRow)
            .where(SessionRow.token_digest == link.session_digest)
            .with_for_update()
        )
        now = self.clock.now()
        if (
            session is None
            or session.user_id != row.id
            or session.auth_version != row.auth_version
            or min(_utc(session.idle_expires_at), _utc(session.absolute_expires_at))
            <= now
        ):
            raise OidcLoginError
        row.role = identity.role.value
        row.password_hash = None
        row.auth_version += 1
        row.last_sso_at = now
        database.add(
            ExternalIdentityRow(
                issuer=identity.issuer,
                subject=identity.subject,
                user_id=row.id,
                last_issued_at=identity.issued_at,
                last_admitted=True,
                claim_version=1,
            )
        )
        return self._finish(database, row, AuthenticationAuditOperation.OIDC_LINK, now)

    def _provision(
        self, database: Session, identity: OidcIdentity, now: datetime
    ) -> User:
        user_id = uuid4()
        username = f"oidc-{user_id.hex}"
        row = UserRow(
            id=str(user_id),
            username=username,
            normalized_username=username,
            role=identity.role.value,
            active=True,
            auth_version=0,
            password_change_required=False,
            last_sso_at=now,
        )
        database.add(row)
        database.flush()
        database.add(
            ExternalIdentityRow(
                issuer=identity.issuer,
                subject=identity.subject,
                user_id=row.id,
                last_issued_at=identity.issued_at,
                last_admitted=True,
                claim_version=1,
            )
        )
        return self._finish(
            database, row, AuthenticationAuditOperation.OIDC_CREATE, now
        )

    @staticmethod
    def _finish(
        database: Session,
        row: UserRow,
        operation: AuthenticationAuditOperation | None,
        now: datetime,
    ) -> User:
        user = _user(row)
        if operation is not None:
            database.add(
                SqlUserRepository._audit_row(
                    user, AuthenticationAuditContext(uuid4(), user.id, operation, now)
                )
            )
        return user
