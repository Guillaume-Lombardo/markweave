"""Stable job-domain failures without document or infrastructure details."""

LEASE_RECOVERY_EXHAUSTED = "lease_recovery_exhausted"
LEASE_RECOVERY_EXHAUSTED_MESSAGE = (
    "Conversion could not resume after repeated interruptions."
)


class JobError(RuntimeError):
    """Base class for expected job workflow failures."""


class JobNotFoundError(JobError, LookupError):
    """A visible job does not exist."""


class JobConflictError(JobError):
    """An idempotency key or state transition conflicts."""


class JobRequestError(JobError, ValueError):
    """A conversion request violates the stable input contract."""


class JobUserQuotaExceededError(JobError):
    """The owner already has the configured number of active jobs."""


class JobQueueCapacityExceededError(JobError):
    """The global persistent queue has reached its configured capacity."""


class JobLeaseLostError(JobError):
    """A worker no longer owns the claimed job lease."""


class JobRepositoryError(JobError):
    """Sanitized persistent queue failure."""


class JobProcessingCancelled(JobError):
    """The processor observed a durable cancellation request."""
