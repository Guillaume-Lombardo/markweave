"""Composer generation failures survive the distributed persistence boundary."""

import os
from pathlib import Path

import pytest

from markweave.config import Settings
from tests.composer_generation_contract import assert_generation_validation_failure
from tests.functional.test_presentation_api import settings_for


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
def test_raw_html_generation_failure_in_distributed_profile(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        settings_for(tmp_path).model_dump()
        | {
            "storage_profile": "distributed",
            "standalone_data_directory": None,
            "distributed_database_url": os.environ["MARKWEAVE_TEST_POSTGRES_URL"],
            "s3_bucket": os.environ["MARKWEAVE_TEST_S3_BUCKET"],
            "s3_endpoint_url": os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
            "s3_region": os.environ["MARKWEAVE_TEST_S3_REGION"],
            "s3_access_key_id": os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
            "s3_secret_access_key": os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
        }
    )
    assert_generation_validation_failure(settings)
