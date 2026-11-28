"""An in-memory work queue for tests and the offline demo. One lock guards every change."""

from __future__ import annotations

import threading
from collections.abc import Collection, Mapping
from dataclasses import replace
from datetime import timedelta

from kestrel.domain.queue import Job, JobState, LeaseLostError, RetryPolicy
from kestrel.ports.clock import Clock


class InMemoryWorkQueue:
    """Jobs in a dict, ordered by ID."""

    def __init__(self, clock: Clock, policy: RetryPolicy) -> None:
        self._clock = clock
        self._policy = policy
        self._jobs: dict[int, Job] = {}
        self._lock = threading.Lock()

    def enqueue(self, kind: str, key: str, payload: Mapping[str, str]) -> Job:
        """Add a job unless the key exists."""
        with self._lock:
            existing = next((j for j in self._jobs.values() if j.key == key), None)
            if existing is not None:
                return existing
            now = self._clock.now()
            job = Job(
                job_id=len(self._jobs) + 1,
                kind=kind,
                key=key,
                payload=dict(payload),
                state=JobState.QUEUED,
                attempts=0,
                max_attempts=self._policy.max_attempts,
                available_at=now,
                lease_owner=None,
                lease_expires_at=None,
                last_error=None,
                created_at=now,
            )
            self._jobs[job.job_id] = job
            return job

    def lease(self, owner: str, *, lease_for: timedelta, limit: int) -> Job | None:
        """Lease the oldest available job within the limit."""
        with self._lock:
            now = self._clock.now()
            for job in list(self._jobs.values()):
                if job.lapsed_for_good(now):
                    self._jobs[job.job_id] = job.expired()
            live = sum(
                1
                for j in self._jobs.values()
                if j.state is JobState.LEASED and not j.lease_expired(now)
            )
            if live >= limit:
                return None
            ready = sorted(
                (j for j in self._jobs.values() if j.leasable(now)),
                key=lambda j: (j.available_at, j.job_id),
            )
            if not ready:
                return None
            job = replace(
                ready[0],
                state=JobState.LEASED,
                attempts=ready[0].attempts + 1,
                lease_owner=owner,
                lease_expires_at=now + lease_for,
            )
            self._jobs[job.job_id] = job
            return job

    def heartbeat(self, job_id: int, owner: str, *, lease_for: timedelta) -> Job:
        """Extend the lease."""
        with self._lock:
            job = self._held(job_id, owner)
            job = replace(job, lease_expires_at=self._clock.now() + lease_for)
            self._jobs[job_id] = job
            return job

    def complete(self, job_id: int, owner: str) -> Job:
        """Mark it done."""
        with self._lock:
            job = replace(
                self._held(job_id, owner),
                state=JobState.DONE,
                lease_owner=None,
                lease_expires_at=None,
            )
            self._jobs[job_id] = job
            return job

    def fail(self, job_id: int, owner: str, error: str, *, retry: bool = True) -> Job:
        """Retry after the backoff, or fail for good."""
        with self._lock:
            job = self._held(job_id, owner)
            if retry and job.attempts < job.max_attempts:
                job = replace(
                    job,
                    state=JobState.QUEUED,
                    available_at=self._clock.now() + self._policy.delay(job.attempts),
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=error,
                )
            else:
                job = replace(
                    job,
                    state=JobState.FAILED,
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error=error,
                )
            self._jobs[job_id] = job
            return job

    def get(self, job_id: int) -> Job | None:
        """One job."""
        with self._lock:
            return self._jobs.get(job_id)

    def by_key(self, key: str) -> Job | None:
        """The job with this key."""
        with self._lock:
            return next((j for j in self._jobs.values() if j.key == key), None)

    def jobs(self, states: Collection[JobState] | None = None) -> list[Job]:
        """Jobs in the given states, oldest first."""
        with self._lock:
            return [j for j in self._jobs.values() if states is None or j.state in states]

    def _held(self, job_id: int, owner: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None or not job.holds(owner, self._clock.now()):
            raise LeaseLostError(f"{owner} does not hold job {job_id}")
        return job
