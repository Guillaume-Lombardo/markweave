"""Assemble the optional webhook store and dispatcher from validated settings."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta
from typing import TYPE_CHECKING

from markweave.egress.secrets import SecretError
from markweave.egress.transport import EgressPolicyError, tls_context
from markweave.observability import log_event
from markweave.persistence.webhooks import SqlWebhookStore
from markweave.webhooks.delivery import WebhookSender
from markweave.webhooks.destinations import WebhookDestinationPolicy
from markweave.webhooks.dispatcher import WebhookDispatcher
from markweave.webhooks.secrets import webhook_cipher

if TYPE_CHECKING:
    from sqlalchemy import Engine

    from markweave.auth.ports import Clock
    from markweave.config import Settings

_MAX_CA_BUNDLE_BYTES = 1024 * 1024
_RESOLUTION_SLOTS = 8
_HTTP_PORT = 80


def build_webhook_runtime(
    settings: Settings, engine: Engine, clock: Clock
) -> tuple[SqlWebhookStore | None, WebhookDispatcher | None]:
    """Return ``(None, None)`` when disabled or when the key or CA is unusable.

    An unusable key closes endpoint management and delivery instead of failing
    startup; conversions keep working and queued deliveries wait or expire.
    """

    if not settings.webhooks_enabled or settings.webhook_secret_key_path is None:
        return None, None
    try:
        cipher = webhook_cipher(settings.webhook_secret_key_path)
        ca_bundle = None
        if settings.webhook_ca_bundle_path is not None:
            with settings.webhook_ca_bundle_path.open("rb") as handle:
                ca_bundle = handle.read(_MAX_CA_BUNDLE_BYTES + 1)
            if len(ca_bundle) > _MAX_CA_BUNDLE_BYTES:
                raise EgressPolicyError("Webhook CA bundle is too large")
        context = tls_context(ca_bundle=ca_bundle)
    except SecretError, EgressPolicyError, OSError:
        log_event("webhooks_unavailable", level=logging.WARNING)
        return None, None
    if (
        settings.webhook_http_networks
        and _HTTP_PORT not in settings.webhook_allowed_ports
    ):
        # Plain http:// endpoints then need an explicit port the list allows.
        log_event("webhook_http_port_closed", level=logging.WARNING)
    policy = WebhookDestinationPolicy.from_settings(settings)
    store = SqlWebhookStore(
        engine,
        cipher,
        policy,
        clock,
        max_endpoints_per_user=settings.webhook_max_endpoints_per_user,
    )
    sender = WebhookSender(
        policy,
        context,
        resolution_slots=threading.BoundedSemaphore(_RESOLUTION_SLOTS),
    )
    dispatcher = WebhookDispatcher(
        store,
        sender,
        concurrency=settings.webhook_delivery_concurrency,
        poll_seconds=settings.webhook_poll_seconds,
        retention=timedelta(seconds=settings.webhook_delivery_retention_seconds),
    )
    return store, dispatcher
