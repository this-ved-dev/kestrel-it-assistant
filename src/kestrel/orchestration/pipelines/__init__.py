"""The pipelines a route can go to, and what each returns (plan, Request taxonomy)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kestrel.domain.gate import GateResult
from kestrel.domain.models import CardType, EscalationReason, Outcome


@dataclass(frozen=True)
class PipelineResult:
    """What a pipeline did, for the graph to write back, pause or reply with.

    Attributes:
        pipeline: The pipeline's name (``PIPELINE_FOR``).
        strategy: How it decided, e.g. ``"rules-first"`` or ``"lookup"``.
        outcome: Answer, clarify, approve, deny or escalate.
        card: The employee card to show.
        clauses: Section IDs behind the result.
        reasons: Escalation reasons, if escalated.
        next_steps: Clauses that offer a way forward after a denial.
        text: The card's message (an answer, or a fixed sentence).
        data: The card's structured data (the tool output it was built from).
        gate: The policy gate's result, for pipelines that propose a decision.
        cost_usd: Model spend for this pipeline run.
    """

    pipeline: str
    strategy: str
    outcome: Outcome
    card: CardType
    clauses: tuple[str, ...] = ()
    reasons: tuple[EscalationReason, ...] = ()
    next_steps: tuple[str, ...] = ()
    text: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)
    gate: GateResult | None = None
    cost_usd: float = 0.0
