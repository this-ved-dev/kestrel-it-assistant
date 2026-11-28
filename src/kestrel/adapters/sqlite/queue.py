"""The work queue in SQLite: one table; every change runs under the database write lock.

Each operation opens its own connection, so workers in other threads or processes can
share the file. Leasing reads the open jobs and writes the lease inside one
``BEGIN IMMEDIATE`` transaction, so two workers can never lease the same job. The lease
rules themselves are the domain's (``Job.leasable`` and friends), shared with the memory
adapter.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kestrel.adapters.sqlite.records import connect
from kestrel.domain.queue import Job, JobState, LeaseLostError, RetryPolicy
from kestrel.ports.clock import Clock

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_queue (
    job_id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    key TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    max_attempts INTEGER NOT NULL,
    available_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS work_queue_open ON work_queue (state);
"""
_OPEN = (JobState.QUEUED.value, JobState.LEASED.value)


class SqliteWorkQueue:
    """The ``work_queue`` table in the records database."""

    def __init__(self, path: Path, clock: Clock, policy: RetryPolicy) -> None:
        self._path = path
        self._clock = clock
        self._policy = policy
        with connect(path) as conn:
            conn.executescript(SCHEMA)

    def enqueue(self, kind: str, key: str, payload: Mapping[str, str]) -> Job:
        """Add a job unless the key exists."""
        with self._locked() as conn:
            now = _iso(self._clock.now())
            conn.execute(
                "INSERT OR IGNORE INTO work_queue (kind, key, payload, state, attempts,"
                " max_attempts, available_at, created_at) VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                (kind, key, json.dumps(dict(payload), sort_keys=True), JobState.QUEUED.value,
                 self._policy.max_attempts, now, now),
            )  # fmt: skip
            return _job(conn.execute("SELECT * FROM work_queue WHERE key = ?", (key,)).fetchone())

    def lease(self, owner: str, *, lease_for: timedelta, limit: int) -> Job | None:
        """Lease the oldest available job within the limit."""
        with self._locked() as conn:
            now = self._clock.now()
            rows = conn.execute(
                f"SELECT * FROM work_queue WHERE state IN ({', '.join('?' * len(_OPEN))})", _OPEN
            )
            jobs = []
            for job in map(_job, rows):
                if job.lapsed_for_good(now):
                    _save(conn, job.expired())
                else:
                    jobs.append(job)
            live = sum(1 for j in jobs if j.state is JobState.LEASED and not j.lease_expired(now))
            ready = sorted(
                (j for j in jobs if j.leasable(now)), key=lambda j: (j.available_at, j.job_id)
            )
            if live >= limit or not ready:
                return None
            job = replace(
                ready[0],
                state=JobState.LEASED,
                attempts=ready[0].attempts + 1,
                lease_owner=owner,
                lease_expires_at=now + lease_for,
            )
            _save(conn, job)
            return job

    def heartbeat(self, job_id: int, owner: str, *, lease_for: timedelta) -> Job:
        """Extend the lease."""
        return self._change(
            job_id, owner, lambda j, now: replace(j, lease_expires_at=now + lease_for)
        )

    def complete(self, job_id: int, owner: str) -> Job:
        """Mark it done."""
        return self._change(
            job_id,
            owner,
            lambda j, _now: replace(
                j, state=JobState.DONE, lease_owner=None, lease_expires_at=None
            ),
        )

    def fail(self, job_id: int, owner: str, error: str, *, retry: bool = True) -> Job:
        """Retry after the backoff, or fail for good."""

        def change(job: Job, now: datetime) -> Job:
            cleared = replace(job, lease_owner=None, lease_expires_at=None, last_error=error)
            if retry and job.attempts < job.max_attempts:
                return replace(
                    cleared,
                    state=JobState.QUEUED,
                    available_at=now + self._policy.delay(job.attempts),
                )
            return replace(cleared, state=JobState.FAILED)

        return self._change(job_id, owner, change)

    def get(self, job_id: int) -> Job | None:
        """One job."""
        with connect(self._path) as conn:
            row = conn.execute("SELECT * FROM work_queue WHERE job_id = ?", (job_id,)).fetchone()
            return _job(row) if row else None

    def by_key(self, key: str) -> Job | None:
        """The job with this key."""
        with connect(self._path) as conn:
            row = conn.execute("SELECT * FROM work_queue WHERE key = ?", (key,)).fetchone()
            return _job(row) if row else None

    def jobs(self, states: Collection[JobState] | None = None) -> list[Job]:
        """Jobs in the given states, oldest first."""
        with connect(self._path) as conn:
            rows = conn.execute("SELECT * FROM work_queue ORDER BY job_id").fetchall()
        return [j for j in map(_job, rows) if states is None or j.state in states]

    def _change(self, job_id: int, owner: str, change: Callable[[Job, datetime], Job]) -> Job:
        with self._locked() as conn:
            now = self._clock.now()
            row = conn.execute("SELECT * FROM work_queue WHERE job_id = ?", (job_id,)).fetchone()
            job = _job(row) if row else None
            if job is None or not job.holds(owner, now):
                raise LeaseLostError(f"{owner} does not hold job {job_id}")
            changed = change(job, now)
            _save(conn, changed)
            return changed

    @contextmanager
    def _locked(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self._path)
        conn.isolation_level = None  # explicit transactions
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


def _when(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _job(row: sqlite3.Row) -> Job:
    available, created = _when(row["available_at"]), _when(row["created_at"])
    assert available is not None and created is not None  # NOT NULL columns
    return Job(
        job_id=row["job_id"],
        kind=row["kind"],
        key=row["key"],
        payload=json.loads(row["payload"]),
        state=JobState(row["state"]),
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        available_at=available,
        lease_owner=row["lease_owner"],
        lease_expires_at=_when(row["lease_expires_at"]),
        last_error=row["last_error"],
        created_at=created,
    )


def _save(conn: sqlite3.Connection, job: Job) -> None:
    conn.execute(
        "UPDATE work_queue SET state = ?, attempts = ?, available_at = ?, lease_owner = ?,"
        " lease_expires_at = ?, last_error = ? WHERE job_id = ?",
        (job.state.value, job.attempts, _iso(job.available_at), job.lease_owner,
         _iso(job.lease_expires_at) if job.lease_expires_at else None, job.last_error, job.job_id),
    )  # fmt: skip
