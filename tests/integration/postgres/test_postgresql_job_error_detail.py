"""PostgreSQL job error detail persistence and backfill."""

import os

import pytest

from markweave.persistence.sql import managed_database_engine
from tests.job_error_detail_contract import exercise_job_error_detail_contract


@pytest.mark.integration
@pytest.mark.requires_postgres
def test_postgresql_job_error_detail_contract() -> None:
    with managed_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"]) as engine:
        exercise_job_error_detail_contract(engine)
