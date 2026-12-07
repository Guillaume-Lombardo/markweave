"""Add citation styles to the versioned template catalogue."""

from collections.abc import Generator, Sequence
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision: str = "20261206_35"
down_revision: str | None = "20261206_34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


@contextmanager
def _preserve_sqlite_triggers() -> Generator[bool]:
    bind = op.get_bind()
    sqlite = bind.dialect.name == "sqlite"
    # The SQLite table copy drops its triggers. Other integrity triggers also
    # refer to the template table and would prevent the rename during the copy.
    triggers = (
        bind.execute(
            sa.text(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
                "AND sql IS NOT NULL ORDER BY name"
            )
        ).all()
        if sqlite
        else []
    )
    for name, _ in triggers:
        op.execute(f"DROP TRIGGER {bind.dialect.identifier_preparer.quote(name)}")
    yield sqlite
    for _, sql in triggers:
        op.execute(sql)


def _change_kind_constraint(*, allow_csl: bool, sqlite: bool) -> None:
    kinds = "'docx', 'pptx', 'csl'" if allow_csl else "'docx', 'pptx'"
    with op.batch_alter_table(
        "templates", recreate="always" if sqlite else "auto"
    ) as batch:
        batch.drop_constraint("ck_templates_kind", type_="check")
        batch.create_check_constraint("ck_templates_kind", f"kind IN ({kinds})")


def upgrade() -> None:
    with _preserve_sqlite_triggers() as sqlite:
        _change_kind_constraint(allow_csl=True, sqlite=sqlite)
    op.add_column(
        "conversion_jobs",
        sa.Column("citation_style_version_id", sa.String(36), nullable=True),
    )
    op.create_index(
        "ix_conversion_jobs_citation_style_version_id",
        "conversion_jobs",
        ["citation_style_version_id"],
    )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(sa.text("SELECT 1 FROM templates WHERE kind = 'csl' LIMIT 1"))
        .first()
    ):
        raise RuntimeError("Cannot downgrade while CSL styles exist")
    op.drop_index(
        "ix_conversion_jobs_citation_style_version_id", table_name="conversion_jobs"
    )
    with _preserve_sqlite_triggers() as sqlite:
        with op.batch_alter_table(
            "conversion_jobs", recreate="always" if sqlite else "auto"
        ) as batch:
            batch.drop_column("citation_style_version_id")
        _change_kind_constraint(allow_csl=False, sqlite=sqlite)
