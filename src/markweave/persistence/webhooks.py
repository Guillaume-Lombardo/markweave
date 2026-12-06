"""Shared transactional webhook endpoint store and outbox for both profiles.

Endpoint URLs and signing secrets are sealed with the webhook cipher. Deliveries
are leased with ``FOR UPDATE SKIP LOCKED`` on PostgreSQL and under the serialized
SQLite writer otherwise; outcomes are fenced by the lease token, so a delivery an
expired lease lost is never recorded twice.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from markweave.auth.api_tokens import token_owner_eligible
from markweave.auth.errors import AUTHENTICATION_REQUIRED
from markweave.egress.secrets import SecretError
from markweave.persistence.errors import PersistenceError
from markweave.persistence.schema import (
    UserRow,
    WebhookAuditRow,
    WebhookDeliveryRow,
    WebhookEndpointRow,
)
from markweave.persistence.sql import _user, _utc, serialize_sqlite_write
from markweave.persistence.webhook_outbox import add_delivery
from markweave.webhooks.delivery import AttemptOutcome, DeliveryError
from markweave.webhooks.destinations import WebhookUrlError
from markweave.webhooks.events import ping_event
from markweave.webhooks.models import (
    AUTO_DISABLE_AFTER,
    FAILURE_WINDOW_GAP,
    MAX_ATTEMPTS,
    MAX_MANUAL_BACKLOG,
    MAX_PENDING_AGE,
    RETRY_DELAYS,
    SECRET_ROTATION_OVERLAP,
    TERMINAL_DELIVERY_STATES,
    ClaimedDelivery,
    DeliveryState,
    DisabledReason,
    RecordedOutcome,
    WebhookAuditOperation,
    WebhookDelivery,
    WebhookEndpoint,
    WebhookError,
    endpoint_not_found,
)
from markweave.webhooks.secrets import (
    PREVIOUS_SECRET_FIELD,
    SECRET_FIELD,
    URL_FIELD,
)
from markweave.webhooks.signing import generate_secret

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy import Engine

    from markweave.auth.models import User
    from markweave.auth.ports import Clock
    from markweave.egress.secrets import ScopedSecretCipher
    from markweave.webhooks.destinations import WebhookDestinationPolicy

SYSTEM_ID = "00000000-0000-0000-0000-000000000000"
# Ranked candidates read per free slot, so skipped ones can be replaced.
_CLAIM_CANDIDATES_PER_SLOT = 4


class SqlWebhookStore:
    """Owner-only endpoint management and leased outbox delivery state."""

    def __init__(
        self,
        engine: Engine,
        cipher: ScopedSecretCipher,
        policy: WebhookDestinationPolicy,
        clock: Clock,
        *,
        max_endpoints_per_user: int,
    ) -> None:
        if engine.dialect.name not in {"sqlite", "postgresql"}:
            raise ValueError("Webhook store requires SQLite or PostgreSQL")
        self._engine = engine
        self._cipher = cipher
        self._policy = policy
        self._clock = clock
        self._max_endpoints = max_endpoints_per_user

    @property
    def policy(self) -> WebhookDestinationPolicy:
        return self._policy

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Generator[Session]:
        try:
            with Session(self._engine) as database, database.begin():
                if write:
                    serialize_sqlite_write(database, self._engine)
                yield database
        except SQLAlchemyError:
            raise PersistenceError from None

    # Endpoint management -------------------------------------------------

    @staticmethod
    def _assert_current_actor(database: Session, actor: User) -> None:
        owner = database.scalar(
            select(UserRow).where(UserRow.id == str(actor.id)).with_for_update()
        )
        if (
            owner is None
            or not token_owner_eligible(_user(owner))
            or owner.auth_version != actor.auth_version
        ):
            raise AUTHENTICATION_REQUIRED.new()

    @staticmethod
    def _owned(database: Session, actor: User, endpoint_id: UUID) -> WebhookEndpointRow:
        row = database.scalar(
            select(WebhookEndpointRow)
            .where(
                WebhookEndpointRow.id == str(endpoint_id),
                WebhookEndpointRow.owner_id == str(actor.id),
            )
            .with_for_update()
        )
        if row is None:
            raise endpoint_not_found()
        return row

    def _destination(self, row: WebhookEndpointRow) -> str:
        try:
            raw = self._cipher.open(UUID(row.id), URL_FIELD, row.url_ciphertext)
            return self._policy.parse(raw.decode("ascii")).origin()
        except SecretError, WebhookUrlError, UnicodeDecodeError:
            return "unavailable"

    def _endpoint(self, row: WebhookEndpointRow) -> WebhookEndpoint:
        return WebhookEndpoint(
            id=UUID(row.id),
            owner_id=UUID(row.owner_id),
            destination=self._destination(row),
            enabled=row.enabled,
            disabled_reason=DisabledReason(row.disabled_reason)
            if row.disabled_reason is not None
            else None,
            failing_since=_optional_utc(row.failing_since),
            previous_secret_expires_at=_optional_utc(row.previous_secret_expires_at),
            secret_generation=row.secret_generation,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
        )

    def create(self, actor: User, url: str) -> tuple[WebhookEndpoint, str]:
        parsed = self._policy.parse(url)
        endpoint_id = uuid4()
        secret = generate_secret()
        url_ciphertext = self._cipher.seal(
            endpoint_id, URL_FIELD, str(parsed).encode("ascii")
        )
        secret_ciphertext = self._cipher.seal(
            endpoint_id, SECRET_FIELD, secret.encode("ascii")
        )
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            count = database.scalar(
                select(func.count())
                .select_from(WebhookEndpointRow)
                .where(WebhookEndpointRow.owner_id == str(actor.id))
            )
            if count is not None and count >= self._max_endpoints:
                raise WebhookError(
                    409, "WEBHOOK_LIMIT", "The webhook endpoint limit has been reached."
                )
            now = self._clock.now()
            row = WebhookEndpointRow(
                id=str(endpoint_id),
                owner_id=str(actor.id),
                url_ciphertext=url_ciphertext,
                secret_ciphertext=secret_ciphertext,
                previous_secret_ciphertext=None,
                previous_secret_expires_at=None,
                secret_generation=1,
                enabled=True,
                disabled_reason=None,
                failing_since=None,
                last_failed_at=None,
                last_attempt_at=None,
                created_at=now,
                updated_at=now,
            )
            database.add(row)
            _audit(database, WebhookAuditOperation.CREATED, now, actor, row)
            return self._endpoint(row), secret

    def list_owned(
        self, actor: User, *, offset: int, limit: int
    ) -> list[WebhookEndpoint]:
        with self._transaction(write=False) as database:
            rows = database.scalars(
                select(WebhookEndpointRow)
                .where(WebhookEndpointRow.owner_id == str(actor.id))
                .order_by(
                    WebhookEndpointRow.created_at.desc(), WebhookEndpointRow.id.desc()
                )
                .offset(offset)
                .limit(limit)
            )
            return [self._endpoint(row) for row in rows]

    def get(self, actor: User, endpoint_id: UUID) -> WebhookEndpoint:
        with self._transaction(write=False) as database:
            row = database.scalar(
                select(WebhookEndpointRow).where(
                    WebhookEndpointRow.id == str(endpoint_id),
                    WebhookEndpointRow.owner_id == str(actor.id),
                )
            )
            if row is None:
                raise endpoint_not_found()
            return self._endpoint(row)

    def set_enabled(
        self, actor: User, endpoint_id: UUID, enabled: bool
    ) -> WebhookEndpoint:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            row = self._owned(database, actor, endpoint_id)
            if row.enabled != enabled:
                now = self._clock.now()
                row.enabled = enabled
                row.disabled_reason = None if enabled else DisabledReason.OWNER.value
                row.failing_since = row.last_failed_at = None
                row.updated_at = now
                _audit(
                    database,
                    WebhookAuditOperation.ENABLED
                    if enabled
                    else WebhookAuditOperation.DISABLED,
                    now,
                    actor,
                    row,
                )
            return self._endpoint(row)

    def delete(self, actor: User, endpoint_id: UUID) -> None:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            row = self._owned(database, actor, endpoint_id)
            _audit(
                database, WebhookAuditOperation.DELETED, self._clock.now(), actor, row
            )
            database.execute(
                delete(WebhookDeliveryRow).where(
                    WebhookDeliveryRow.endpoint_id == row.id
                )
            )
            database.delete(row)

    def rotate_secret(
        self, actor: User, endpoint_id: UUID
    ) -> tuple[WebhookEndpoint, str]:
        secret = generate_secret()
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            row = self._owned(database, actor, endpoint_id)
            now = self._clock.now()
            if (
                row.previous_secret_expires_at is not None
                and _utc(row.previous_secret_expires_at) > now
            ):
                # A second rotation would drop the secret receivers may still use.
                raise WebhookError(
                    409,
                    "WEBHOOK_ROTATION_IN_PROGRESS",
                    "The previous secret is still valid; rotate again after it expires.",
                )
            identifier = UUID(row.id)
            try:
                current = self._cipher.open(
                    identifier, SECRET_FIELD, row.secret_ciphertext
                )
            except SecretError:
                raise _endpoint_unavailable() from None
            row.previous_secret_ciphertext = self._cipher.seal(
                identifier, PREVIOUS_SECRET_FIELD, current
            )
            row.previous_secret_expires_at = now + SECRET_ROTATION_OVERLAP
            row.secret_ciphertext = self._cipher.seal(
                identifier, SECRET_FIELD, secret.encode("ascii")
            )
            row.secret_generation += 1
            row.updated_at = now
            _audit(database, WebhookAuditOperation.SECRET_ROTATED, now, actor, row)
            return self._endpoint(row), secret

    def ping(self, actor: User, endpoint_id: UUID) -> WebhookDelivery:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            row = self._owned(database, actor, endpoint_id)
            _require_enabled(row)
            _require_backlog_room(database, row)
            now = self._clock.now()
            delivery = add_delivery(
                database, row.id, row.owner_id, ping_event(now), now
            )
            _audit(database, WebhookAuditOperation.TESTED, now, actor, row)
            database.flush()
            return _delivery(delivery)

    def list_deliveries(
        self, actor: User, endpoint_id: UUID, *, offset: int, limit: int
    ) -> list[WebhookDelivery]:
        with self._transaction(write=False) as database:
            endpoint = database.scalar(
                select(WebhookEndpointRow.id).where(
                    WebhookEndpointRow.id == str(endpoint_id),
                    WebhookEndpointRow.owner_id == str(actor.id),
                )
            )
            if endpoint is None:
                raise endpoint_not_found()
            rows = database.scalars(
                select(WebhookDeliveryRow)
                .where(WebhookDeliveryRow.endpoint_id == endpoint)
                .order_by(
                    WebhookDeliveryRow.created_at.desc(), WebhookDeliveryRow.id.desc()
                )
                .offset(offset)
                .limit(limit)
            )
            return [_delivery(row) for row in rows]

    def redeliver(
        self, actor: User, endpoint_id: UUID, delivery_id: UUID
    ) -> WebhookDelivery:
        with self._transaction() as database:
            self._assert_current_actor(database, actor)
            endpoint = self._owned(database, actor, endpoint_id)
            _require_enabled(endpoint)
            source = database.scalar(
                select(WebhookDeliveryRow).where(
                    WebhookDeliveryRow.id == str(delivery_id),
                    WebhookDeliveryRow.endpoint_id == endpoint.id,
                )
            )
            if source is None:
                raise WebhookError(
                    404, "WEBHOOK_DELIVERY_NOT_FOUND", "Webhook delivery not found."
                )
            if DeliveryState(source.state) not in TERMINAL_DELIVERY_STATES:
                raise WebhookError(
                    409,
                    "WEBHOOK_DELIVERY_IN_PROGRESS",
                    "The webhook delivery is still in progress.",
                )
            _require_backlog_room(database, endpoint)
            now = self._clock.now()
            row = WebhookDeliveryRow(
                id=str(uuid4()),
                message_id=source.message_id,
                endpoint_id=endpoint.id,
                owner_id=endpoint.owner_id,
                event_type=source.event_type,
                job_id=source.job_id,
                payload=source.payload,
                state=DeliveryState.PENDING.value,
                attempts=0,
                next_attempt_at=now,
                created_at=now,
                updated_at=now,
            )
            database.add(row)
            _audit(database, WebhookAuditOperation.REDELIVERED, now, actor, endpoint)
            database.flush()
            return _delivery(row)

    # Delivery leasing -----------------------------------------------------

    def claim(
        self, worker_id: str, *, limit: int, lease_seconds: float
    ) -> list[ClaimedDelivery]:
        """Lease up to ``limit`` due deliveries, discarding ones no longer wanted."""

        with self._transaction() as database:
            now = self._clock.now()
            database.execute(
                update(WebhookDeliveryRow)
                .where(
                    WebhookDeliveryRow.state == DeliveryState.PENDING.value,
                    WebhookDeliveryRow.created_at < now - MAX_PENDING_AGE,
                )
                .values(
                    state=DeliveryState.DISCARDED.value,
                    last_error=DeliveryError.EXPIRED.value,
                    completed_at=now,
                    updated_at=now,
                )
            )
            claimed: list[ClaimedDelivery] = []
            for row in self._fair_due_rows(database, now, limit):
                item = self._lease(database, row, worker_id, now, lease_seconds)
                if item is not None:
                    claimed.append(item)
            return claimed

    def _fair_due_rows(
        self, database: Session, now: datetime, limit: int
    ) -> list[WebhookDeliveryRow]:
        """Pick due rows one per idle endpoint, taking owners in turn.

        An endpoint with an attempt in flight gets no second one, and each
        owner's turn counts the attempts it already has in flight, so one
        owner's slow or numerous endpoints cannot hold every slot while
        another owner waits.
        """

        due = or_(
            and_(
                WebhookDeliveryRow.state == DeliveryState.PENDING.value,
                WebhookDeliveryRow.next_attempt_at <= now,
            ),
            and_(
                WebhookDeliveryRow.state == DeliveryState.DELIVERING.value,
                WebhookDeliveryRow.lease_expires_at < now,
            ),
        )
        in_flight = and_(
            WebhookDeliveryRow.state == DeliveryState.DELIVERING.value,
            WebhookDeliveryRow.lease_expires_at >= now,
        )
        busy = select(WebhookDeliveryRow.endpoint_id).where(in_flight)
        owner_load = (
            select(
                WebhookDeliveryRow.owner_id,
                func.count().label("in_flight"),
            )
            .where(in_flight)
            .group_by(WebhookDeliveryRow.owner_id)
            .subquery()
        )
        owner_served = (
            select(
                WebhookEndpointRow.owner_id,
                func.max(WebhookEndpointRow.last_attempt_at).label("served_at"),
            )
            .group_by(WebhookEndpointRow.owner_id)
            .subquery()
        )
        first = (
            select(
                WebhookDeliveryRow.id,
                WebhookDeliveryRow.endpoint_id,
                WebhookDeliveryRow.owner_id,
                WebhookDeliveryRow.next_attempt_at,
                func.row_number()
                .over(
                    partition_by=WebhookDeliveryRow.endpoint_id,
                    order_by=(
                        WebhookDeliveryRow.next_attempt_at,
                        WebhookDeliveryRow.id,
                    ),
                )
                .label("endpoint_rank"),
            )
            .where(due, WebhookDeliveryRow.endpoint_id.not_in(busy))
            .subquery()
        )
        turns = (
            select(
                first.c.id,
                first.c.endpoint_id,
                first.c.next_attempt_at,
                owner_served.c.served_at,
                (
                    func.row_number().over(
                        partition_by=first.c.owner_id,
                        order_by=(first.c.next_attempt_at, first.c.id),
                    )
                    + func.coalesce(owner_load.c.in_flight, 0)
                ).label("turn"),
            )
            .select_from(
                first.outerjoin(
                    owner_load, owner_load.c.owner_id == first.c.owner_id
                ).outerjoin(owner_served, owner_served.c.owner_id == first.c.owner_id)
            )
            .where(first.c.endpoint_rank == 1)
            .subquery()
        )
        # Equal turns go to the owner served least recently, so a single free
        # slot still rotates between owners.
        candidates = database.execute(
            select(turns.c.id, turns.c.endpoint_id)
            .order_by(
                turns.c.turn,
                turns.c.served_at.asc().nulls_first(),
                turns.c.next_attempt_at,
                turns.c.id,
            )
            .limit(limit * _CLAIM_CANDIDATES_PER_SLOT)
        ).all()
        if self._engine.dialect.name != "postgresql":
            # The serialized SQLite writer: nothing changed since the ranking.
            chosen = [identifier for identifier, _ in candidates[:limit]]
            rows = database.scalars(
                select(WebhookDeliveryRow).where(WebhookDeliveryRow.id.in_(chosen))
            ).all()
            ordered = {identifier: index for index, identifier in enumerate(chosen)}
            return sorted(rows, key=lambda row: ordered[row.id])
        picked: list[WebhookDeliveryRow] = []
        for identifier, endpoint_id in candidates:
            if len(picked) == limit:
                break
            # Another dispatcher or an outcome may hold this endpoint: skip it
            # and take the next candidate. Endpoint before delivery, as
            # everywhere; once it is locked, no other claim can lease on it.
            if (
                database.scalar(
                    select(WebhookEndpointRow.id)
                    .where(WebhookEndpointRow.id == endpoint_id)
                    .with_for_update(key_share=True, skip_locked=True)
                )
                is None
            ):
                continue
            row = database.scalar(
                select(WebhookDeliveryRow)
                .where(
                    WebhookDeliveryRow.id == identifier,
                    due,
                    WebhookDeliveryRow.endpoint_id.not_in(busy),
                )
                .with_for_update(skip_locked=True)
            )
            if row is not None:
                picked.append(row)
        return picked

    def _lease(
        self,
        database: Session,
        row: WebhookDeliveryRow,
        worker_id: str,
        now: datetime,
        lease_seconds: float,
    ) -> ClaimedDelivery | None:
        endpoint = database.get(WebhookEndpointRow, row.endpoint_id)
        owner = database.get(UserRow, row.owner_id)
        if (
            endpoint is None
            or not endpoint.enabled
            or owner is None
            or not token_owner_eligible(_user(owner))
            or endpoint.owner_id != row.owner_id
        ):
            _finish(row, DeliveryState.DISCARDED, now)
            return None
        if row.attempts >= MAX_ATTEMPTS:
            # The final attempt's lease expired without a recorded outcome.
            _finish(row, DeliveryState.FAILED, now)
            row.last_error = DeliveryError.DESTINATION_UNAVAILABLE.value
            return None
        row.attempts += 1
        try:
            url, secrets = self._open_endpoint(endpoint, now)
        except SecretError, UnicodeDecodeError:
            self._schedule(row, now, DeliveryError.ENDPOINT_UNAVAILABLE, retry=True)
            return None
        try:
            self._policy.parse(url)
        except WebhookUrlError:
            self._schedule(row, now, DeliveryError.DESTINATION_NOT_ALLOWED, retry=False)
            return None
        token = str(uuid4())
        endpoint.last_attempt_at = now
        row.state = DeliveryState.DELIVERING.value
        row.lease_owner = worker_id
        row.lease_token = token
        row.lease_expires_at = now + timedelta(seconds=lease_seconds)
        row.updated_at = now
        return ClaimedDelivery(
            id=row.id,
            lease_token=token,
            endpoint_id=endpoint.id,
            owner_id=row.owner_id,
            message_id=row.message_id,
            attempts=row.attempts,
            payload=row.payload.encode("utf-8"),
            url=url,
            signing_secrets=secrets,
        )

    def _open_endpoint(
        self, endpoint: WebhookEndpointRow, now: datetime
    ) -> tuple[str, tuple[str, ...]]:
        identifier = UUID(endpoint.id)
        url = self._cipher.open(identifier, URL_FIELD, endpoint.url_ciphertext)
        secrets = [
            self._cipher.open(
                identifier, SECRET_FIELD, endpoint.secret_ciphertext
            ).decode("ascii")
        ]
        if (
            endpoint.previous_secret_ciphertext is not None
            and endpoint.previous_secret_expires_at is not None
            and _utc(endpoint.previous_secret_expires_at) > now
        ):
            secrets.append(
                self._cipher.open(
                    identifier,
                    PREVIOUS_SECRET_FIELD,
                    endpoint.previous_secret_ciphertext,
                ).decode("ascii")
            )
        return url.decode("ascii"), tuple(secrets)

    @staticmethod
    def _schedule(
        row: WebhookDeliveryRow,
        now: datetime,
        error: DeliveryError | None,
        *,
        retry: bool,
        status: int | None = None,
    ) -> DeliveryState:
        row.last_error = error.value if error is not None else None
        row.last_status = status
        row.lease_owner = None
        row.lease_token = None
        row.lease_expires_at = None
        if retry and row.attempts < MAX_ATTEMPTS:
            row.state = DeliveryState.PENDING.value
            row.next_attempt_at = now + RETRY_DELAYS[row.attempts - 1]
            row.updated_at = now
            return DeliveryState.PENDING
        _finish(row, DeliveryState.FAILED, now)
        return DeliveryState.FAILED

    def record(
        self, claimed: ClaimedDelivery, outcome: AttemptOutcome
    ) -> RecordedOutcome | None:
        """Record one attempt fenced by its lease; ``None`` if the lease was lost."""

        with self._transaction() as database:
            # Lock the endpoint before its delivery, the order delete() uses.
            # FOR NO KEY UPDATE: outbox writes, which only share the key,
            # are not held up by an outcome.
            endpoint = database.scalar(
                select(WebhookEndpointRow)
                .where(WebhookEndpointRow.id == claimed.endpoint_id)
                .with_for_update(key_share=True)
            )
            row = database.scalar(
                select(WebhookDeliveryRow)
                .where(
                    WebhookDeliveryRow.id == claimed.id,
                    WebhookDeliveryRow.lease_token == claimed.lease_token,
                    WebhookDeliveryRow.state == DeliveryState.DELIVERING.value,
                )
                .with_for_update()
            )
            if row is None:
                return None
            now = self._clock.now()
            if outcome.delivered:
                row.last_status = outcome.status
                row.last_error = None
                row.lease_owner = None
                row.lease_token = None
                row.lease_expires_at = None
                _finish(row, DeliveryState.SUCCEEDED, now)
                if endpoint is not None:
                    endpoint.failing_since = endpoint.last_failed_at = None
                return RecordedOutcome(DeliveryState.SUCCEEDED)
            state = self._schedule(
                row,
                now,
                outcome.error,
                retry=outcome.retryable,
                status=outcome.status,
            )
            return RecordedOutcome(state, self._note_failure(database, endpoint, now))

    @staticmethod
    def _note_failure(
        database: Session, endpoint: WebhookEndpointRow | None, now: datetime
    ) -> bool:
        if endpoint is None or not endpoint.enabled:
            return False
        previous = _optional_utc(endpoint.last_failed_at)
        endpoint.last_failed_at = now
        if (
            endpoint.failing_since is None
            or previous is None
            or now - previous >= FAILURE_WINDOW_GAP
        ):
            # An isolated failure after a quiet day is not three days of failures.
            endpoint.failing_since = now
            return False
        if now - _utc(endpoint.failing_since) < AUTO_DISABLE_AFTER:
            return False
        endpoint.enabled = False
        endpoint.disabled_reason = DisabledReason.FAILURES.value
        endpoint.updated_at = now
        database.add(
            WebhookAuditRow(
                id=str(uuid4()),
                actor_id=SYSTEM_ID,
                owner_id=endpoint.owner_id,
                target_id=endpoint.id,
                operation=WebhookAuditOperation.AUTO_DISABLED.value,
                target_version=endpoint.secret_generation,
                created_at=now,
            )
        )
        return True

    def release(self, claimed: ClaimedDelivery) -> None:
        """Return an interrupted attempt to the queue without consuming it."""

        with self._transaction() as database:
            row = database.scalar(
                select(WebhookDeliveryRow)
                .where(
                    WebhookDeliveryRow.id == claimed.id,
                    WebhookDeliveryRow.lease_token == claimed.lease_token,
                    WebhookDeliveryRow.state == DeliveryState.DELIVERING.value,
                )
                .with_for_update()
            )
            if row is None:
                return
            now = self._clock.now()
            row.state = DeliveryState.PENDING.value
            row.attempts = max(0, row.attempts - 1)
            row.lease_owner = None
            row.lease_token = None
            row.lease_expires_at = None
            row.next_attempt_at = now
            row.updated_at = now

    def purge(self, *, retention: timedelta, limit: int) -> int:
        """Delete old terminal deliveries and forget expired previous secrets."""

        with self._transaction() as database:
            now = self._clock.now()
            # Endpoints first, then deliveries: the lock order of delete().
            database.execute(
                update(WebhookEndpointRow)
                .where(WebhookEndpointRow.previous_secret_expires_at <= now)
                .values(
                    previous_secret_ciphertext=None, previous_secret_expires_at=None
                )
            )
            identifiers = database.scalars(
                select(WebhookDeliveryRow.id)
                .where(
                    WebhookDeliveryRow.state.in_(
                        [state.value for state in TERMINAL_DELIVERY_STATES]
                    ),
                    WebhookDeliveryRow.completed_at < now - retention,
                )
                .order_by(WebhookDeliveryRow.completed_at, WebhookDeliveryRow.id)
                .limit(limit)
            ).all()
            if identifiers:
                database.execute(
                    delete(WebhookDeliveryRow).where(
                        WebhookDeliveryRow.id.in_(identifiers)
                    )
                )
            return len(identifiers)


def _require_backlog_room(database: Session, endpoint: WebhookEndpointRow) -> None:
    """Refuse manual queueing while the endpoint already has a backlog.

    Pings and redeliveries share the dispatcher with every owner's events, so
    an unanswered endpoint must not let its owner queue without bound. The
    caller holds the endpoint lock, which serializes this check.
    """

    backlog = database.scalar(
        select(func.count())
        .select_from(WebhookDeliveryRow)
        .where(
            WebhookDeliveryRow.endpoint_id == endpoint.id,
            WebhookDeliveryRow.state.not_in(
                [state.value for state in TERMINAL_DELIVERY_STATES]
            ),
        )
    )
    if (backlog or 0) >= MAX_MANUAL_BACKLOG:
        raise WebhookError(
            409,
            "WEBHOOK_BACKLOG",
            "The webhook endpoint has too many unfinished deliveries.",
        )


def _require_enabled(row: WebhookEndpointRow) -> None:
    if not row.enabled:
        raise WebhookError(409, "WEBHOOK_DISABLED", "The webhook endpoint is disabled.")


def _endpoint_unavailable() -> WebhookError:
    return WebhookError(
        503, "WEBHOOK_ENDPOINT_UNAVAILABLE", "Webhook endpoint secret is unavailable."
    )


def _finish(row: WebhookDeliveryRow, state: DeliveryState, now: datetime) -> None:
    row.state = state.value
    row.completed_at = now
    row.updated_at = now
    row.lease_owner = None
    row.lease_token = None
    row.lease_expires_at = None


def _audit(
    database: Session,
    operation: WebhookAuditOperation,
    now: datetime,
    actor: User,
    row: WebhookEndpointRow,
) -> None:
    database.add(
        WebhookAuditRow(
            id=str(uuid4()),
            actor_id=str(actor.id),
            owner_id=row.owner_id,
            target_id=row.id,
            operation=operation.value,
            target_version=row.secret_generation,
            created_at=now,
        )
    )


def _optional_utc(value: datetime | None) -> datetime | None:
    return _utc(value) if value is not None else None


def _delivery(row: WebhookDeliveryRow) -> WebhookDelivery:
    return WebhookDelivery(
        id=UUID(row.id),
        endpoint_id=UUID(row.endpoint_id),
        message_id=row.message_id,
        event_type=row.event_type,
        job_id=UUID(row.job_id) if row.job_id is not None else None,
        state=DeliveryState(row.state),
        attempts=row.attempts,
        next_attempt_at=_utc(row.next_attempt_at),
        last_status=row.last_status,
        last_error=row.last_error,
        created_at=_utc(row.created_at),
        completed_at=_optional_utc(row.completed_at),
    )
