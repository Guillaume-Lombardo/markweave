"""Transactional audit for API credential lifecycle and use."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from markweave.auth.api_tokens import TokenAuditOperation
from markweave.persistence.schema import ApiTokenAuditRow, ApiTokenRow

SYSTEM_ID = "00000000-0000-0000-0000-000000000000"


@dataclass(frozen=True, slots=True)
class TokenRequestEvidence:
    request_id: str
    route: str | None
    status: int | None = None
    rate_audit_id: UUID | None = None


def add_token_audit(  # noqa: PLR0913 - explicit immutable audit fields
    database: Session,
    operation: TokenAuditOperation,
    now: datetime,
    *,
    actor_id: str = SYSTEM_ID,
    owner_id: str = SYSTEM_ID,
    target_id: str = SYSTEM_ID,
    admin: bool = False,
    evidence: TokenRequestEvidence | None = None,
) -> None:
    rate_id = evidence.rate_audit_id if evidence else None
    values = {
        "id": str(rate_id or uuid4()),
        "actor_id": actor_id,
        "owner_id": owner_id,
        "target_id": target_id,
        "operation": operation.value,
        "administrator_intervention": admin,
        "created_at": now,
        "request_id": evidence.request_id if evidence else None,
        "route": evidence.route if evidence else None,
        "status": evidence.status if evidence else None,
    }
    if rate_id is None:
        database.add(ApiTokenAuditRow(**values))
    else:
        insert = (
            sqlite_insert
            if database.get_bind().dialect.name == "sqlite"
            else postgresql_insert
        )
        database.execute(
            insert(ApiTokenAuditRow)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=[ApiTokenAuditRow.id],
            )
        )


def revoke_user_api_tokens(  # noqa: PLR0913 - explicit lifecycle audit fields
    database: Session,
    owner_id: str,
    actor_id: str,
    now: datetime,
    *,
    admin: bool,
    record_empty: bool = False,
) -> None:
    """Revoke within an existing transaction that locks the account."""
    result = database.execute(
        update(ApiTokenRow)
        .where(ApiTokenRow.owner_id == owner_id, ApiTokenRow.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    if not record_empty and getattr(result, "rowcount", 0) == 0:
        return
    add_token_audit(
        database,
        TokenAuditOperation.REVOKED_ALL,
        now,
        actor_id=actor_id,
        owner_id=owner_id,
        target_id=owner_id,
        admin=admin,
    )
