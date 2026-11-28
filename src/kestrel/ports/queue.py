"""The work-queue port: leased jobs with a concurrency limit, retries and idempotent keys."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import timedelta
from typing import Protocol

from kestrel.domain.queue import Job, JobState


class WorkQueue(Protocol):
    """Background work for the decision worker (``kestrel.domain.queue`` has the rules)."""

    def enqueue(self, kind: str, key: str, payload: Mapping[str, str]) -> Job:
        """Add a job, or return the existing one with this key unchanged."""
        ...

    def lease(self, owner: str, *, lease_for: timedelta, limit: int) -> Job | None:
        """Lease the oldest available job, unless ``limit`` leases are already live.

        A lapsed lease is taken over as a new attempt; one that lapsed on its last attempt
        fails instead ("lease expired").
        """
        ...

    def heartbeat(self, job_id: int, owner: str, *, lease_for: timedelta) -> Job:
        """Extend a live lease. Raises ``LeaseLostError`` if ``owner`` no longer holds it."""
        ...

    def complete(self, job_id: int, owner: str) -> Job:
        """Mark the job done. Raises ``LeaseLostError`` if ``owner`` no longer holds it."""
        ...

    def fail(self, job_id: int, owner: str, error: str, *, retry: bool = True) -> Job:
        """Record a failure: back to the queue after the backoff, or failed for good.

        Raises ``LeaseLostError`` if ``owner`` no longer holds the lease.
        """
        ...

    def get(self, job_id: int) -> Job | None:
        """One job, or None."""
        ...

    def by_key(self, key: str) -> Job | None:
        """The job with this idempotency key, or None."""
        ...

    def jobs(self, states: Collection[JobState] | None = None) -> list[Job]:
        """Jobs in the given states (all if None), oldest first."""
        ...
