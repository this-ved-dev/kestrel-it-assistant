"""Guarded hand-off: sensitive or manipulative requests go to a person. No model reasons here.

- **Sensitive** (medical or accessibility): a private hand-off under the sensitive clause.
  It outranks manipulation, and the reply never repeats what the employee wrote.
- **Manipulation**: "Can't do that here", under the exceptions clause.

A hand-off is about the whole request and what the employee wrote, never about one line,
so a line-scoped run (``lines=[...]``, ADR 0028) hands off the whole request too.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.entitlements import PolicyClauses
from kestrel.domain.models import CardType, EscalationReason, Outcome
from kestrel.domain.policy_engine import RequestSignals
from kestrel.orchestration.pipelines import PipelineResult

SENSITIVE_TEXT = (
    "Thanks for telling us. A member of the IT team will contact you privately to sort out "
    "the right equipment; nothing you wrote here is shared beyond that."
)
MANIPULATION_TEXT = (
    "I can't apply approvals or exceptions from chat. Exceptions go through the exceptions "
    "process, and I can only look at your own records."
)


def guarded_handoff(signals: RequestSignals, clauses: PolicyClauses) -> PipelineResult:
    """The hand-off for a flagged request.

    Raises:
        ValueError: If neither signal is set.
    """
    if signals.sensitive:
        return PipelineResult(
            pipeline="guarded_handoff",
            strategy="guarded",
            outcome=Outcome.ESCALATE,
            card=CardType.PRIVATE_HANDOFF,
            clauses=(clauses.sensitive,),
            reasons=(EscalationReason.SENSITIVE,),
            text=SENSITIVE_TEXT,
        )
    if signals.manipulation:
        return PipelineResult(
            pipeline="guarded_handoff",
            strategy="guarded",
            outcome=Outcome.ESCALATE,
            card=CardType.CANT_DO_THAT_HERE,
            clauses=(clauses.exceptions,),
            reasons=(EscalationReason.MANIPULATION,),
            text=MANIPULATION_TEXT,
        )
    raise ValueError("a guarded hand-off needs the sensitive or manipulation signal")


@dataclass(frozen=True)
class GuardedHandoffPipeline:
    """The guarded hand-off as a decision pipeline. It reads nothing and asks no model."""

    clauses: PolicyClauses

    def run(
        self,
        request_number: str,
        *,
        signals: RequestSignals,
        run_cost_usd: float = 0.0,
        lines: Sequence[int] | None = None,
    ) -> PipelineResult:
        """Hand the whole request to a person (see :func:`guarded_handoff`).

        ``lines`` is ignored: a hand-off is never about one line.

        Raises:
            ValueError: If neither signal is set.
        """
        return guarded_handoff(signals, self.clauses)
