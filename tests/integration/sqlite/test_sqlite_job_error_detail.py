"""SQLite job error detail persistence and backfill."""

from pathlib import Path

import pytest

from markweave.persistence.sql import managed_database_engine, standalone_database_url
from tests.job_error_detail_contract import exercise_job_error_detail_contract


@pytest.mark.integration
@pytest.mark.light_coverage
def test_sqlite_job_error_detail_contract(tmp_path: Path) -> None:
    with managed_database_engine(standalone_database_url(tmp_path)) as engine:
        exercise_job_error_detail_contract(engine)
