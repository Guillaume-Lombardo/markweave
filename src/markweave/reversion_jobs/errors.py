"""Stable reverse-job failures without document or infrastructure details."""

from markweave.jobs.errors import LEASE_RECOVERY_EXHAUSTED

REVERSION_LEASE_RECOVERY_EXHAUSTED = LEASE_RECOVERY_EXHAUSTED
REVERSION_LEASE_RECOVERY_EXHAUSTED_MESSAGE = (
    "Reverse conversion could not resume after repeated interruptions."
)


class ReversionJobError(RuntimeError):
    """Base class for expected durable reverse-job failures."""


class ReversionJobConflictError(ReversionJobError):
    """An idempotency key or durable transition conflicts."""


class ReversionJobNotFoundError(ReversionJobError):
    """An owner-bound reverse job does not exist."""


class ReversionJobRequestError(ReversionJobError, ValueError):
    """A reverse-job request violates the stable input contract."""


class ReversionJobUserQuotaExceededError(ReversionJobError):
    """The owner already has the configured number of active reverse jobs."""


class ReversionQueueCapacityExceededError(ReversionJobError):
    """The shared persistent queue has reached its configured capacity."""


class ReversionJobLeaseLostError(ReversionJobError):
    """A worker no longer owns the exact reverse attempt and lease."""


class ReversionWorkerInterruptedError(ReversionJobError):
    """The supervisor is shutting down before a terminal transition."""


class ReversionProofRequiredError(ReversionJobError):
    """A broker create intent has no matching durable termination proof."""


class ReversionJobRepositoryError(ReversionJobError):
    """Sanitized reverse queue persistence failure."""


class ReversionJobStorageError(ReversionJobError):
    """Sanitized reverse source or result storage failure."""


class ReversionServiceUnavailableError(ReversionJobError):
    """Reverse HTTP lifecycle configuration is incomplete."""
