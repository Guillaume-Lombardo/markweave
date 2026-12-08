"""Persist the stable content-free detail of a failed conversion job.

Also replace stored template failure messages with fixed summaries so earlier
failures stop exposing template content such as font names.

Revision ID: 20261207_37
Revises: 20261207_36
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_37"
down_revision: str | None = "20261207_36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of the conversion processor's template failure summaries.
_REPLACE_TEMPLATE = "Choose another template or ask its owner to update it."
_TEMPLATE_FAILURE_SUMMARIES = {
    "invalid_package": f"Template package is invalid. {_REPLACE_TEMPLATE}",
    "limit_exceeded": f"Template exceeds configured limits. {_REPLACE_TEMPLATE}",
    "active_content": f"Template contains active content. {_REPLACE_TEMPLATE}",
    "external_relationship": (
        f"Template contains a disallowed external relationship. {_REPLACE_TEMPLATE}"
    ),
    "required_styles": (
        f"Template is missing required styles or layouts. {_REPLACE_TEMPLATE}"
    ),
    "font_contract": f"Template font contract is invalid. {_REPLACE_TEMPLATE}",
    "engine_unavailable": "Template validation engine is unavailable. Retry later.",
    "engine_timeout": "Template validation timed out. Retry later.",
    "engine_failure": (
        "Template validation failed. Retry later or choose another template."
    ),
}


def upgrade() -> None:
    op.add_column(
        "conversion_jobs",
        sa.Column("error_detail", sa.String(length=64), nullable=True),
    )
    jobs = sa.table(
        "conversion_jobs", sa.column("error_code"), sa.column("error_message")
    )
    replacements = []
    for code, summary in _TEMPLATE_FAILURE_SUMMARIES.items():
        prefix = f"[{code}] "
        matches = sa.func.substr(jobs.c.error_message, 1, len(prefix)) == prefix
        replacements.append((matches, prefix + summary))
    op.execute(
        jobs.update()
        .where(
            jobs.c.error_code == "template_integrity",
            sa.or_(*(matches for matches, _ in replacements)),
        )
        .values(error_message=sa.case(*replacements))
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
        batch.drop_column("error_detail")
    for _, definition in triggers:
        op.execute(definition)
