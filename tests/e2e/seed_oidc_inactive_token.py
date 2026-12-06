"""Seed an isolated final-image fixture at the API-token inactivity boundary."""

import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from markweave.auth.api_tokens import TokenScope
from markweave.auth.models import Role
from markweave.auth.oidc_models import OidcIdentity
from markweave.auth.security import SystemClock
from markweave.config import Settings
from markweave.persistence.api_tokens import SqlApiTokens
from markweave.persistence.oidc import SqlOidcRepository
from markweave.persistence.sql import managed_database_engine, standalone_database_url


@dataclass(frozen=True, slots=True)
class SeedClock:
    time: datetime

    def now(self) -> datetime:
        return self.time


def main(issuer: str, token_path: Path) -> None:
    config = Settings.load()
    if config.standalone_data_directory is not None:
        database_url = standalone_database_url(config.standalone_data_directory)
    elif config.distributed_database_url is not None:
        database_url = config.distributed_database_url.get_secret_value()
    else:
        raise RuntimeError("The test storage profile is incomplete")
    clock = SystemClock()
    prior = clock.now() - timedelta(days=config.oidc_token_inactivity_days)
    identity = OidcIdentity(
        issuer, "fixture-subject", Role.USER, int(prior.timestamp())
    )
    with managed_database_engine(database_url) as engine:
        owner = SqlOidcRepository(engine, SeedClock(prior)).reconcile(identity, None)
        _, token = SqlApiTokens(engine, config, clock).create(
            owner, "OIDC inactivity fixture", frozenset({TokenScope.CONVERSIONS}), 1
        )
    fd = os.open(token_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(token)


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
