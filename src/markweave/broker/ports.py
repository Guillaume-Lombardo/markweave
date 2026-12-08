"""Runtime and inventory ports for the reverse-isolation broker."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from markweave.broker.models import (
    BrokerPolicy,
    EvidenceDigest,
    ManagedUnit,
    ManagedUnitState,
    ReplayPosition,
    RuntimeIncarnation,
    RuntimeRecoveryBinding,
    TerminationProof,
)
from markweave.broker.reconciliation_protocol import ReconciliationTombstone
from markweave.reversions.models import ReverseAttemptRequest, ReverseAttemptResponse


class BrokerInventory(Protocol):
    """Crash-consistent content-free managed-unit inventory contract."""

    def reserve(self, unit: ManagedUnit, replay: ReplayPosition) -> ManagedUnit:
        """Reserve and advance create high water, idempotent for the exact attempt."""

    def create_sequence_high_watermark(self, principal_id: UUID) -> int:
        """Return durable create high water retained after tombstone deletion."""

    def reconciliation_page(
        self, principal_id: UUID, after_create_sequence: int
    ) -> tuple[int, ReconciliationTombstone | None]:
        """Return high water and at most the next principal-bound tombstone."""

    def discard_reserved(self, unit_id: UUID, *, expected_revision: int) -> bool:
        """Delete only a pre-create reservation while retaining create high water."""

    def get(self, unit_id: UUID) -> ManagedUnit | None: ...

    def find_attempt(
        self, principal_id: UUID, attempt_id: UUID
    ) -> ManagedUnit | None: ...

    def unacknowledged(self, *, limit: int) -> tuple[ManagedUnit, ...]:
        """Return every verified unit including REMOVED proof tombstones."""

    def transition(  # noqa: PLR0913 - explicit persistence transition contract
        self,
        unit_id: UUID,
        *,
        expected_revision: int,
        target: ManagedUnitState,
        evidence: EvidenceDigest | None = None,
        runtime_incarnation: RuntimeIncarnation | None = None,
        runtime_recovery: RuntimeRecoveryBinding | None = None,
    ) -> ManagedUnit:
        """Persist one legal monotonic transition with compare-and-swap fencing."""

    def mark_removed(
        self,
        unit_id: UUID,
        *,
        expected_revision: int,
        removal_evidence: EvidenceDigest,
        proof: TerminationProof,
    ) -> ManagedUnit:
        """Atomically persist REMOVED with its exact retained proof."""

    def get_proof(self, unit_id: UUID) -> TerminationProof | None: ...

    def acknowledge(
        self,
        principal_id: UUID,
        attempt_id: UUID,
        unit_id: UUID,
        proof_id: UUID,
    ) -> bool:
        """Idempotently acknowledge the exact principal-bound retained proof."""

    def mark_acknowledged(
        self,
        principal_id: UUID,
        attempt_id: UUID,
        unit_id: UUID,
        proof_id: UUID,
    ) -> ManagedUnit | None:
        """Durably record worker proof acknowledgement before runtime cleanup."""

    def discard_acknowledged(self, unit_id: UUID, *, expected_revision: int) -> bool:
        """Delete only a durably acknowledged proof tombstone."""


class RuntimeUnit(Protocol):
    """Opaque backend identity for one exact broker-authored unit."""

    @property
    def unit_id(self) -> UUID: ...

    @property
    def attempt_id(self) -> UUID: ...

    @property
    def principal_id(self) -> UUID: ...

    @property
    def incarnation(self) -> RuntimeIncarnation: ...

    @property
    def recovery_binding(self) -> RuntimeRecoveryBinding | None: ...


class IsolationRuntime(Protocol):
    """Backend contract requiring positive exit, emptiness and removal evidence."""

    def prepare(
        self, unit: ManagedUnit, policy: BrokerPolicy
    ) -> RuntimeRecoveryBinding | None:
        """Return recovery material that must be durable before runtime creation."""

    def create(self, unit: ManagedUnit, policy: BrokerPolicy) -> RuntimeUnit:
        """Create only a CREATE_INTENT unit using the fixed image/argument policy."""

    def recover(
        self, unit: ManagedUnit, binding: RuntimeRecoveryBinding
    ) -> RuntimeUnit:
        """Recover one exact creation-time runtime incarnation without mutation."""

    def acknowledge_recovery(
        self, unit: ManagedUnit, binding: RuntimeRecoveryBinding
    ) -> None:
        """Release runtime recovery state after durable worker proof acknowledgement."""

    def stage_request(
        self, runtime_unit: RuntimeUnit, request: ReverseAttemptRequest
    ) -> None:
        """Stage one bounded request into the exact live unit and commit it."""

    def try_collect_response(
        self, runtime_unit: RuntimeUnit, expected_attempt_id: UUID
    ) -> ReverseAttemptResponse | None:
        """Return a bounded result or attempt failure, or None while pending.

        Raise on runtime or identity failures that require broker reconciliation.
        """

    def hard_terminate(self, runtime_unit: RuntimeUnit) -> None:
        """Request termination of the whole stable unit and every descendant."""

    def confirm_exit(self, runtime_unit: RuntimeUnit) -> EvidenceDigest:
        """Return positive runtime-confirmed exit evidence, never PID exit alone."""

    def confirm_empty(self, runtime_unit: RuntimeUnit) -> EvidenceDigest:
        """Return positive stable-unit emptiness evidence, never absence alone."""

    def remove(self, runtime_unit: RuntimeUnit) -> None:
        """Request removal; successful acknowledgement is not proof."""

    def confirm_removed(
        self, runtime_unit: RuntimeUnit, empty_evidence: EvidenceDigest
    ) -> EvidenceDigest:
        """Bind durable empty evidence to bounded post-delete runtime absence."""

    def discover(self, *, limit: int) -> tuple[RuntimeUnit, ...]:
        """Discover broker-labelled units only as supplementary evidence."""

    def recover_create_intent(
        self, unit: ManagedUnit, binding: RuntimeRecoveryBinding
    ) -> RuntimeUnit | None:
        """Recover an exact create whose runtime reply was not committed."""
