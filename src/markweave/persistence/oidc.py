"""Atomic OIDC flow consumption and account reconciliation."""

from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from markweave.auth.models import (
    SYSTEM_ACTOR_ID,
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
    OidcUserInfoConflict,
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
from markweave.persistence.token_audit import revoke_user_api_tokens

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy import Engine

    from markweave.auth.ports import Clock


OIDC_FLOW_CAPACITY = 65_536
OIDC_FLOW_LOCK = 720_115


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
            if self.engine.dialect.name == "postgresql":
                database.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_id)"),
                    {"lock_id": OIDC_FLOW_LOCK},
                )
            database.execute(delete(OidcFlowRow).where(OidcFlowRow.expires_at <= now))
            count = database.execute(
                select(func.count()).select_from(OidcFlowRow)
            ).scalar_one()
            excess = count - OIDC_FLOW_CAPACITY + 1
            if excess > 0:
                oldest = (
                    select(OidcFlowRow.state_digest)
                    .order_by(OidcFlowRow.expires_at, OidcFlowRow.state_digest)
                    .limit(excess)
                )
                database.execute(
                    delete(OidcFlowRow).where(OidcFlowRow.state_digest.in_(oldest)),
                    execution_options={"synchronize_session": False},
                )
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
            subject = self._lock_subject(database, identity)
            row = (
                self._locked_user(database, subject.user_id)
                if subject.user_id
                else None
            )
            if row is not None and not row.active:
                # A verified callback must preserve the local refusal even if its claims are stale.
                self._record_decision(
                    subject, identity.issued_at, Role.USER, admitted=False
                )
                result: User | OidcLoginError = OidcLoginError()
            else:
                result = self._reconcile_locked(database, subject, row, identity, link)
        if isinstance(result, OidcLoginError):
            raise result
        return result

    def _lock_subject(
        self, database: Session, identity: OidcIdentity
    ) -> ExternalIdentityRow:
        if self.engine.dialect.name == "postgresql":
            # The primary key guarantees one subject. The advisory lock also
            # serializes the first write, when there is no row to lock yet.
            database.execute(
                text("SELECT pg_advisory_xact_lock(1296914259, hashtext(:identity))"),
                {"identity": f"{identity.issuer} {identity.subject}"},
            )
        subject = database.get(ExternalIdentityRow, (identity.issuer, identity.subject))
        if subject is None:
            subject = ExternalIdentityRow(
                issuer=identity.issuer,
                subject=identity.subject,
                last_issued_at=0,
                last_admitted=True,
                last_role=Role.USER.value,
                claim_version=0,
            )
            database.add(subject)
        return subject

    def _reconcile_locked(
        self,
        database: Session,
        subject: ExternalIdentityRow,
        row: UserRow | None,
        identity: OidcIdentity,
        link: OidcLink | None,
    ) -> User | OidcLoginError:
        conflict = (
            identity.userinfo_version is not None
            and identity.userinfo_version != subject.claim_version
        )
        stale = identity.issued_at < subject.last_issued_at
        if stale and identity.userinfo_version is None:
            return OidcLoginError()
        same_timestamp = (
            subject.claim_version > 0 and identity.issued_at == subject.last_issued_at
        )
        superseded = same_timestamp and (
            (not subject.last_admitted and identity.admitted)
            or (subject.last_role == Role.USER.value and identity.role is Role.ADMIN)
        )
        now = self.clock.now()
        if conflict or stale or superseded or not identity.admitted:
            # A restriction must survive the transaction even when the caller
            # has to retry or the callback may not create a session.
            if not identity.admitted or (
                identity.role is Role.USER
                and (
                    conflict
                    or subject.last_role == Role.ADMIN.value
                    or (row is not None and row.role == Role.ADMIN.value)
                )
            ):
                was_admitted = subject.last_admitted
                self._record_decision(
                    subject,
                    identity.issued_at,
                    Role.USER,
                    admitted=subject.last_admitted and identity.admitted,
                )
                if row is not None:
                    if not identity.admitted and was_admitted:
                        self._revoke_admission(database, row, now)
                    else:
                        self._apply_role(database, row, Role.USER, now)
            if conflict:
                return OidcUserInfoConflict(
                    claim_version=subject.claim_version,
                    role_ceiling=Role(subject.last_role),
                    admitted=subject.last_admitted,
                )
            return OidcLoginError()

        self._record_decision(subject, identity.issued_at, identity.role, admitted=True)
        if link is not None:
            if row is not None:
                raise OidcLoginError
            result = self._link(database, identity, link)
            subject.user_id = str(result.id)
            return result
        if row is None:
            result = self._provision(database, identity, now)
            subject.user_id = str(result.id)
            return result
        row.last_sso_at = now
        return self._apply_role(database, row, identity.role, now)

    @staticmethod
    def _record_decision(
        subject: ExternalIdentityRow, issued_at: int, role: Role, *, admitted: bool
    ) -> None:
        subject.last_issued_at = max(subject.last_issued_at, issued_at)
        subject.last_admitted = admitted
        subject.last_role = role.value
        subject.claim_version += 1

    def _apply_role(
        self, database: Session, row: UserRow, role: Role, now: datetime
    ) -> User:
        operation = None
        if row.role != role.value:
            row.role = role.value
            row.auth_version += 1
            operation = AuthenticationAuditOperation.OIDC_ROLE_CHANGE
        return self._finish(database, row, operation, now)

    def _revoke_admission(self, database: Session, row: UserRow, now: datetime) -> None:
        if row.role == Role.USER.value:
            row.auth_version += 1
        self._apply_role(database, row, Role.USER, now)
        revoke_user_api_tokens(database, row.id, str(SYSTEM_ACTOR_ID), now, admin=True)
        database.add(
            SqlUserRepository._audit_row(
                _user(row),
                AuthenticationAuditContext(
                    uuid4(),
                    SYSTEM_ACTOR_ID,
                    AuthenticationAuditOperation.OIDC_ADMISSION_REVOKED,
                    now,
                ),
            )
        )

    @staticmethod
    def _locked_user(database: Session, user_id: str) -> UserRow:
        row = database.scalar(
            select(UserRow).where(UserRow.id == user_id).with_for_update()
        )
        if row is None:
            raise PersistenceError
        return row

    def _link(
        self,
        database: Session,
        identity: OidcIdentity,
        link: OidcLink,
    ) -> User:
        row = self._locked_user(database, str(link.user_id))
        if (
            not row.active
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
