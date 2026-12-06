"""Add OIDC identities, authorization requests and sign-in timestamps."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261206_32"
down_revision: str | None = "20261206_30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.alter_column(
            "password_hash", existing_type=sa.String(1024), nullable=True
        )
        batch.add_column(sa.Column("last_sso_at", sa.DateTime(timezone=True)))
    op.create_table(
        "external_identities",
        sa.Column("issuer", sa.String(1024), primary_key=True),
        sa.Column("subject", sa.String(255), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
            unique=True,
        ),
        sa.Column("last_issued_at", sa.BigInteger(), nullable=False),
        sa.Column("last_admitted", sa.Boolean(), nullable=False),
        sa.Column("last_role", sa.String(32), nullable=False),
        sa.Column("claim_version", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "oidc_flows",
        sa.Column("state_digest", sa.String(64), primary_key=True),
        sa.Column("browser_digest", sa.String(64), nullable=False),
        sa.Column("nonce", sa.String(64), nullable=False),
        sa.Column("verifier", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("link_user_id", sa.String(36)),
        sa.Column("link_auth_version", sa.Integer()),
        sa.Column("link_session_digest", sa.String(64)),
    )
    op.create_index("ix_oidc_flows_expires_at", "oidc_flows", ["expires_at"])


def downgrade() -> None:
    users = sa.table("users", sa.column("password_hash"), sa.column("last_sso_at"))
    if (
        op.get_bind()
        .execute(
            sa.select(sa.literal(1))
            .where(
                sa.or_(
                    users.c.password_hash.is_(None), users.c.last_sso_at.is_not(None)
                )
            )
            .limit(1)
        )
        .first()
    ):
        raise RuntimeError("Restore a pre-SSO backup before downgrading")
    op.drop_table("oidc_flows")
    op.drop_table("external_identities")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("last_sso_at")
        batch.alter_column(
            "password_hash", existing_type=sa.String(1024), nullable=False
        )
