"""Real PostgreSQL HTML and ODT output persistence and migration contracts."""

import os

import pytest

from markweave.persistence.migrations import upgrade_database
from markweave.persistence.sql import managed_database_engine
from tests.document_output_repository_contracts import (
    exercise_document_output_repository,
)


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_document_output_contract():
    with managed_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]) as engine:
        upgrade_database(engine)
        exercise_document_output_repository(engine)
