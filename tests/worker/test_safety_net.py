"""The safety net: requests that never got a decision run get one; stuck ones are reported."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.memory.queue import InMemoryWorkQueue
from kestrel.adapters.memory.records import InMemoryTicketingSystem
from kestrel.domain.models import RequestType
from kestrel.domain.queue import DECIDE, JobState, RetryPolicy, decide_key
from kestrel.domain.requests import NewRequest, RequestKind, RequestStatus
from kestrel.worker.safety_net import sweep
from tests.factories import line, request

START = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
AFTER = timedelta(minutes=2)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(START)


@pytest.fixture
def ticketing(clock: FixedClock) -> InMemoryTicketingSystem:
    return InMemoryTicketingSystem(clock)


@pytest.fixture
def queue(clock: FixedClock) -> InMemoryWorkQueue:
    return InMemoryWorkQueue(clock, RetryPolicy(max_attempts=1, base_delay_s=1.0, max_delay_s=1.0))


def open_request(
    ticketing: InMemoryTicketingSystem, key: str, kind: RequestKind = RequestKind.EQUIPMENT
) -> str:
    new = NewRequest(
        employee_id="KES-1001",
        conversation_id="conv-1",
        summary="Dock",
        idempotency_key=key,
        request_type=RequestType.IN_BUNDLE_REQUEST,
        request=request(line("DOCK-USBC"), employee_id="KES-1001")
        if kind is RequestKind.EQUIPMENT
        else None,
        kind=kind,
    )
    return ticketing.create(new).request_number


def test_a_request_without_a_job_gets_one(ticketing, queue, clock) -> None:  # type: ignore[no-untyped-def]
    number = open_request(ticketing, "k1")
    clock.advance(AFTER + timedelta(seconds=1))

    report = sweep(ticketing, queue, clock, older_than=AFTER)

    assert report.enqueued == (number,)
    job = queue.by_key(decide_key(number))
    assert job is not None and job.kind == DECIDE and job.payload == {"request_number": number}


def test_fresh_requests_are_left_to_the_api(ticketing, queue, clock) -> None:  # type: ignore[no-untyped-def]
    open_request(ticketing, "k1")

    assert sweep(ticketing, queue, clock, older_than=AFTER).enqueued == ()


def test_running_it_twice_changes_nothing(ticketing, queue, clock) -> None:  # type: ignore[no-untyped-def]
    open_request(ticketing, "k1")
    clock.advance(AFTER * 2)
    sweep(ticketing, queue, clock, older_than=AFTER)

    again = sweep(ticketing, queue, clock, older_than=AFTER)

    assert again.enqueued == () and len(queue.jobs()) == 1


def test_a_failed_run_is_reported_not_retried(ticketing, queue, clock) -> None:  # type: ignore[no-untyped-def]
    number = open_request(ticketing, "k1")
    job = queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
    queue.lease("w1", lease_for=timedelta(seconds=30), limit=1)
    queue.fail(job.job_id, "w1", "boom")
    clock.advance(AFTER * 2)

    report = sweep(ticketing, queue, clock, older_than=AFTER)

    assert report.failed == (number,) and report.enqueued == ()
    assert queue.get(job.job_id).state is JobState.FAILED  # type: ignore[union-attr]


def test_a_finished_run_that_left_the_request_undecided_is_stalled(ticketing, queue, clock) -> None:  # type: ignore[no-untyped-def]
    number = open_request(ticketing, "k1")
    job = queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
    queue.lease("w1", lease_for=timedelta(seconds=30), limit=1)
    queue.complete(job.job_id, "w1")
    ticketing.set_status(number, RequestStatus.CHECKING_POLICY)
    clock.advance(AFTER * 2)

    assert sweep(ticketing, queue, clock, older_than=AFTER).stalled == (number,)


def test_decided_requests_and_diagnostic_tickets_are_ignored(ticketing, queue, clock) -> None:  # type: ignore[no-untyped-def]
    open_request(ticketing, "diag", kind=RequestKind.DIAGNOSTIC)
    clock.advance(AFTER * 2)

    report = sweep(ticketing, queue, clock, older_than=AFTER)

    assert report == type(report)(checked=0, enqueued=(), failed=(), stalled=())
