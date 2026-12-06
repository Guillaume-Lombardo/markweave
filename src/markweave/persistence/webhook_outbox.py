"""Transactional outbox writes shared by job lifecycle transitions.

Callers invoke :func:`enqueue_conversion_events` inside the transaction that
moves forward-conversion jobs to a terminal state, so an event row exists if and
only if the transition commits. Only enabled endpoints of the job owner receive
rows, so a deployment without endpoints writes nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from markweave.persistence.schema import WebhookDeliveryRow, WebhookEndpointRow
from markweave.webhooks.events import WebhookEvent, conversion_event

PENDING = "pending"


def add_delivery(  # noqa: PLR0913 - outbox row identity and redelivery copy
    database: Session,
    endpoint_id: str,
    owner_id: str,
    event: WebhookEvent,
    now: datetime,
    *,
    message_id: str | None = None,
    payload: str | None = None,
) -> WebhookDeliveryRow:
    row = WebhookDeliveryRow(
        id=str(uuid4()),
        message_id=message_id or event.message_id(),
        endpoint_id=endpoint_id,
        owner_id=owner_id,
        event_type=event.type.value,
        job_id=str(event.job_id) if event.job_id is not None else None,
        payload=payload or event.payload(),
        state=PENDING,
        attempts=0,
        next_attempt_at=now,
        created_at=now,
        updated_at=now,
    )
    database.add(row)
    return row


def enqueue_conversion_events(
    database: Session,
    transitions: Iterable[tuple[str, str, str, str | None]],
    now: datetime,
) -> int:
    """Enqueue one row per enabled owner endpoint for each terminal transition.

    ``transitions`` holds ``(job_id, owner_id, state, error_code)`` tuples; rows
    whose state is not terminal are ignored.
    """

    events: list[tuple[str, WebhookEvent]] = []
    for job_id, owner_id, state, error_code in transitions:
        event = conversion_event(UUID(job_id), state, error_code, now)
        if event is not None:
            events.append((owner_id, event))
    if not events:
        return 0
    owners = sorted({owner for owner, _ in events})
    endpoints: dict[str, list[str]] = {}
    for endpoint_id, owner_id in database.execute(
        select(WebhookEndpointRow.id, WebhookEndpointRow.owner_id)
        .where(
            WebhookEndpointRow.owner_id.in_(owners),
            WebhookEndpointRow.enabled.is_(True),
        )
        .order_by(WebhookEndpointRow.id)
        # Hold the endpoints until commit so a concurrent delete cannot break the
        # foreign key and roll back the job transition; SQLite ignores the lock.
        .with_for_update(read=True, key_share=True)
    ):
        endpoints.setdefault(owner_id, []).append(endpoint_id)
    count = 0
    for owner_id, event in events:
        for endpoint_id in endpoints.get(owner_id, ()):
            add_delivery(database, endpoint_id, owner_id, event, now)
            count += 1
    return count
