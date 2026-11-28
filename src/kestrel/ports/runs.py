"""Ports for a decision run's writes and for usage limits (ADR 0038).

Every method is atomic: it checks and writes under one lock, so two processes (the app and
the MCP server) or two browser tabs can't both change the same request.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from kestrel.domain.ledger import LedgerDraft
from kestrel.domain.requests import (
    DecisionRecord,
    NewRequest,
    RequestRecord,
    RequestStatus,
    Step,
)


@runtime_checkable
class RunStore(Protocol):
    """The writes of one decision run, and a reviewer's decision on it.

    A write to an unknown request raises
    :class:`~kestrel.domain.requests.UnknownRequestError`; a write the request's state no
    longer allows raises :class:`~kestrel.domain.requests.RequestStateError` and changes
    nothing.
    """

    def start(self, new: NewRequest) -> tuple[RequestRecord, bool]:
        """Create the request and start its run, once.

        Returns the request, and False if its idempotency key already had one (the caller
        must not run it again).
        """
        ...

    def flag(self, request_number: str, reason: str, *, by: str) -> RequestRecord:
        """Flag a running request for a reviewer, which escalates it. Repeats change nothing."""
        ...

    def finalise(
        self,
        request_number: str,
        *,
        decision: DecisionRecord,
        steps: Sequence[Step],
        notes: Sequence[str],
        ledger: LedgerDraft,
    ) -> RequestRecord:
        """End the run: decision, steps, notes and ledger row together, once.

        A flagged request can only end escalated. A private request takes no steps.
        """
        ...

    def review(
        self,
        request_number: str,
        *,
        expected: RequestStatus,
        decision: DecisionRecord,
        reviewer_id: str,
        note: str,
        ledger: LedgerDraft,
    ) -> RequestRecord:
        """Write a reviewer's decision if the run has ended and the status is ``expected``."""
        ...

    def unfinished_since_before(self, cutoff: datetime) -> list[RequestRecord]:
        """Runs that started before ``cutoff`` (real time) and never ended, oldest first."""
        ...


@runtime_checkable
class UsageLog(Protocol):
    """What each employee used, for the rate limit and the daily spend cap."""

    def try_use(self, employee_id: str, kind: str, *, limit: int, since: datetime) -> bool:
        """Record one use unless the employee already made ``limit`` of this kind since then."""
        ...

    def add_cost(self, employee_id: str, usd: float) -> None:
        """Record model spend."""
        ...

    def cost_since(self, since: datetime) -> float:
        """Model spend by everyone since then, in US dollars."""
        ...
