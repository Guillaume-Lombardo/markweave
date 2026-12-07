"""Back bounded webhook claims and expiry batches with partial indexes.

Index changes only: existing delivery rows are kept unchanged.

Revision ID: 20261207_36
Revises: 20261206_35
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_36"
down_revision: str | None = "20261206_35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE = "state IN ('pending', 'delivering')"
_LEASED = "state = 'delivering'"
_PENDING = "state = 'pending'"


def _partial(name: str, columns: list[str], where: str) -> None:
    op.create_index(
        name,
        "webhook_deliveries",
        columns,
        sqlite_where=sa.text(where),
        postgresql_where=sa.text(where),
    )


def upgrade() -> None:
    _partial(
        "ix_webhook_deliveries_active",
        ["endpoint_id", "next_attempt_at", "id"],
        _ACTIVE,
    )
    _partial(
        "ix_webhook_deliveries_leased", ["endpoint_id", "lease_expires_at"], _LEASED
    )
    _partial("ix_webhook_deliveries_pending_age", ["created_at", "id"], _PENDING)
    op.drop_index("ix_webhook_deliveries_due", table_name="webhook_deliveries")


def downgrade() -> None:
    op.create_index(
        "ix_webhook_deliveries_due",
        "webhook_deliveries",
        ["state", "next_attempt_at"],
    )
    op.drop_index("ix_webhook_deliveries_pending_age", table_name="webhook_deliveries")
    op.drop_index("ix_webhook_deliveries_leased", table_name="webhook_deliveries")
    op.drop_index("ix_webhook_deliveries_active", table_name="webhook_deliveries")
