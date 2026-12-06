"""Exercise MCP over stdio with the distributed HTTP service and real storage."""

import os
from pathlib import Path

import pytest

from tests.integration.test_mcp_http import exercise_mcp, make_settings


@pytest.mark.integration
@pytest.mark.requires_postgres
@pytest.mark.requires_s3
def test_mcp_distributed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MARKWEAVE_API_TOKEN", raising=False)
    exercise_mcp(
        make_settings(
            storage_profile="distributed",
            distributed_database_url=os.environ["MARKWEAVE_TEST_POSTGRES_URL"],
            s3_bucket=os.environ["MARKWEAVE_TEST_S3_BUCKET"],
            s3_endpoint_url=os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
            s3_region=os.environ["MARKWEAVE_TEST_S3_REGION"],
            s3_access_key_id=os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
            s3_secret_access_key=os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
        ),
        tmp_path,
    )
