"""The worker: lease a job, run its handler in a traced span, complete, retry or fail it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.memory.queue import InMemoryWorkQueue
from kestrel.domain.llm import LLMUnavailableError
from kestrel.domain.queue import Job, JobState, RetryPolicy
from kestrel.ports.tools import ToolCallError
from kestrel.telemetry.setup import build_tracer_provider
from kestrel.worker.worker import PermanentError, Worker, is_retryable

START = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(START)


@pytest.fixture
def queue(clock: FixedClock) -> InMemoryWorkQueue:
    return InMemoryWorkQueue(clock, RetryPolicy(max_attempts=2, base_delay_s=5.0, max_delay_s=5.0))


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


def worker(queue: InMemoryWorkQueue, spans: InMemorySpanExporter, handler) -> Worker:  # type: ignore[no-untyped-def]
    provider = build_tracer_provider(project_name="t", environment="test", exporter=spans)
    return Worker(
        queue=queue,
        handlers={"decide": handler},
        owner="w1",
        lease_for=timedelta(seconds=60),
        concurrency=2,
        tracer=provider.get_tracer("worker"),
    )


def test_a_job_is_run_and_completed(queue: InMemoryWorkQueue, spans: InMemorySpanExporter) -> None:
    ran: list[Job] = []
    queue.enqueue("decide", "decide:REQ-000001", {"request_number": "REQ-000001"})

    done = worker(queue, spans, ran.append).run_once()

    assert done is not None and done.state is JobState.DONE and len(ran) == 1
    (span,) = [s for s in spans.get_finished_spans() if s.name == "worker.job"]
    attributes = dict(span.attributes or {})
    assert (
        attributes["kestrel.job.kind"] == "decide" and attributes["kestrel.job.outcome"] == "done"
    )
    assert attributes["kestrel.request_number"] == "REQ-000001"  # correlated
    assert attributes["kestrel.job.attempt"] == 1


def test_nothing_to_do(queue: InMemoryWorkQueue, spans: InMemorySpanExporter) -> None:
    assert worker(queue, spans, lambda job: None).run_once() is None


def test_a_transient_error_is_retried(
    queue: InMemoryWorkQueue, spans: InMemorySpanExporter, clock: FixedClock
) -> None:
    calls: list[int] = []

    def flaky(job: Job) -> None:
        calls.append(job.attempts)
        if len(calls) == 1:
            raise ToolCallError("unavailable", "MCP server is down")

    queue.enqueue("decide", "k", {})
    w = worker(queue, spans, flaky)

    first = w.run_once()
    assert first is not None and first.state is JobState.QUEUED
    assert first.last_error == "ToolCallError: [unavailable] MCP server is down"
    clock.advance(timedelta(seconds=5))
    second = w.run_once()

    assert second is not None and second.state is JobState.DONE and calls == [1, 2]


def test_a_permanent_error_fails_at_once(
    queue: InMemoryWorkQueue, spans: InMemorySpanExporter
) -> None:
    def broken(job: Job) -> None:
        raise ToolCallError("not_found", "No request REQ-000009.")

    queue.enqueue("decide", "k", {})

    failed = worker(queue, spans, broken).run_once()

    assert failed is not None and failed.state is JobState.FAILED and failed.attempts == 1
    (span,) = [s for s in spans.get_finished_spans() if s.name == "worker.job"]
    assert dict(span.attributes or {})["kestrel.job.outcome"] == "failed"
    assert span.status.status_code.name == "ERROR"


def test_an_unknown_kind_fails_without_running(
    queue: InMemoryWorkQueue, spans: InMemorySpanExporter
) -> None:
    queue.enqueue("teleport", "k", {})

    failed = worker(queue, spans, lambda job: None).run_once()

    assert failed is not None and failed.state is JobState.FAILED
    assert failed.last_error is not None and "no handler" in failed.last_error


def test_a_crash_inside_the_handler_never_escapes(
    queue: InMemoryWorkQueue, spans: InMemorySpanExporter
) -> None:
    def crash(job: Job) -> None:
        raise RuntimeError("bug")

    queue.enqueue("decide", "k", {})

    result = worker(queue, spans, crash).run_once()

    assert result is not None and result.state is JobState.QUEUED  # retried, bounded


@pytest.mark.parametrize(
    ("error", "retry"),
    [
        (ToolCallError("unavailable", "x"), True),
        (ToolCallError("internal", "x"), True),
        (ToolCallError("not_found", "x"), False),
        (ToolCallError("forbidden", "x"), False),
        (ToolCallError("invalid_argument", "x"), False),
        (ToolCallError("conflict", "x"), False),
        (LLMUnavailableError("throttled"), True),
        (PermanentError("no"), False),
        (RuntimeError("bug"), True),
    ],
)
def test_what_is_retried(error: Exception, retry: bool) -> None:
    assert is_retryable(error) is retry


def test_the_concurrency_limit_is_passed_to_the_queue(
    queue: InMemoryWorkQueue, spans: InMemorySpanExporter
) -> None:
    for key in ("a", "b", "c"):
        queue.enqueue("decide", key, {})
    held = [queue.lease("other", lease_for=timedelta(seconds=60), limit=5) for _ in range(2)]
    assert all(held)

    assert worker(queue, spans, lambda job: None).run_once() is None  # 2 running, limit 2
