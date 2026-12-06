"""Persist the per-job HTML strict option.

Revision ID: 20261206_33
Revises: 20261206_32
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261206_33"
down_revision: str | None = "20261206_32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversion_jobs",
        sa.Column("strict", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    # SQLite 3.34 requires a table copy. Existing triggers can reference the
    # table by name during the copy, so restore their definitions afterward.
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
        batch.drop_column("strict")
    for _, definition in triggers:
        op.execute(definition)
