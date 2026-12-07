"""OIDC admission loss revokes credentials in the distributed profile (T177, M1)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from markweave.app import create_app
from markweave.config import Settings
from markweave.persistence.sql import create_database_engine
from tests.integration.auth.test_oidc import (
    APP,
    ISSUER,
    FixtureIdp,
    exercise_admission_loss_revocation,
    install_fixture_idp,
)
from tests.settings import template_settings

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_postgres,
    pytest.mark.requires_s3,
]


@pytest.fixture
def idp(mocker: MockerFixture) -> FixtureIdp:
    return install_fixture_idp(mocker)


def distributed_settings() -> Settings:
    return Settings(
        **template_settings(
            initial_admin_username="admin",
            initial_admin_password="admin-" + "password",
            argon2_memory_cost=8,
            argon2_time_cost=1,
            storage_profile="distributed",
            distributed_database_url=os.environ["MARKWEAVE_TEST_POSTGRES_URL"],
            s3_bucket=os.environ["MARKWEAVE_TEST_S3_BUCKET"],
            s3_endpoint_url=os.environ["MARKWEAVE_TEST_S3_ENDPOINT_URL"],
            s3_region=os.environ["MARKWEAVE_TEST_S3_REGION"],
            s3_access_key_id=os.environ["MARKWEAVE_TEST_S3_ACCESS_KEY_ID"],
            s3_secret_access_key=os.environ["MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY"],
            conversion_upload_max_bytes=1_000_000,
            conversion_request_max_bytes=1_100_000,
            conversion_retry_after_seconds=1,
            job_result_retention_seconds=3_600,
            public_origin=APP,
            oidc_issuer=ISSUER,
            oidc_client_id="markweave",
            oidc_client_secret="fixture-secret",  # noqa: S106 - test credential
            oidc_admin_groups=["admins"],
            oidc_allowed_groups=["employees"],
            oidc_allow_open_admission=True,
        )
    )


@pytest.mark.parametrize("admin", [False, True])
def test_postgresql_rejected_new_claims_revoke_sessions_and_tokens(
    idp: FixtureIdp, admin: bool
) -> None:
    app = create_app(distributed_settings())
    engine = create_database_engine(os.environ["MARKWEAVE_TEST_POSTGRES_URL"])
    try:
        exercise_admission_loss_revocation(app, engine, idp, admin=admin)
    finally:
        engine.dispose()
        app.state.components.close()
