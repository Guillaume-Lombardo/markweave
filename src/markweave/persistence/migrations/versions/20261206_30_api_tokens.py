"""Add scoped API tokens and immutable token audit.

Revision ID: 20261206_30
Revises: 20261127_29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261206_30"
down_revision: str | None = "20261127_29"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "owner_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("scopes", sa.String(128), nullable=False),
        sa.Column("secret_digest", sa.LargeBinary(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("window_started_at", sa.DateTime(timezone=True)),
        sa.Column("window_requests", sa.Integer(), nullable=False),
    )
    op.create_index("ix_api_tokens_owner_id", "api_tokens", ["owner_id"])
    policy = op.create_table(
        "api_token_policy",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
    )
    op.bulk_insert(policy, [{"id": 1, "enabled": True}])
    op.create_table(
        "api_token_audit",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("owner_id", sa.String(36), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("operation", sa.String(40), nullable=False),
        sa.Column("administrator_intervention", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_id", sa.String(36)),
        sa.Column("route", sa.String(180)),
        sa.Column("status", sa.Integer()),
    )
    op.create_index(
        "ix_api_token_audit_retention", "api_token_audit", ["created_at", "id"]
    )
    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            "CREATE TRIGGER api_token_audit_immutable_update BEFORE UPDATE ON api_token_audit "
            "BEGIN SELECT RAISE(ABORT, 'immutable API token audit'); END"
        )
        op.execute(
            "CREATE TRIGGER api_token_audit_immutable_delete BEFORE DELETE ON api_token_audit "
            "WHEN NOT EXISTS (SELECT 1 FROM audit_cleanup_guards) "
            "BEGIN SELECT RAISE(ABORT, 'immutable API token audit'); END"
        )
    else:
        op.execute(
            "CREATE TRIGGER api_token_audit_immutable_update BEFORE UPDATE ON api_token_audit "
            "FOR EACH ROW EXECUTE FUNCTION reject_composer_record_mutation()"
        )
        op.execute(
            "CREATE TRIGGER api_token_audit_immutable_delete BEFORE DELETE ON api_token_audit "
            "FOR EACH ROW EXECUTE FUNCTION reject_unauthorized_audit_delete()"
        )


def downgrade() -> None:
    op.drop_table("api_token_audit")
    op.drop_table("api_token_policy")
    op.drop_table("api_tokens")
