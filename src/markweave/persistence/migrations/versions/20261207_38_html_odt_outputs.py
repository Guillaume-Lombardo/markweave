"""Allow self-contained HTML and ODT conversion outputs.

Revision ID: 20261207_38
Revises: 20261207_37
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_38"
down_revision: str | None = "20261207_37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PREVIOUS_OUTPUTS = "'docx', 'pdf', 'both', 'pptx', 'pptx-bundle'"
_OUTPUTS = _PREVIOUS_OUTPUTS + ", 'html', 'odt'"


def upgrade() -> None:
    _replace_output_constraint(_OUTPUTS)


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM conversion_jobs WHERE output IN ('html', 'odt') LIMIT 1"
            )
        )
        .first()
    ):
        raise RuntimeError("Cannot downgrade while HTML or ODT jobs exist")
    _replace_output_constraint(_PREVIOUS_OUTPUTS)


def _replace_output_constraint(outputs: str) -> None:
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
        batch.drop_constraint("ck_conversion_jobs_output", type_="check")
        batch.create_check_constraint(
            "ck_conversion_jobs_output", f"output IN ({outputs})"
        )
    for _, definition in triggers:
        op.execute(definition)
