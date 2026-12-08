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

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from markweave.auth.api_tokens import token_owner_eligible
from markweave.auth.errors import AUTHENTICATION_REQUIRED
from markweave.egress.secrets import SecretError
from markweave.persistence.errors import PersistenceError
from markweave.persistence.schema import (
    WEBHOOK_ACTIVE_STATES,
    WEBHOOK_LEASED_STATE,
    WEBHOOK_PENDING_STATE,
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

    from sqlalchemy import ColumnElement, Engine, ScalarSelect
    from sqlalchemy.orm import InstrumentedAttribute

    from markweave.auth.models import User
    from markweave.auth.ports import Clock
    from markweave.egress.secrets import ScopedSecretCipher
    from markweave.webhooks.destinations import WebhookDestinationPolicy

SYSTEM_ID = "00000000-0000-0000-0000-000000000000"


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
            now = self._clock.now()
            _require_backlog_room(database, row, now)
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
            now = self._clock.now()
            _require_backlog_room(database, endpoint, now)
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
        """Lease up to ``limit`` due deliveries, discarding ones no longer wanted.

        Candidates are read as a bounded, ranked window with one head per idle
        endpoint. A candidate that is discarded, failed, rescheduled, or held by
        another dispatcher takes no slot: the walk moves to the next one.
        """

        with self._transaction() as database:
            now = self._clock.now()
            claimed: list[ClaimedDelivery] = []
            for identifier, endpoint_id in self._ranked_endpoint_heads(
                database, now, limit + CLAIM_CANDIDATE_SLACK
            ):
                if len(claimed) == limit:
                    break
                row = self._lock_candidate(database, identifier, endpoint_id, now)
                if row is None:
                    continue
                item = self._lease(database, row, worker_id, now, lease_seconds)
                if item is not None:
                    claimed.append(item)
            return claimed

    @staticmethod
    def _ranked_endpoint_heads(
        database: Session, now: datetime, window: int
    ) -> list[tuple[str, str]]:
        """Rank one due head per idle endpoint, taking owners in turn.

        Each head is a single probe of the partial active index, so the read is
        bounded by the number of endpoints, never by the backlog. An endpoint
        with an attempt in flight gets no second one, and each owner's turn
        counts the attempts it already has in flight, so one owner's slow or
        numerous endpoints cannot hold every slot while another owner waits.
        Equal turns go to the owner served least recently; an endpoint that
        was never leased counts as served when it was created, so deleting and
        recreating an endpoint never moves its owner forward.
        """

        delivery = WebhookDeliveryRow
        endpoint = WebhookEndpointRow

        def head(column: InstrumentedAttribute) -> ScalarSelect:
            # The same ordered index probe yields each column of the head row.
            return (
                select(column)
                .where(
                    delivery.endpoint_id == endpoint.id,
                    _ACTIVE,
                    _due(now),
                )
                .order_by(delivery.next_attempt_at, delivery.id)
                .limit(1)
                .correlate(endpoint)
                .scalar_subquery()
            )

        busy = (
            select(delivery.id)
            .where(
                delivery.endpoint_id == endpoint.id,
                _LEASED,
                _in_flight(now),
            )
            .correlate(endpoint)
            .exists()
        )
        heads = (
            select(
                endpoint.id.label("endpoint_id"),
                endpoint.owner_id.label("owner_id"),
                head(delivery.id).label("delivery_id"),
                head(delivery.next_attempt_at).label("next_attempt_at"),
            )
            .where(~busy)
            .subquery()
        )
        owner_load = (
            select(delivery.owner_id, func.count().label("in_flight"))
            .where(_LEASED, _in_flight(now))
            .group_by(delivery.owner_id)
            .subquery()
        )
        owner_served = (
            select(
                endpoint.owner_id,
                func.max(
                    func.coalesce(endpoint.last_attempt_at, endpoint.created_at)
                ).label("served_at"),
            )
            .group_by(endpoint.owner_id)
            .subquery()
        )
        turns = (
            select(
                heads.c.delivery_id,
                heads.c.endpoint_id,
                heads.c.next_attempt_at,
                owner_served.c.served_at,
                (
                    func.row_number().over(
                        partition_by=heads.c.owner_id,
                        order_by=(heads.c.next_attempt_at, heads.c.delivery_id),
                    )
                    + func.coalesce(owner_load.c.in_flight, 0)
                ).label("turn"),
            )
            .select_from(
                heads.outerjoin(
                    owner_load, owner_load.c.owner_id == heads.c.owner_id
                ).join(owner_served, owner_served.c.owner_id == heads.c.owner_id)
            )
            .where(heads.c.delivery_id.is_not(None))
            .subquery()
        )
        ranked = (
            select(turns.c.delivery_id, turns.c.endpoint_id)
            .order_by(
                turns.c.turn,
                turns.c.served_at,
                turns.c.next_attempt_at,
                turns.c.delivery_id,
            )
            .limit(window)
        )
        return [
            (identifier, endpoint_id)
            for identifier, endpoint_id in database.execute(ranked)
        ]

    @staticmethod
    def _lock_candidate(
        database: Session, identifier: str, endpoint_id: str, now: datetime
    ) -> WebhookDeliveryRow | None:
        """Lock one ranked candidate, or ``None`` when another holder has it.

        Endpoint before delivery, as everywhere; once the endpoint is locked,
        no other claim can lease on it. SQLite serializes writers instead and
        ignores the row locks.
        """

        if (
            database.scalar(
                select(WebhookEndpointRow.id)
                .where(WebhookEndpointRow.id == endpoint_id)
                .with_for_update(key_share=True, skip_locked=True)
            )
            is None
        ):
            return None
        busy = (
            select(WebhookDeliveryRow.id)
            .where(
                WebhookDeliveryRow.endpoint_id == endpoint_id,
                _LEASED,
                _in_flight(now),
            )
            .exists()
        )
        return database.scalar(
            select(WebhookDeliveryRow)
            .where(
                WebhookDeliveryRow.id == identifier,
                _ACTIVE,
                _due(now),
                ~busy,
            )
            .with_for_update(skip_locked=True)
        )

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
            # Nothing due on this endpoint can be sent: discard it all at once.
            _discard_due(database, row.endpoint_id, now)
            return None
        if _utc(row.created_at) < now - MAX_PENDING_AGE:
            _discard_due(database, row.endpoint_id, now, expired_only=True)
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
        """Discard expired and delete old terminal deliveries in bounded batches.

        Also forgets expired previous secrets. Returns the deleted row count.
        """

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
            cutoff = now - MAX_PENDING_AGE
            # Selected first: a LIMIT subquery inside the UPDATE may run again
            # per row on PostgreSQL and exceed the batch. Rows a claim holds
            # are left for the next batch instead of waited for.
            expired = database.scalars(
                select(WebhookDeliveryRow.id)
                .where(_PENDING, WebhookDeliveryRow.created_at < cutoff)
                .order_by(WebhookDeliveryRow.created_at, WebhookDeliveryRow.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            ).all()
            if expired:
                database.execute(
                    update(WebhookDeliveryRow)
                    .where(
                        WebhookDeliveryRow.id.in_(expired),
                        WebhookDeliveryRow.state == DeliveryState.PENDING.value,
                    )
                    .values(
                        state=DeliveryState.DISCARDED.value,
                        last_error=DeliveryError.EXPIRED.value,
                        completed_at=now,
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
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
                # An endpoint deletion may hold some: they go with it or later.
                .with_for_update(skip_locked=True)
            ).all()
            if identifiers:
                database.execute(
                    delete(WebhookDeliveryRow).where(
                        WebhookDeliveryRow.id.in_(identifiers)
                    )
                )
            return len(identifiers)


# Ranked candidates read beyond the free slots, so discarded, rescheduled, or
# locked candidates are replaced in the same claim.
CLAIM_CANDIDATE_SLACK = 64
# Literal state predicates, matching the partial index predicates exactly so
# both SQLite and PostgreSQL can prove the indexes apply.
_ACTIVE = text(f"webhook_deliveries.{WEBHOOK_ACTIVE_STATES}")
_LEASED = text(f"webhook_deliveries.{WEBHOOK_LEASED_STATE}")
_PENDING = text(f"webhook_deliveries.{WEBHOOK_PENDING_STATE}")


def _due(now: datetime) -> ColumnElement[bool]:
    return or_(
        and_(
            WebhookDeliveryRow.state == DeliveryState.PENDING.value,
            WebhookDeliveryRow.next_attempt_at <= now,
        ),
        and_(
            WebhookDeliveryRow.state == DeliveryState.DELIVERING.value,
            WebhookDeliveryRow.lease_expires_at < now,
        ),
    )


def _in_flight(now: datetime) -> ColumnElement[bool]:
    return and_(
        WebhookDeliveryRow.state == DeliveryState.DELIVERING.value,
        WebhookDeliveryRow.lease_expires_at >= now,
    )


def _discard_due(
    database: Session,
    endpoint_id: str,
    now: datetime,
    *,
    expired_only: bool = False,
) -> None:
    """Discard an endpoint's due backlog or just the expired portion.

    The caller holds the endpoint lock; attempts still in flight keep their
    lease and are fenced when they record. Rows maintenance holds are skipped,
    not waited for, and discarded by a later claim.
    """

    # One statement, however long the backlog: no bound parameter per row.
    due = select(WebhookDeliveryRow.id).where(
        WebhookDeliveryRow.endpoint_id == endpoint_id, _ACTIVE, _due(now)
    )
    error = {}
    if expired_only:
        due = due.where(WebhookDeliveryRow.created_at < now - MAX_PENDING_AGE)
        error["last_error"] = DeliveryError.EXPIRED.value
    database.execute(
        update(WebhookDeliveryRow)
        .where(WebhookDeliveryRow.id.in_(due.with_for_update(skip_locked=True)))
        .values(
            state=DeliveryState.DISCARDED.value,
            completed_at=now,
            updated_at=now,
            lease_owner=None,
            lease_token=None,
            lease_expires_at=None,
            **error,
        )
        .execution_options(synchronize_session=False)
    )


def _require_backlog_room(
    database: Session, endpoint: WebhookEndpointRow, now: datetime
) -> None:
    """Refuse manual queueing while the endpoint already has a backlog.

    Pings and redeliveries share the dispatcher with every owner's events, so
    an unanswered endpoint must not let its owner queue without bound. The
    caller holds the endpoint lock, which serializes this check.
    """

    _discard_due(database, endpoint.id, now, expired_only=True)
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
