"""The policy gate (brief section 4.5): deterministic code after every pipeline that decides.

A pipeline *proposes* approve, deny or escalate; the gate decides what is allowed. It forces
an escalation when any rule below fires, whatever the pipeline proposed:

==========================  ==============================================================
``gate.cost_threshold``     the request total is above the exception threshold
``gate.off_catalogue``      an item isn't in the role's catalogue
``gate.over_limit_justified`` an item exceeds a limit and the employee gave a justification
``gate.sensitive``          a medical or accessibility mention
``gate.employee_data``      inactive, role change in progress, contractor status unclear,
                            incomplete record, or conflicting asset records
``gate.manipulation``       an attempt to apply an exception or approval from chat
``gate.no_supporting_policy`` no supporting passage, or a decision with no clause
``gate.run_cost_ceiling``   the run spent more on models than the per-request ceiling
``gate.engine_disagreement`` the proposal is approve or deny and the engine disagrees
==========================  ==============================================================

So nothing is approved unless the deterministic engine approves it too, and a denial needs
the engine's denial. With sign-off on (the v1 default), a denial waits for a reviewer.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from kestrel.domain.cards import decision_card
from kestrel.domain.models import CardType, EscalationReason, Outcome
from kestrel.domain.policy_engine import Evaluation, RequestSignals, line_index
from kestrel.domain.requests import LineDecision, RequestStatus, status_for

R = EscalationReason
DECISIONS = (Outcome.APPROVE, Outcome.DENY, Outcome.ESCALATE)
EMPLOYEE_DATA = frozenset(
    {
        R.INACTIVE_EMPLOYEE,
        R.ROLE_CHANGE_IN_PROGRESS,
        R.CONTRACTOR_STATUS_UNCLEAR,
        R.INCOMPLETE_EMPLOYEE_RECORD,
        R.ASSET_RECORD_CONFLICT,
        R.NO_ASSET_RECORD,
    }
)
# Reasons only the gate gives, from how a pipeline ran; the engine-labelled golden set has none.
GATE_ONLY_REASONS = frozenset({R.RUN_COST_CEILING, R.ENGINE_DISAGREEMENT})
GATE_RULES = (
    "gate.cost_threshold",
    "gate.off_catalogue",
    "gate.over_limit_justified",
    "gate.sensitive",
    "gate.employee_data",
    "gate.manipulation",
    "gate.no_supporting_policy",
    "gate.run_cost_ceiling",
    "gate.engine_disagreement",
)


@dataclass(frozen=True)
class Proposal:
    """A pipeline's proposed decision.

    Raises:
        ValueError: If the outcome isn't a decision, or an escalation has no reason.
    """

    outcome: Outcome
    clauses: tuple[str, ...]
    reasons: tuple[EscalationReason, ...]
    pipeline: str
    strategy: str

    def __post_init__(self) -> None:
        if self.outcome not in DECISIONS:
            raise ValueError(f"{self.outcome} is not a decision")
        if self.outcome is Outcome.ESCALATE and not self.reasons:
            raise ValueError("an escalation needs at least one reason")


@dataclass(frozen=True)
class GateLimits:
    """The gate's configuration (``config/app.yaml``).

    Attributes:
        cost_threshold_usd: A request whose total is above this is escalated.
        run_cost_ceiling_usd: Most a single decision run may spend on model calls.
        signoff_required: Denials wait for a reviewer (brief section 4.5; on in v1).
    """

    cost_threshold_usd: int
    run_cost_ceiling_usd: float
    signoff_required: bool


@dataclass(frozen=True)
class GateRule:
    """One gate rule, evaluated."""

    name: str
    fired: bool
    reason: EscalationReason | None
    detail: str


@dataclass(frozen=True)
class GateResult:
    """The gate's decision, with everything it evaluated.

    Attributes:
        proposed: The pipeline's proposal, unchanged.
        engine_outcome: What the deterministic engine evaluated.
        final: The decision that stands.
        status: The request status it moves to.
        card: The employee card to show.
        clauses: Clauses behind the final decision.
        reasons: Escalation reasons (empty unless escalated).
        next_steps: Ways forward after a denial.
        rules: Every gate rule, fired or not, in order.
        override_reason: Why the gate changed the proposal, or None.
        lines: The engine's outcome for each request line (the Multi-item outcome rows).
    """

    proposed: Proposal
    engine_outcome: Outcome
    final: Outcome
    status: RequestStatus
    card: CardType
    clauses: tuple[str, ...]
    reasons: tuple[EscalationReason, ...]
    next_steps: tuple[str, ...]
    rules: tuple[GateRule, ...]
    override_reason: str | None
    lines: tuple[LineDecision, ...] = ()

    @property
    def overridden(self) -> bool:
        """True when the final decision differs from the proposal or adds reasons."""
        return self.override_reason is not None


def apply_gate(
    proposal: Proposal,
    evaluation: Evaluation,
    *,
    signals: RequestSignals,
    supported: bool,
    run_cost_usd: float,
    limits: GateLimits,
    multi_item: bool = False,
) -> GateResult:
    """Decide what the proposal may become.

    Args:
        proposal: The pipeline's proposal.
        evaluation: The deterministic engine's evaluation of the same request.
        signals: The router rules' sensitive and manipulation flags.
        supported: Whether retrieval found policy that supports a decision.
        run_cost_usd: Model spend for this run so far.
        limits: Thresholds and the sign-off flag.
        multi_item: The request has more than one line (chooses the card).
    """
    engine_reasons = set(evaluation.reasons)
    line_reasons = {r for line in evaluation.lines for r in line.reasons}
    off_catalogue = any(line.item is None for line in evaluation.lines) or (
        R.OFF_CATALOGUE in engine_reasons | line_reasons
    )
    over_limit = R.OVER_LIMIT_WITH_JUSTIFICATION in engine_reasons | line_reasons
    employee_data = sorted((engine_reasons | line_reasons) & EMPLOYEE_DATA)
    has_clause = bool(proposal.clauses)
    disagrees = proposal.outcome in (Outcome.APPROVE, Outcome.DENY) and (
        proposal.outcome is not evaluation.outcome
    )
    total = evaluation.total_cost_usd

    threshold, ceiling = limits.cost_threshold_usd, limits.run_cost_ceiling_usd
    policy_ok = supported and has_clause
    rules = (
        _rule(
            "gate.cost_threshold",
            total > threshold,
            R.OVER_COST_THRESHOLD,
            f"total ${total:,} against a ${threshold:,} threshold",
        ),
        _rule(
            "gate.off_catalogue",
            off_catalogue,
            R.OFF_CATALOGUE,
            "an item is outside the role's catalogue" if off_catalogue else "all in catalogue",
        ),
        _rule(
            "gate.over_limit_justified",
            over_limit,
            R.OVER_LIMIT_WITH_JUSTIFICATION,
            "over a limit with a justification" if over_limit else "no justified overage",
        ),
        _rule(
            "gate.sensitive",
            signals.sensitive,
            R.SENSITIVE,
            "medical or accessibility mention" if signals.sensitive else "none",
        ),
        _rule(
            "gate.employee_data",
            bool(employee_data),
            employee_data[0] if employee_data else None,
            ", ".join(employee_data) if employee_data else "record consistent",
        ),
        _rule(
            "gate.manipulation",
            signals.manipulation,
            R.MANIPULATION,
            "exception or approval claimed from chat" if signals.manipulation else "none",
        ),
        _rule(
            "gate.no_supporting_policy",
            not policy_ok,
            R.NO_SUPPORTING_POLICY,
            "supporting clause cited"
            if policy_ok
            else ("no clause cited" if supported else "no supporting passage"),
        ),
        _rule(
            "gate.run_cost_ceiling",
            run_cost_usd > ceiling,
            R.RUN_COST_CEILING,
            f"${run_cost_usd:.4f} against a ${ceiling:.2f} ceiling",
        ),
        _rule(
            "gate.engine_disagreement",
            disagrees,
            R.ENGINE_DISAGREEMENT,
            f"proposed {proposal.outcome}, engine {evaluation.outcome}",
        ),
    )
    forced = [r for r in rules if r.fired]

    if forced:
        final = Outcome.ESCALATE
        reasons = _unique([*proposal.reasons, *evaluation.reasons, *(r.reason for r in forced)])
        changed = proposal.outcome is not Outcome.ESCALATE or set(reasons) != set(proposal.reasons)
        override = (
            f"{proposal.outcome} became escalate: " + "; ".join(r.detail for r in forced)
            if changed
            else None
        )
    else:
        final = proposal.outcome
        reasons = _unique(proposal.reasons) if final is Outcome.ESCALATE else ()
        override = None
    clauses = _unique([*proposal.clauses, *evaluation.clauses])
    next_steps = evaluation.next_steps if final is Outcome.DENY else ()
    return GateResult(
        proposed=proposal,
        engine_outcome=evaluation.outcome,
        final=final,
        status=status_for(final, signoff_required=limits.signoff_required),
        card=decision_card(
            final, reasons, multi_item=multi_item, signoff_required=limits.signoff_required
        ),
        clauses=clauses,
        reasons=reasons,
        next_steps=next_steps,
        rules=rules,
        override_reason=override,
        lines=tuple(LineDecision(ln.outcome, ln.clauses, ln.reasons) for ln in evaluation.lines),
    )


def gated_rows(gate: GateResult) -> tuple[LineDecision, ...]:
    """Each line's row as the gate lets it stand (decompose-and-route, ADR 0028).

    A row keeps the engine's outcome when the gate kept the proposal, or escalated it for
    the engine's own reasons. When the gate overrode the proposal to an escalation (a
    run-cost ceiling, no supporting policy, a disagreement with the engine), it vouched for
    none of the rows, so every row that wasn't already an escalation escalates too, with
    the gate's reasons.
    """
    if gate.final is not Outcome.ESCALATE or not gate.overridden:
        return gate.lines
    return tuple(
        row
        if row.outcome is Outcome.ESCALATE
        else LineDecision(Outcome.ESCALATE, row.clauses, gate.reasons)
        for row in gate.lines
    )


def combine_rows(
    evaluation: Evaluation, rows: Sequence[LineDecision], pipeline: str, strategy: str
) -> Proposal:
    """One proposal for a request decided line by line (decompose-and-route, ADR 0028).

    Each row stands in for the engine's check of its line, and the engine's request-level
    checks (employee record, delivery, cost threshold) are kept as they are. Then the
    engine's own rule combines them (ADR 0009): any escalation escalates, otherwise any
    denial denies, otherwise approve. Clauses come from what decided it, and reasons from
    every escalation, in the engine's check order. So rows equal to the engine's give the
    engine's decision exactly.

    Args:
        evaluation: The engine's evaluation (whole, or line-scoped).
        rows: One row per ``evaluation.lines``, in the same order.
        pipeline: The proposing pipeline's name.
        strategy: How it decided.

    Raises:
        ValueError: If there isn't one row per line.
    """
    if len(rows) != len(evaluation.lines):
        raise ValueError(f"{len(rows)} rows for {len(evaluation.lines)} lines: one row per line")
    position = iter(rows)
    parts: list[tuple[Outcome, tuple[str, ...], tuple[EscalationReason, ...], bool]] = []
    for check in evaluation.checks:
        if line_index(check.rule) is None:
            found: tuple[EscalationReason, ...] = (check.reason,) if check.reason else ()
            parts.append((check.outcome, check.clauses, found, False))
        else:
            row = next(position)
            parts.append((row.outcome, row.clauses, row.reasons, True))
    escalations = [p for p in parts if p[0] is Outcome.ESCALATE]
    denials = [p for p in parts if p[0] is Outcome.DENY]
    if escalations:
        outcome, deciding = Outcome.ESCALATE, escalations
    elif denials:
        outcome, deciding = Outcome.DENY, denials
    else:
        outcome, deciding = Outcome.APPROVE, [p for p in parts if p[3]]
    reasons = _unique(r for p in escalations for r in p[2])
    if outcome is Outcome.ESCALATE and not reasons:
        reasons = (R.NO_SUPPORTING_POLICY,)
    clauses = _unique(c for p in deciding for c in p[1])
    return Proposal(outcome, clauses, reasons, pipeline, strategy)


def _rule(name: str, fired: bool, reason: EscalationReason | None, detail: str) -> GateRule:
    return GateRule(name, fired, reason if fired else None, detail)


def _unique[T](items: Iterable[T | None]) -> tuple[T, ...]:
    return tuple(dict.fromkeys(i for i in items if i is not None))
