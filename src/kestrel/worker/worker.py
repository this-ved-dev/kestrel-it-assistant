"""The worker: lease a job, run its handler inside a traced span, then complete or fail it.

- **Concurrency** is the queue's: a lease is refused while ``concurrency`` leases are live,
  across every worker thread or process sharing the queue.
- **Retries:** an error that a retry could fix (a tool or model that is unavailable, or an
  unexpected bug, bounded by the attempt limit) goes back on the queue with backoff. One
  that can't succeed again (not found, forbidden, invalid, conflict, ``PermanentError``)
  fails at once. Handlers are idempotent (idempotency keys on every write), so a retry
  repeats no side effect.
- Nothing a handler raises escapes ``run_once``: the job records it and the loop goes on.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from kestrel.domain.llm import LLMRefusalError, LLMTruncatedError
from kestrel.domain.queue import Job, JobState, LeaseLostError
from kestrel.ports.queue import WorkQueue
from kestrel.ports.tools import ToolCallError
from kestrel.telemetry.setup import correlate

PERMANENT_TOOL_CODES = frozenset({"not_found", "forbidden", "invalid_argument", "conflict"})

type Handler = Callable[[Job], None]


class PermanentError(Exception):
    """A handler failure that retrying can't fix."""


def is_retryable(error: BaseException) -> bool:
    """True if a later attempt might succeed."""
    if isinstance(error, PermanentError | LLMRefusalError | LLMTruncatedError):
        return False
    if isinstance(error, ToolCallError):
        return error.code not in PERMANENT_TOOL_CODES
    return True


@dataclass
class Worker:
    """Runs queued jobs with the handler registered for their kind."""

    queue: WorkQueue
    handlers: Mapping[str, Handler]
    owner: str
    lease_for: timedelta
    concurrency: int
    tracer: trace.Tracer | None = None

    def run_once(self) -> Job | None:
        """Lease and run one job. Returns the job as it ended, or None if none was leased."""
        job = self.queue.lease(self.owner, lease_for=self.lease_for, limit=self.concurrency)
        if job is None:
            return None
        tracer = self.tracer or trace.get_tracer(__name__)
        number = job.payload.get("request_number")
        with (
            correlate(request_number=number),
            tracer.start_as_current_span("worker.job") as span,
        ):
            span.set_attributes(
                {
                    "openinference.span.kind": "CHAIN",
                    "kestrel.job.id": job.job_id,
                    "kestrel.job.kind": job.kind,
                    "kestrel.job.attempt": job.attempts,
                    "kestrel.job.max_attempts": job.max_attempts,
                }
            )
            ended = self._run(job, span)
            span.set_attribute("kestrel.job.outcome", ended.state.value)
            if ended.state is not JobState.DONE:
                span.set_status(Status(StatusCode.ERROR, ended.last_error or ""))
            return ended

    def run(self, stop: threading.Event, *, idle_s: float = 0.5) -> None:
        """Run jobs until ``stop`` is set, waiting ``idle_s`` when there is nothing to do."""
        while not stop.is_set():
            if self.run_once() is None:
                stop.wait(idle_s)

    def _run(self, job: Job, span: trace.Span) -> Job:
        handler = self.handlers.get(job.kind)
        if handler is None:
            return self.queue.fail(
                job.job_id, self.owner, f"no handler for {job.kind!r}", retry=False
            )
        try:
            handler(job)
        except LeaseLostError:
            raise  # another worker owns it now; nothing of ours to record
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
            span.record_exception(exc)
            return self.queue.fail(
                job.job_id, self.owner, f"{type(exc).__name__}: {exc}", retry=is_retryable(exc)
            )
        return self.queue.complete(job.job_id, self.owner)
