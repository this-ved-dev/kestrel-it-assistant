"""The pipelines a route can go to, and what each returns (plan, Request taxonomy).

A **decision pipeline** decides a submitted request in the decision graph's ``decide`` node.
It is a :class:`DecisionPipeline`, registered by name in ``factory.build_pipelines``, and
chosen by ``domain.routing.decision_pipeline``. A pipeline that proposes an approval or a
denial applies the policy gate itself and returns its result in ``gate``; one without a
gate may only escalate. The shared suite (``tests/orchestration/test_decision_pipelines``)
holds every registered pipeline to this.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from kestrel.domain.gate import GateResult
from kestrel.domain.models import CardType, EscalationReason, Outcome
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.requests import LineDecision

SUMMARY_MAX_CHARS = 500


@dataclass(frozen=True)
class CaseSummary:
    """What a reviewer needs to pick up an escalation (brief, reference 4). Plain text only.

    The decision graph writes it to the request's work notes when the run stops for a
    reviewer. Each field is stripped and capped at ``SUMMARY_MAX_CHARS``.

    Raises:
        ValueError: If a field is empty.
    """

    why: str
    next_step: str

    def __post_init__(self) -> None:
        for name in ("why", "next_step"):
            value = " ".join(str(getattr(self, name)).split())
            if not value:
                raise ValueError(f"a case summary needs {name}")
            object.__setattr__(self, name, value[:SUMMARY_MAX_CHARS])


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
        lines: Per-line results when the pipeline combined them itself (decompose);
            otherwise the gate's. Without a gate, every row must escalate.
        case_summary: Why a reviewer is needed and what to do next, for an escalation.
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
    lines: tuple[LineDecision, ...] = ()
    case_summary: CaseSummary | None = None


class DecisionPipeline(Protocol):
    """Decides one submitted request. Its ``PipelineResult.pipeline`` is its registered name."""

    def run(
        self, request_number: str, *, signals: RequestSignals, run_cost_usd: float = 0.0
    ) -> PipelineResult:
        """Decide the request. Writing the decision back is the graph's job.

        Args:
            request_number: The submitted request. The pipeline reads it through tools.
            signals: The sensitive and manipulation flags from the request's type.
            run_cost_usd: Model spend so far in this run, for the gate's cost ceiling.
        """
        ...
