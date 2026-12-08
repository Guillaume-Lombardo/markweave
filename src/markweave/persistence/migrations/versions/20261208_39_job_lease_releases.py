"""Track graceful lease releases separately from conversion attempts.

Revision ID: 20261208_39
Revises: 20261207_38
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261208_39"
down_revision: str | None = "20261207_38"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversion_jobs",
        sa.Column("lease_releases", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    # SQLite 3.34 needs a table copy. Preserve the triggers that reference it.
    triggers = (
        bind.exec_driver_sql(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'trigger' AND sql IS NOT NULL ORDER BY name"
        ).all()
        if sqlite
        else []
    )
    for name, _ in triggers:
        quoted = bind.dialect.identifier_preparer.quote(name)
        op.execute(f"DROP TRIGGER {quoted}")
    with op.batch_alter_table(
        "conversion_jobs", recreate="always" if sqlite else "auto"
    ) as batch:
        batch.drop_column("lease_releases")
    for _, definition in triggers:
        op.execute(definition)
