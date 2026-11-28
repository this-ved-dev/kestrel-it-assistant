"""The safety net: a sweep that makes sure every submitted request gets a decision run.

The API enqueues a decision run when a request is submitted. If that enqueue never
happened (a crash between creating the request and enqueueing), the request would wait
forever. The sweep finds open equipment requests older than ``older_than`` and:

- enqueues a run for any without a job (idempotent: the key is per request)
- reports, but never re-runs, any whose job failed for good: a person looks at those
- reports any whose job finished but left the request undecided ("stalled")

Run it on a schedule or by hand: ``uv run python scripts/safety_net.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from kestrel.domain.queue import DECIDE, JobState, decide_key
from kestrel.domain.requests import RequestKind, RequestStatus
from kestrel.ports.clock import Clock
from kestrel.ports.queue import WorkQueue
from kestrel.ports.records import TicketingSystem

UNDECIDED = (RequestStatus.RECEIVED, RequestStatus.CHECKING_POLICY)


@dataclass(frozen=True)
class SweepReport:
    """What one sweep found and did."""

    checked: int
    enqueued: tuple[str, ...]
    failed: tuple[str, ...]
    stalled: tuple[str, ...]


def sweep(
    ticketing: TicketingSystem, queue: WorkQueue, clock: Clock, *, older_than: timedelta
) -> SweepReport:
    """Check every undecided equipment request older than ``older_than``."""
    cutoff = clock.now() - older_than
    checked = 0
    enqueued: list[str] = []
    failed: list[str] = []
    stalled: list[str] = []
    for record in ticketing.list_by_status(UNDECIDED):
        if record.kind is not RequestKind.EQUIPMENT or record.created_at > cutoff:
            continue
        checked += 1
        number = record.request_number
        job = queue.by_key(decide_key(number))
        if job is None:
            queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
            enqueued.append(number)
        elif job.state is JobState.FAILED:
            failed.append(number)
        elif job.state is JobState.DONE:
            stalled.append(number)
    return SweepReport(checked, tuple(enqueued), tuple(failed), tuple(stalled))
