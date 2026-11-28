"""Work-queue rules: job states, retry backoff and job keys. Pure; the adapters store jobs.

A job is leased by one worker at a time for a fixed period. If the worker dies, the lease
expires and another worker takes the job over (one more attempt). Failures are retried
with exponential backoff until the attempts run out; errors that can't succeed on a retry
fail at once. Enqueueing is idempotent by key, so a retried submit or the safety net
never starts a second run for the same request.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum

DECIDE = "decide"


def decide_key(request_number: str) -> str:
    """The idempotency key of a request's decision run: one per request."""
    return f"{DECIDE}:{request_number}"


class JobState(StrEnum):
    """Where a job is."""

    QUEUED = "queued"
    LEASED = "leased"
    DONE = "done"
    FAILED = "failed"


class LeaseLostError(Exception):
    """The worker no longer holds the job's lease (it expired and was taken over)."""


@dataclass(frozen=True)
class RetryPolicy:
    """How often and how soon a failed job is retried.

    Raises:
        ValueError: On fewer than one attempt or delays that don't make sense.
    """

    max_attempts: int
    base_delay_s: float
    max_delay_s: float

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.base_delay_s < 0 or self.max_delay_s < self.base_delay_s:
            raise ValueError("need 0 <= base_delay_s <= max_delay_s")

    def delay(self, attempt: int) -> timedelta:
        """Wait before the retry that follows failed attempt ``attempt`` (1-based)."""
        return timedelta(seconds=min(self.base_delay_s * 2 ** (attempt - 1), self.max_delay_s))


@dataclass(frozen=True)
class Job:
    """One unit of background work.

    Attributes:
        job_id: Store-assigned ID.
        kind: Which handler runs it, e.g. ``"decide"``.
        key: Idempotency key, unique across jobs.
        payload: String arguments for the handler (a request number, never content).
        state: Queued, leased, done or failed.
        attempts: Leases taken so far.
        max_attempts: Attempts allowed.
        available_at: Not leased before this (the retry backoff).
        lease_owner: The worker holding the lease.
        lease_expires_at: When the lease lapses unless renewed.
        last_error: The last failure, as ``"Type: message"``.
        created_at: When it was enqueued.
    """

    job_id: int
    kind: str
    key: str
    payload: Mapping[str, str]
    state: JobState
    attempts: int
    max_attempts: int
    available_at: datetime
    lease_owner: str | None
    lease_expires_at: datetime | None
    last_error: str | None
    created_at: datetime

    def leasable(self, now: datetime) -> bool:
        """Queued and past its backoff, or leased with a lapsed lease."""
        if self.state is JobState.QUEUED:
            return self.available_at <= now
        return self.state is JobState.LEASED and self.lease_expired(now)

    def lease_expired(self, now: datetime) -> bool:
        """True for a leased job whose lease has lapsed."""
        return self.lease_expires_at is not None and self.lease_expires_at <= now

    def lapsed_for_good(self, now: datetime) -> bool:
        """A lease that lapsed on the last attempt: the job fails instead of being retried."""
        return (
            self.state is JobState.LEASED
            and self.lease_expired(now)
            and self.attempts >= self.max_attempts
        )

    def expired(self) -> Job:
        """This job, failed because its lease lapsed on the last attempt."""
        return replace(
            self,
            state=JobState.FAILED,
            lease_owner=None,
            lease_expires_at=None,
            last_error=f"lease expired on attempt {self.attempts} of {self.max_attempts}",
        )

    def holds(self, owner: str, now: datetime) -> bool:
        """True if ``owner`` holds a live lease on the job."""
        return (
            self.state is JobState.LEASED
            and self.lease_owner == owner
            and not self.lease_expired(now)
        )
