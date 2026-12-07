"""Real SQLite HTML and ODT output persistence and migration contracts."""

import pytest

from markweave.persistence.migrations import upgrade_database
from markweave.persistence.sql import managed_database_engine, standalone_database_url
from tests.document_output_repository_contracts import (
    exercise_document_output_repository,
)

pytestmark = pytest.mark.light_coverage


@pytest.mark.integration
def test_sqlite_document_output_contract(tmp_path):
    with managed_database_engine(standalone_database_url(tmp_path)) as engine:
        upgrade_database(engine)
        exercise_document_output_repository(engine)
