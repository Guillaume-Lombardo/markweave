"""Fast coverage of expiry before manual webhook admission."""

from datetime import UTC, datetime

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from markweave.persistence.schema import WebhookEndpointRow
from markweave.persistence.webhooks import _require_backlog_room
from markweave.webhooks.models import MAX_MANUAL_BACKLOG, WebhookError

pytestmark = pytest.mark.unit


def test_backlog_checks_capacity_after_one_expiry_update(mocker: MockerFixture) -> None:
    database = mocker.Mock(spec=Session)
    database.scalar.return_value = MAX_MANUAL_BACKLOG
    now = datetime.now(UTC)

    with pytest.raises(WebhookError) as error:
        _require_backlog_room(database, WebhookEndpointRow(id="endpoint"), now)

    assert error.value.code == "WEBHOOK_BACKLOG"
    assert [call[0] for call in database.mock_calls] == ["execute", "scalar"]
    statement = database.execute.call_args.args[0]
    assert statement.compile().params["last_error"] == "expired"
