"""The pipelines a route can go to, and what each returns (plan, Request taxonomy).

A **decision pipeline** decides a submitted request in the decision graph's ``decide`` node.
It is a :class:`DecisionPipeline`, registered by name in ``factory.build_pipelines``, and
chosen by ``domain.routing.decision_pipeline``. A pipeline that proposes an approval or a
denial applies the policy gate itself and returns its result in ``gate``; one without a
gate may only escalate. The shared suite (``tests/orchestration/test_decision_pipelines``)
holds every registered pipeline to this.

A run can be **line-scoped** (``lines=[...]``, ADR 0028; no caller since ADR 0035): a
caller gives a sub-pipeline some lines of a multi-item request and keeps the request-level
checks (employee record, delivery, the cost threshold) for itself. The pipeline then decides only
those lines, its gate's rows come back in the order of ``lines``, and a model pipeline sees
only those lines in its request context (:func:`scope`, :func:`scoped_request`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from kestrel.domain.gate import GateResult
from kestrel.domain.models import CardType, EscalationReason, Outcome
from kestrel.domain.policy_engine import Evaluation, RequestSignals, line_scoped
from kestrel.domain.requests import LineDecision

SUMMARY_MAX_CHARS = 500
LINE_SCOPE_NOTE = (
    "Only the lines listed here are being decided in this run. The request's other lines, "
    "its total and the employee-record checks are decided separately."
)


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
        lines: Per-line results when the pipeline combined them itself;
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
        self,
        request_number: str,
        *,
        signals: RequestSignals,
        run_cost_usd: float = 0.0,
        lines: Sequence[int] | None = None,
    ) -> PipelineResult:
        """Decide the request. Writing the decision back is the graph's job.

        Args:
            request_number: The submitted request. The pipeline reads it through tools.
            signals: The sensitive and manipulation flags from the request's type.
            run_cost_usd: Model spend so far in this run, for the gate's cost ceiling.
            lines: Decide only these request lines (indexes), leaving the request-level
                checks out (ADR 0028). None decides the whole request.
        """
        ...


def scope(
    view: Mapping[str, Any], evaluation: Evaluation, lines: Sequence[int] | None
) -> tuple[Mapping[str, Any], Evaluation]:
    """The ``check_policy`` result and evaluation a run decides: all of it, or ``lines``.

    A line-scoped view has only those lines and their checks, in the order of ``lines``,
    and the outcome, reasons and clauses of those lines alone (``line_scoped``).

    Raises:
        ValueError: If ``lines`` names lines the request doesn't have, or repeats one.
    """
    if lines is None:
        return view, evaluation
    scoped = line_scoped(evaluation, lines)
    by_rule = {check["rule"]: check for check in view["checks"]}
    return {
        "outcome": scoped.outcome.value,
        "reasons": [r.value for r in scoped.reasons],
        "clauses": list(scoped.clauses),
        "next_steps": list(scoped.next_steps),
        "total_cost_usd": scoped.total_cost_usd,
        "cost_tier": scoped.cost_tier,
        "lines": [view["lines"][i] for i in lines],
        "checks": [by_rule[check.rule] for check in scoped.checks],
    }, scoped


def scoped_request(context: Mapping[str, Any], lines: Sequence[int] | None) -> Mapping[str, Any]:
    """``get_request_context``'s result with only ``lines`` on the request (all if None)."""
    if lines is None:
        return context
    request = context["request"]
    return {**context, "request": {**request, "lines": [request["lines"][i] for i in lines]}}
