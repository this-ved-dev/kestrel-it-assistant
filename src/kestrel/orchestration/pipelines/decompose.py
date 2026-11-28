"""Decompose-and-route: a multi-item request decided line by line (ADR 0028).

1. **Evaluate once.** ``mark_checking_policy`` and ``check_policy`` on the whole request,
   through ``SyncTools``, with only the request number this run was given.
2. **Route each line, in code**, from the engine's evaluation of it (:func:`route_for`). No
   model takes part in routing:
   - an item not in the service catalogue goes to ReAct with reflection
   - a line over a limit with a justification goes to plan-and-execute with a critic
   - every other line goes to rules-first
3. **Run each sub-pipeline once**, with its lines (``lines=[...]``), cheapest first. The
   sub-pipelines come from the same mapping the decision graph uses (``build_pipelines``),
   by name. A line-scoped run leaves the request-level checks out.
4. **Combine.** Each row is its own sub-run's gated row (``gated_rows``). The request's
   proposal is the most cautious of the rows and the engine's request-level checks
   (``combine_rows``: employee record, delivery, cost threshold).
5. **Gate.** :func:`apply_gate` runs once more, on the whole evaluation, with the run's
   total model spend. It has the final say on the request; the rows are written as they
   are, one per line.

Model spend adds up across the sub-runs. Each sub-run starts from the running total, so
the run-cost ceiling covers the whole request.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from opentelemetry import trace

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import GateLimits, GateResult, apply_gate, combine_rows, gated_rows
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.policy_engine import (
    Evaluation,
    LineEvaluation,
    RequestSignals,
    RuleCheck,
    line_index,
)
from kestrel.domain.requests import LineDecision, RequestStatus
from kestrel.orchestration.pipelines import (
    SUMMARY_MAX_CHARS,
    CaseSummary,
    DecisionPipeline,
    PipelineResult,
    scope,
)
from kestrel.orchestration.pipelines.rules_first import explain
from kestrel.orchestration.policy_check import evaluation_from_view
from kestrel.orchestration.tools import SyncTools

PIPELINE = "decompose_route"
STRATEGY = "decompose-route"
RULES_FIRST, PLAN_EXECUTE, REACT = "rules_first", "plan_execute_critic", "react_reflect"
SUB_PIPELINES = (RULES_FIRST, PLAN_EXECUTE, REACT)  # also the order they run in
HANDOFF = "guarded_handoff"
_ELLIPSIS = "..."
_WAITING = frozenset({RequestStatus.ESCALATED, RequestStatus.AWAITING_SIGNOFF})
_SPAN_KIND = "openinference.span.kind"
_tracer = trace.get_tracer(__name__)

R = EscalationReason


def route_for(line: LineEvaluation) -> str:
    """The sub-pipeline for one line, from the engine's evaluation of it.

    An item the service catalogue doesn't have goes to ReAct, a justified overage to
    plan-and-execute, and anything else to rules-first. A catalogued item outside the
    role's bundle is a clear escalation, so rules-first takes it with no model call.
    """
    if line.item is None:
        return REACT
    if R.OVER_LIMIT_WITH_JUSTIFICATION in line.reasons:
        return PLAN_EXECUTE
    return RULES_FIRST


@dataclass(frozen=True)
class DecomposeRoutePipeline:
    """Routes each line of a request to one sub-pipeline, then combines and gates."""

    tools: SyncTools
    entitlements: Entitlements
    limits: GateLimits
    pipelines: Mapping[str, DecisionPipeline]

    def __post_init__(self) -> None:
        missing = [name for name in (*SUB_PIPELINES, HANDOFF) if name not in self.pipelines]
        if missing:
            raise ValueError(f"decompose_route needs these pipelines: {', '.join(missing)}")

    def run(
        self,
        request_number: str,
        *,
        signals: RequestSignals,
        run_cost_usd: float = 0.0,
        lines: Sequence[int] | None = None,
    ) -> PipelineResult:
        """Decide the request, or only ``lines`` of it.

        A flagged request (sensitive or manipulation) is handed off whole, before
        anything is read. A line-scoped run, like any other pipeline's, leaves the
        request-level checks out.

        Raises:
            ToolCallError: If a tool fails (an unknown request is ``not_found``).
            PolicyCheckError: If ``check_policy`` returns something that isn't an evaluation.
            ValueError: If ``lines`` names lines the request doesn't have.
            RuntimeError: If a sub-pipeline returns a row count that isn't its lines'.
        """
        if signals.sensitive or signals.manipulation:
            return self.pipelines[HANDOFF].run(
                request_number, signals=signals, run_cost_usd=run_cost_usd
            )
        with _tracer.start_as_current_span(PIPELINE, attributes={_SPAN_KIND: "CHAIN"}) as span:
            number = {"request_number": request_number}
            self.tools.call("mark_checking_policy", number, sensitive=signals.sensitive)
            whole = self.tools.call("check_policy", number, sensitive=signals.sensitive)
            full = evaluation_from_view(whole, self.entitlements)
            view, evaluation = scope(whole, full, lines)
            indexes = tuple(range(len(full.lines))) if lines is None else tuple(lines)
            routes = _routes(evaluation, indexes)

            spent = 0.0
            rows: dict[int, LineDecision] = {}
            summaries: list[tuple[tuple[int, ...], CaseSummary]] = []
            for name, group in routes.items():
                sub = self.pipelines[name].run(
                    request_number,
                    signals=signals,
                    run_cost_usd=run_cost_usd + spent,
                    lines=list(group),
                )
                spent += sub.cost_usd
                rows.update(zip(group, _rows(name, sub, group), strict=True))
                if sub.case_summary is not None:
                    summaries.append((group, sub.case_summary))

            combined = tuple(rows[i] for i in indexes)
            proposal = combine_rows(evaluation, combined, PIPELINE, STRATEGY)
            gate = apply_gate(
                proposal,
                evaluation,
                signals=signals,
                supported=True,  # each row was gated with its own support
                run_cost_usd=run_cost_usd + spent,
                limits=self.limits,
                multi_item=len(evaluation.lines) > 1,
            )
            span.set_attributes(
                {
                    "kestrel.pipeline": PIPELINE,
                    "kestrel.decompose.routes": ";".join(
                        f"{name}={','.join(map(str, group))}" for name, group in routes.items()
                    ),
                    "kestrel.decompose.lines": len(indexes),
                    "kestrel.cost_usd": spent,
                    "kestrel.gate.proposed": proposal.outcome.value,
                    "kestrel.gate.final": gate.final.value,
                }
            )
            return PipelineResult(
                pipeline=PIPELINE,
                strategy=STRATEGY,
                outcome=gate.final,
                card=gate.card,
                clauses=gate.clauses,
                reasons=gate.reasons,
                next_steps=gate.next_steps,
                text=explain(gate),
                data={
                    "total_cost_usd": full.total_cost_usd,
                    "lines": view["lines"],
                    "routes": {name: list(group) for name, group in routes.items()},
                },
                gate=gate,
                cost_usd=spent,
                lines=combined,
                case_summary=self._summary(gate, evaluation, full, combined, summaries),
            )

    # --- the reviewer's summary ------------------------------------------------------------

    def _summary(
        self,
        gate: GateResult,
        evaluation: Evaluation,
        full: Evaluation,
        rows: tuple[LineDecision, ...],
        summaries: list[tuple[tuple[int, ...], CaseSummary]],
    ) -> CaseSummary | None:
        """One summary for the reviewer, when the request stops for one.

        The request-level issues come first, in code-written text, then each sub-run's
        summary under the lines it is about. Each part is shortened to fit the cap.
        """
        if gate.status not in _WAITING:
            return None
        issues = [
            c
            for c in evaluation.checks
            if line_index(c.rule) is None and c.outcome is Outcome.ESCALATE
        ]
        why: list[str] = []
        next_step: list[str] = []
        if issues:
            lead = (
                "Every item is within entitlement"
                if all(row.outcome is Outcome.APPROVE for row in rows)
                else "For the request as a whole"
            )
            why.append(f"{lead}; {'; '.join(self._issue(c, full) for c in issues)}.")
            clauses = ", ".join(dict.fromkeys(code for c in issues for code in c.clauses))
            next_step.append(
                f"Decide the request as a whole under {clauses}; each item's own outcome "
                f"is on the request."
            )
        for group, summary in summaries:
            label = _label(group)
            why.append(f"{label}: {summary.why}")
            next_step.append(f"{label}: {summary.next_step}")
        if not why:
            return None
        return CaseSummary(why=_fit(why), next_step=_fit(next_step))

    def _issue(self, check: RuleCheck, full: Evaluation) -> str:
        if check.reason is R.OVER_COST_THRESHOLD:
            threshold = self.entitlements.exception_threshold_usd
            return (
                f"the request total (${full.total_cost_usd:,}) is over the ${threshold:,} "
                f"exception threshold"
            )
        return check.detail[:1].lower() + check.detail[1:]


def _routes(evaluation: Evaluation, indexes: tuple[int, ...]) -> dict[str, tuple[int, ...]]:
    """Request-line indexes per sub-pipeline, in run order, each in request order."""
    chosen = {index: route_for(line) for index, line in zip(indexes, evaluation.lines, strict=True)}
    return {
        name: tuple(i for i in indexes if chosen[i] == name)
        for name in SUB_PIPELINES
        if name in chosen.values()
    }


def _rows(name: str, sub: PipelineResult, group: tuple[int, ...]) -> tuple[LineDecision, ...]:
    """A sub-run's rows: its own, else its gate's as the gate let them stand.

    A sub-run without a gate may only escalate, so each of its rows escalates.
    """
    if sub.lines:
        rows = sub.lines
    elif sub.gate is not None:
        rows = gated_rows(sub.gate)
    else:
        reasons = sub.reasons or (R.NO_SUPPORTING_POLICY,)
        rows = tuple(LineDecision(Outcome.ESCALATE, sub.clauses, reasons) for _ in group)
    if len(rows) != len(group):
        raise RuntimeError(f"{name} returned {len(rows)} rows for {len(group)} lines")
    if sub.gate is None and any(row.outcome is not Outcome.ESCALATE for row in rows):
        raise RuntimeError(f"{name} returned rows that aren't escalations without the gate")
    return rows


def _label(group: Sequence[int]) -> str:
    numbers = [str(i + 1) for i in group]
    if len(numbers) == 1:
        return f"Line {numbers[0]}"
    return f"Lines {', '.join(numbers[:-1])} and {numbers[-1]}"


def _fit(parts: Sequence[str], limit: int = SUMMARY_MAX_CHARS) -> str:
    """The parts joined by spaces within ``limit``; the longest parts are shortened first."""
    text = " ".join(parts)
    if len(text) <= limit:
        return text
    budget = limit - (len(parts) - 1)
    sizes: dict[int, int] = {}
    left = len(parts)
    for i in sorted(range(len(parts)), key=lambda k: len(parts[k])):
        sizes[i] = min(len(parts[i]), budget // left)
        budget -= sizes[i]
        left -= 1
    return " ".join(_shorten(part, sizes[i]) for i, part in enumerate(parts))


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: max(limit - len(_ELLIPSIS), 0)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + _ELLIPSIS
