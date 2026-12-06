"""Owner-only webhook endpoint management, test pings, and redelivery (D9)."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from markweave.auth.models import User
from markweave.http.dependencies import HttpDependencies
from markweave.http.errors import error_responses
from markweave.persistence.webhooks import SqlWebhookStore
from markweave.webhooks.destinations import MAX_URL_LENGTH
from markweave.webhooks.models import (
    DeliveryState,
    DisabledReason,
    WebhookDelivery,
    WebhookEndpoint,
    webhooks_disabled,
)


class CreateWebhookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    url: str = Field(min_length=1, max_length=MAX_URL_LENGTH, repr=False)


class UpdateWebhookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(strict=True)


class WebhookEndpointResponse(BaseModel):
    """Endpoint metadata; ``destination`` is the origin only, never the full URL."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    destination: str
    enabled: bool
    disabled_reason: DisabledReason | None
    failing_since: datetime | None
    previous_secret_expires_at: datetime | None
    secret_generation: int
    created_at: datetime
    updated_at: datetime


class WebhookSecretResponse(WebhookEndpointResponse):
    """Returned once at creation and rotation; the secret is not readable later."""

    secret: str = Field(repr=False)


class WebhookListResponse(BaseModel):
    enabled: bool
    endpoints: list[WebhookEndpointResponse]


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    endpoint_id: UUID
    message_id: str
    event_type: str
    job_id: UUID | None
    state: DeliveryState
    attempts: int
    next_attempt_at: datetime
    last_status: int | None
    last_error: str | None
    created_at: datetime
    completed_at: datetime | None


class WebhookDeliveryListResponse(BaseModel):
    deliveries: list[WebhookDeliveryResponse]


def _endpoint(endpoint: WebhookEndpoint) -> WebhookEndpointResponse:
    return WebhookEndpointResponse.model_validate(endpoint)


def _secret(endpoint: WebhookEndpoint, secret: str) -> WebhookSecretResponse:
    return WebhookSecretResponse(**_endpoint(endpoint).model_dump(), secret=secret)


def _delivery(delivery: WebhookDelivery) -> WebhookDeliveryResponse:
    return WebhookDeliveryResponse.model_validate(delivery)


def build_router(dependencies: HttpDependencies) -> APIRouter:
    router = APIRouter(tags=["webhooks"])

    def store() -> SqlWebhookStore:
        if dependencies.components.webhooks is None:
            raise webhooks_disabled()
        return dependencies.components.webhooks

    def prevent_cache(response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"

    private_response = [Depends(prevent_cache)]
    Reader = Annotated[User, Depends(dependencies.current_user)]
    Actor = Annotated[User, Depends(dependencies.mutation_actor)]

    @router.get(
        "/api/v1/webhooks",
        dependencies=private_response,
        responses=error_responses(401, 403, 422, 503),
    )
    def list_webhooks(
        user: Reader,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> WebhookListResponse:
        webhooks = dependencies.components.webhooks
        if webhooks is None:
            return WebhookListResponse(enabled=False, endpoints=[])
        return WebhookListResponse(
            enabled=True,
            endpoints=[
                _endpoint(endpoint)
                for endpoint in webhooks.list_owned(user, offset=offset, limit=limit)
            ],
        )

    @router.post(
        "/api/v1/webhooks",
        status_code=201,
        dependencies=private_response,
        responses=error_responses(401, 403, 409, 422, 503),
    )
    def create_webhook(
        payload: CreateWebhookRequest, user: Actor
    ) -> WebhookSecretResponse:
        endpoint, secret = store().create(user, payload.url)
        return _secret(endpoint, secret)

    @router.get(
        "/api/v1/webhooks/{endpoint_id}",
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 422, 503),
    )
    def get_webhook(endpoint_id: UUID, user: Reader) -> WebhookEndpointResponse:
        return _endpoint(store().get(user, endpoint_id))

    @router.patch(
        "/api/v1/webhooks/{endpoint_id}",
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 422, 503),
    )
    def update_webhook(
        endpoint_id: UUID, payload: UpdateWebhookRequest, user: Actor
    ) -> WebhookEndpointResponse:
        return _endpoint(store().set_enabled(user, endpoint_id, payload.enabled))

    @router.delete(
        "/api/v1/webhooks/{endpoint_id}",
        status_code=204,
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 422, 503),
    )
    def delete_webhook(endpoint_id: UUID, user: Actor) -> None:
        store().delete(user, endpoint_id)

    @router.post(
        "/api/v1/webhooks/{endpoint_id}/rotate-secret",
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 422, 503),
    )
    def rotate_webhook_secret(endpoint_id: UUID, user: Actor) -> WebhookSecretResponse:
        endpoint, secret = store().rotate_secret(user, endpoint_id)
        return _secret(endpoint, secret)

    @router.post(
        "/api/v1/webhooks/{endpoint_id}/test",
        status_code=202,
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 409, 422, 503),
    )
    def test_webhook(endpoint_id: UUID, user: Actor) -> WebhookDeliveryResponse:
        return _delivery(store().ping(user, endpoint_id))

    @router.get(
        "/api/v1/webhooks/{endpoint_id}/deliveries",
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 422, 503),
    )
    def list_webhook_deliveries(
        endpoint_id: UUID,
        user: Reader,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> WebhookDeliveryListResponse:
        return WebhookDeliveryListResponse(
            deliveries=[
                _delivery(delivery)
                for delivery in store().list_deliveries(
                    user, endpoint_id, offset=offset, limit=limit
                )
            ]
        )

    @router.post(
        "/api/v1/webhooks/{endpoint_id}/deliveries/{delivery_id}/redeliver",
        status_code=202,
        dependencies=private_response,
        responses=error_responses(401, 403, 404, 409, 422, 503),
    )
    def redeliver_webhook(
        endpoint_id: UUID, delivery_id: UUID, user: Actor
    ) -> WebhookDeliveryResponse:
        return _delivery(store().redeliver(user, endpoint_id, delivery_id))

    return router
