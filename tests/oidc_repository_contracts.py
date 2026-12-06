"""Shared database contract for ordering verified OIDC decisions."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from markweave.auth.models import Role
from markweave.auth.oidc_models import (
    OidcIdentity,
    OidcLoginError,
    OidcUserInfoConflict,
)
from markweave.persistence.oidc import SqlOidcRepository
from markweave.persistence.schema import ExternalIdentityRow
from markweave.persistence.sql import SqlUserRepository

WAIT_SECONDS = 10


def exercise_oidc_refusal_before_provisioning(repository: SqlOidcRepository) -> None:
    candidate = OidcIdentity("https://idp.example.test", uuid4().hex, Role.ADMIN, 10)
    read = Event()
    refused = Event()

    def delayed_login() -> None:
        version = repository.claim_version(candidate.issuer, candidate.subject)
        read.set()
        assert refused.wait(WAIT_SECONDS)
        with pytest.raises(OidcUserInfoConflict):
            repository.reconcile(replace(candidate, userinfo_version=version), None)

    with ThreadPoolExecutor(max_workers=1) as workers:
        delayed = workers.submit(delayed_login)
        try:
            assert read.wait(WAIT_SECONDS)
            with pytest.raises(OidcLoginError) as caught:
                repository.reconcile(
                    replace(candidate, role=Role.USER, admitted=False), None
                )
            assert type(caught.value) is OidcLoginError
        finally:
            refused.set()
        delayed.result(timeout=WAIT_SECONDS)
    with pytest.raises(OidcLoginError):
        repository.reconcile(candidate, None)
    assert repository.claim_version(candidate.issuer, candidate.subject) == 1
    with Session(repository.engine) as database:
        refusal = database.get(
            ExternalIdentityRow, (candidate.issuer, candidate.subject)
        )
        assert refusal is not None
        assert refusal.user_id is None
        assert not refusal.last_admitted

    next_login = replace(candidate, issued_at=11)
    user = repository.reconcile(next_login, None)
    assert user.role is Role.ADMIN
    accounts = SqlUserRepository(repository.engine)
    accounts.update_security(user.id, active=False)
    with pytest.raises(OidcLoginError):
        repository.reconcile(next_login, None)
    accounts.update_security(user.id, active=True)
    with pytest.raises(OidcLoginError):
        repository.reconcile(next_login, None)
    assert repository.reconcile(replace(candidate, issued_at=12), None).id == user.id


def exercise_oidc_downgrade_on_userinfo_conflict(repository: SqlOidcRepository) -> None:
    candidate = OidcIdentity("https://idp.example.test", uuid4().hex, Role.ADMIN, 10)
    admin = repository.reconcile(candidate, None)
    users = SqlUserRepository(repository.engine)
    read = Event()
    updated = Event()

    def delayed_downgrade() -> None:
        version = repository.claim_version(candidate.issuer, candidate.subject)
        read.set()
        assert updated.wait(WAIT_SECONDS)
        with pytest.raises(OidcUserInfoConflict):
            repository.reconcile(
                replace(
                    candidate, role=Role.USER, issued_at=12, userinfo_version=version
                ),
                None,
            )

    with ThreadPoolExecutor(max_workers=1) as workers:
        delayed = workers.submit(delayed_downgrade)
        try:
            assert read.wait(WAIT_SECONDS)
            current = repository.reconcile(replace(candidate, issued_at=11), None)
            assert current.role is Role.ADMIN
        finally:
            updated.set()
        delayed.result(timeout=WAIT_SECONDS)
    downgraded = users.get_by_id(admin.id)
    assert downgraded is not None
    assert downgraded.role is Role.USER
    assert downgraded.auth_version == admin.auth_version + 1
    assert downgraded.last_sso_at == current.last_sso_at
    with pytest.raises(OidcLoginError):
        repository.reconcile(replace(candidate, issued_at=12), None)

    promoted = repository.reconcile(replace(candidate, issued_at=13), None)
    promoted_decision = repository.claim_version(candidate.issuer, candidate.subject)
    for older in (
        replace(candidate, issued_at=12, role=Role.USER),
        replace(candidate, issued_at=12, role=Role.USER, admitted=False),
    ):
        with pytest.raises(OidcLoginError):
            repository.reconcile(older, None)
    assert users.get_by_id(admin.id) == promoted
    with Session(repository.engine) as database:
        decision = database.get(
            ExternalIdentityRow, (candidate.issuer, candidate.subject)
        )
        assert decision is not None
        assert decision.claim_version == promoted_decision
        assert decision.last_role == Role.ADMIN.value
        assert decision.last_admitted
        assert decision.last_issued_at == 13
