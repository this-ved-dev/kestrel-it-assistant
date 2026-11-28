"""Contract for the WorkQueue port: leases, a concurrency limit, retries and idempotency.

Every adapter passes this suite unchanged, on a fixed clock moved by hand.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.memory.queue import InMemoryWorkQueue
from kestrel.adapters.sqlite.queue import SqliteWorkQueue
from kestrel.domain.queue import JobState, LeaseLostError, RetryPolicy
from kestrel.ports.queue import WorkQueue

START = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
POLICY = RetryPolicy(max_attempts=3, base_delay_s=10.0, max_delay_s=60.0)
LEASE = timedelta(seconds=30)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(START)


@pytest.fixture(params=["memory", "sqlite"])
def make(
    request: pytest.FixtureRequest, tmp_path: Path, clock: FixedClock
) -> Callable[[], WorkQueue]:
    if request.param == "memory":
        queue = InMemoryWorkQueue(clock, POLICY)
        return lambda: queue
    path = tmp_path / "kestrel.db"
    return lambda: SqliteWorkQueue(path, clock, POLICY)


def test_enqueue_is_idempotent_by_key(make: Callable[[], WorkQueue]) -> None:
    q = make()
    first = q.enqueue("decide", "decide:REQ-000001", {"request_number": "REQ-000001"})

    again = q.enqueue("decide", "decide:REQ-000001", {"request_number": "something else"})

    assert again == first and again.payload == {"request_number": "REQ-000001"}
    assert len(q.jobs()) == 1 and q.by_key("decide:REQ-000001") == first


def test_jobs_are_leased_oldest_first(make: Callable[[], WorkQueue], clock: FixedClock) -> None:
    q = make()
    a = q.enqueue("decide", "a", {})
    clock.advance(timedelta(seconds=1))
    q.enqueue("decide", "b", {})

    leased = q.lease("w1", lease_for=LEASE, limit=5)

    assert leased is not None and leased.job_id == a.job_id
    assert leased.state is JobState.LEASED and leased.lease_owner == "w1"
    assert leased.attempts == 1 and leased.lease_expires_at == START + timedelta(seconds=1) + LEASE


def test_nothing_to_lease(make: Callable[[], WorkQueue]) -> None:
    assert make().lease("w1", lease_for=LEASE, limit=5) is None


def test_the_concurrency_limit(make: Callable[[], WorkQueue]) -> None:
    q = make()
    for key in ("a", "b", "c"):
        q.enqueue("decide", key, {})

    first = q.lease("w1", lease_for=LEASE, limit=2)
    second = q.lease("w2", lease_for=LEASE, limit=2)
    assert first is not None and second is not None
    assert q.lease("w3", lease_for=LEASE, limit=2) is None

    q.complete(first.job_id, "w1")
    assert q.lease("w3", lease_for=LEASE, limit=2) is not None


def test_an_expired_lease_is_taken_over(make: Callable[[], WorkQueue], clock: FixedClock) -> None:
    q = make()
    job = q.enqueue("decide", "a", {})
    assert q.lease("w1", lease_for=LEASE, limit=1) is not None

    clock.advance(LEASE + timedelta(seconds=1))
    taken = q.lease("w2", lease_for=LEASE, limit=1)

    assert taken is not None and taken.job_id == job.job_id
    assert taken.lease_owner == "w2" and taken.attempts == 2
    with pytest.raises(LeaseLostError):
        q.complete(job.job_id, "w1")


def test_a_heartbeat_keeps_the_lease(make: Callable[[], WorkQueue], clock: FixedClock) -> None:
    q = make()
    job = q.enqueue("decide", "a", {})
    q.lease("w1", lease_for=LEASE, limit=1)

    clock.advance(timedelta(seconds=20))
    q.heartbeat(job.job_id, "w1", lease_for=LEASE)
    clock.advance(timedelta(seconds=20))

    assert q.lease("w2", lease_for=LEASE, limit=5) is None
    assert q.complete(job.job_id, "w1").state is JobState.DONE


def test_a_failure_is_retried_after_the_backoff(
    make: Callable[[], WorkQueue], clock: FixedClock
) -> None:
    q = make()
    job = q.enqueue("decide", "a", {})
    q.lease("w1", lease_for=LEASE, limit=1)

    failed = q.fail(job.job_id, "w1", "unavailable: MCP down")

    assert failed.state is JobState.QUEUED and failed.last_error == "unavailable: MCP down"
    assert failed.available_at == START + timedelta(seconds=10) and failed.lease_owner is None
    clock.advance(timedelta(seconds=9))
    assert q.lease("w1", lease_for=LEASE, limit=1) is None
    clock.advance(timedelta(seconds=1))
    assert q.lease("w1", lease_for=LEASE, limit=1) is not None


def test_attempts_run_out(make: Callable[[], WorkQueue], clock: FixedClock) -> None:
    q = make()
    job = q.enqueue("decide", "a", {})
    for _ in range(POLICY.max_attempts):
        leased = q.lease("w1", lease_for=LEASE, limit=1)
        assert leased is not None
        last = q.fail(job.job_id, "w1", "boom")
        clock.advance(timedelta(seconds=60))

    assert last.state is JobState.FAILED and last.attempts == POLICY.max_attempts
    assert q.lease("w1", lease_for=LEASE, limit=1) is None


def test_a_permanent_failure_is_not_retried(make: Callable[[], WorkQueue]) -> None:
    q = make()
    job = q.enqueue("decide", "a", {})
    q.lease("w1", lease_for=LEASE, limit=1)

    assert q.fail(job.job_id, "w1", "not_found", retry=False).state is JobState.FAILED


def test_a_lease_that_expires_on_its_last_attempt_fails(
    make: Callable[[], WorkQueue], clock: FixedClock
) -> None:
    q = make()
    job = q.enqueue("decide", "a", {})
    for _ in range(POLICY.max_attempts - 1):
        q.lease("w1", lease_for=LEASE, limit=1)
        q.fail(job.job_id, "w1", "boom")
        clock.advance(timedelta(seconds=60))
    q.lease("w1", lease_for=LEASE, limit=1)  # the last attempt; the worker dies

    clock.advance(LEASE + timedelta(seconds=1))

    assert q.lease("w2", lease_for=LEASE, limit=1) is None
    found = q.get(job.job_id)
    assert found is not None and found.state is JobState.FAILED
    assert found.last_error is not None and "lease expired" in found.last_error


def test_only_states_asked_for(make: Callable[[], WorkQueue]) -> None:
    q = make()
    q.enqueue("decide", "a", {})
    done = q.enqueue("decide", "b", {})
    q.lease("w1", lease_for=LEASE, limit=5)
    q.lease("w1", lease_for=LEASE, limit=5)
    q.complete(done.job_id, "w1")

    assert [j.key for j in q.jobs({JobState.DONE})] == ["b"]
    assert q.get(999_999) is None and q.by_key("nope") is None


def test_concurrent_workers_never_share_a_job(make: Callable[[], WorkQueue]) -> None:
    q = make()
    for i in range(20):
        q.enqueue("decide", f"k{i}", {"i": str(i)})
    seen: list[int] = []
    lock = threading.Lock()

    def work(owner: str) -> None:
        mine = make()
        while (job := mine.lease(owner, lease_for=LEASE, limit=20)) is not None:
            with lock:
                seen.append(job.job_id)
            mine.complete(job.job_id, owner)

    threads = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(seen) == sorted(j.job_id for j in q.jobs()) and len(set(seen)) == 20
