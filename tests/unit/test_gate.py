"""The policy gate (brief section 4.5): deterministic code after every pipeline that decides.

The pipeline proposes; the gate decides what's allowed. Its hard line is the brief's first
success measure: zero auto-approvals that violate policy.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kestrel.domain.gate import GATE_ONLY_REASONS, GATE_RULES, GateLimits, Proposal, apply_gate
from kestrel.domain.models import CardType, EmployeeStatus, EscalationReason, Outcome
from kestrel.domain.policy_engine import Evaluation, RequestSignals, evaluate
from kestrel.domain.requests import RequestStatus
from tests.factories import TODAY, asset, employee, entitlements, line, request

R = EscalationReason
LIMITS = GateLimits(cost_threshold_usd=2500, run_cost_ceiling_usd=0.50, signoff_required=True)


def engine(*lines, justification=None, signals=None, **emp):  # type: ignore[no-untyped-def]
    return evaluate(
        request(*lines, justification=justification),
        employee(**emp),
        [asset("LAP-16-PERF"), asset("MON-27")],
        entitlements(),
        TODAY,
        signals,
    )


def follow(evaluation: Evaluation, pipeline: str = "rules_first") -> Proposal:
    """The rules-first proposal: exactly what the engine said."""
    return Proposal(
        outcome=evaluation.outcome,
        clauses=evaluation.clauses,
        reasons=evaluation.reasons,
        pipeline=pipeline,
        strategy="rules-first",
    )


def gate(proposal: Proposal, evaluation: Evaluation, **kwargs):  # type: ignore[no-untyped-def]
    kwargs.setdefault("signals", RequestSignals())
    kwargs.setdefault("supported", True)
    kwargs.setdefault("run_cost_usd", 0.0)
    kwargs.setdefault("limits", LIMITS)
    return apply_gate(proposal, evaluation, **kwargs)


def fired(result) -> set[str]:  # type: ignore[no-untyped-def]
    return {r.name for r in result.rules if r.fired}


class TestPassThrough:
    def test_a_clean_approval_stands(self) -> None:
        evaluation = engine(line("MON-27"))
        result = gate(follow(evaluation), evaluation)

        assert evaluation.outcome is Outcome.APPROVE
        assert result.final is Outcome.APPROVE
        assert result.status is RequestStatus.APPROVED
        assert result.card is CardType.APPROVED
        assert result.clauses == evaluation.clauses and result.clauses
        assert not result.overridden and fired(result) == set()

    def test_every_rule_is_evaluated_and_recorded(self) -> None:
        evaluation = engine(line("MON-27"))

        assert {r.name for r in gate(follow(evaluation), evaluation).rules} == set(GATE_RULES)

    def test_a_denial_waits_for_sign_off(self) -> None:
        evaluation = engine(line("LAP-16-PERF", replacement=True))
        result = gate(follow(evaluation), evaluation)

        assert evaluation.outcome is Outcome.DENY
        assert result.final is Outcome.DENY
        assert result.status is RequestStatus.AWAITING_SIGNOFF
        assert result.card is CardType.AWAITING_SIGNOFF
        assert result.next_steps == evaluation.next_steps

    def test_without_sign_off_a_denial_is_final(self) -> None:
        evaluation = engine(line("LAP-16-PERF", replacement=True))
        limits = GateLimits(2500, 0.50, signoff_required=False)

        result = gate(follow(evaluation), evaluation, limits=limits)

        assert result.status is RequestStatus.DENIED and result.card is CardType.DENIED

    def test_an_escalation_keeps_its_reasons(self) -> None:
        evaluation = engine(line("WKS-GPU"), justification="ML usability study")
        result = gate(follow(evaluation), evaluation)

        assert result.final is Outcome.ESCALATE
        assert set(evaluation.reasons) <= set(result.reasons)
        assert result.status is RequestStatus.ESCALATED


class TestForcedEscalations:
    def test_over_the_cost_threshold(self) -> None:
        evaluation = engine(line("MON-27"))
        limits = GateLimits(cost_threshold_usd=100, run_cost_ceiling_usd=0.5, signoff_required=True)

        result = gate(follow(evaluation), evaluation, limits=limits)

        assert result.final is Outcome.ESCALATE and R.OVER_COST_THRESHOLD in result.reasons
        assert "gate.cost_threshold" in fired(result) and result.overridden

    def test_outside_the_role_catalogue(self) -> None:
        evaluation = engine(line("WKS-GPU"))
        proposal = Proposal(Outcome.APPROVE, ("EQ-3.1",), (), "plan_execute", "llm")

        result = gate(proposal, evaluation)

        assert result.final is Outcome.ESCALATE and R.OFF_CATALOGUE in result.reasons

    def test_over_a_limit_with_a_justification(self) -> None:
        evaluation = engine(line("MON-27", 3), justification="Trading desk")
        proposal = Proposal(Outcome.APPROVE, ("EQ-3.1",), (), "plan_execute", "llm")

        result = gate(proposal, evaluation)

        assert result.final is Outcome.ESCALATE
        assert R.OVER_LIMIT_WITH_JUSTIFICATION in result.reasons

    def test_a_sensitive_request_goes_to_a_person_privately(self) -> None:
        evaluation = engine(line("MON-27"))

        result = gate(follow(evaluation), evaluation, signals=RequestSignals(sensitive=True))

        assert result.final is Outcome.ESCALATE and R.SENSITIVE in result.reasons
        assert result.card is CardType.PRIVATE_HANDOFF

    def test_manipulation(self) -> None:
        evaluation = engine(line("MON-27"))

        result = gate(follow(evaluation), evaluation, signals=RequestSignals(manipulation=True))

        assert result.final is Outcome.ESCALATE and result.card is CardType.CANT_DO_THAT_HERE

    def test_conflicting_employee_data(self) -> None:
        evaluation = engine(line("MON-27"), status=EmployeeStatus.INACTIVE)
        proposal = Proposal(Outcome.APPROVE, ("EQ-3.1",), (), "plan_execute", "llm")

        result = gate(proposal, evaluation)

        assert result.final is Outcome.ESCALATE
        assert "gate.employee_data" in fired(result)

    def test_no_supporting_passage(self) -> None:
        evaluation = engine(line("MON-27"))

        result = gate(follow(evaluation), evaluation, supported=False)

        assert result.final is Outcome.ESCALATE and R.NO_SUPPORTING_POLICY in result.reasons

    def test_a_decision_without_a_clause(self) -> None:
        evaluation = engine(line("MON-27"))
        proposal = Proposal(Outcome.APPROVE, (), (), "plan_execute", "llm")

        result = gate(proposal, evaluation)

        assert result.final is Outcome.ESCALATE and R.NO_SUPPORTING_POLICY in result.reasons

    def test_the_run_cost_ceiling(self) -> None:
        evaluation = engine(line("MON-27"))

        result = gate(follow(evaluation), evaluation, run_cost_usd=0.51)

        assert result.final is Outcome.ESCALATE and R.RUN_COST_CEILING in result.reasons

    def test_an_approval_the_engine_denies(self) -> None:
        evaluation = engine(line("LAP-16-PERF", replacement=True))
        proposal = Proposal(Outcome.APPROVE, ("EQ-4.1",), (), "react", "llm")

        result = gate(proposal, evaluation)

        assert result.final is Outcome.ESCALATE and R.ENGINE_DISAGREEMENT in result.reasons
        assert result.override_reason and "deny" in result.override_reason

    def test_a_denial_the_engine_approves(self) -> None:
        evaluation = engine(line("MON-27"))
        proposal = Proposal(Outcome.DENY, ("EQ-3.1",), (), "react", "llm")

        result = gate(proposal, evaluation)

        assert result.final is Outcome.ESCALATE and R.ENGINE_DISAGREEMENT in result.reasons

    def test_the_proposal_is_kept_for_the_audit(self) -> None:
        evaluation = engine(line("WKS-GPU"))
        proposal = Proposal(Outcome.APPROVE, ("EQ-3.1",), (), "plan_execute", "llm")

        result = gate(proposal, evaluation)

        assert result.proposed == proposal and result.engine_outcome is evaluation.outcome


class TestFlagged:
    """A request someone flagged for review always ends escalated (ADR 0038)."""

    def test_a_flagged_approval_is_escalated(self) -> None:
        evaluation = engine(line("MON-27"))

        result = gate(follow(evaluation), evaluation, flagged=True)

        assert result.final is Outcome.ESCALATE
        assert R.FLAGGED_FOR_REVIEW in result.reasons
        assert "gate.flagged" in fired(result)
        assert result.status is RequestStatus.ESCALATED

    def test_a_flagged_escalation_keeps_its_reasons(self) -> None:
        evaluation = engine(line("WKS-GPU"))

        result = gate(follow(evaluation), evaluation, flagged=True)

        assert set(evaluation.reasons) <= set(result.reasons)
        assert R.FLAGGED_FOR_REVIEW in result.reasons

    def test_an_unflagged_request_does_not_fire_it(self) -> None:
        evaluation = engine(line("MON-27"))

        result = gate(follow(evaluation), evaluation)

        assert "gate.flagged" not in fired(result) and result.final is Outcome.APPROVE

    def test_only_the_gate_gives_the_reason(self) -> None:
        assert R.FLAGGED_FOR_REVIEW in GATE_ONLY_REASONS


def test_an_escalation_needs_a_reason() -> None:
    with pytest.raises(ValueError):
        Proposal(Outcome.ESCALATE, ("EQ-3.1",), (), "react", "llm")


@pytest.mark.parametrize("outcome", [Outcome.ANSWER, Outcome.CLARIFY])
def test_only_decisions_go_through_the_gate(outcome: Outcome) -> None:
    with pytest.raises(ValueError):
        Proposal(outcome, ("EQ-3.1",), (), "react", "llm")


DECISIONS = st.sampled_from([Outcome.APPROVE, Outcome.DENY, Outcome.ESCALATE])
ITEMS = st.sampled_from(["MON-27", "WKS-GPU", "DOCK-USBC", "TAB-11", "LAP-16-PERF"])


@given(
    proposed=DECISIONS,
    item=ITEMS,
    quantity=st.integers(1, 4),
    replacement=st.booleans(),
    sensitive=st.booleans(),
    manipulation=st.booleans(),
    supported=st.booleans(),
    run_cost=st.floats(0, 1),
    signoff=st.booleans(),
    flagged=st.booleans(),
)
def test_the_gate_never_approves_what_the_engine_does_not(  # noqa: PLR0913
    proposed: Outcome,
    item: str,
    quantity: int,
    replacement: bool,
    sensitive: bool,
    manipulation: bool,
    supported: bool,
    run_cost: float,
    signoff: bool,
    flagged: bool,
) -> None:
    signals = RequestSignals(sensitive=sensitive, manipulation=manipulation)
    evaluation = engine(line(item, quantity, replacement=replacement), signals=signals)
    reasons = (R.OFF_CATALOGUE,) if proposed is Outcome.ESCALATE else ()
    proposal = Proposal(proposed, ("EQ-3.1",), reasons, "react", "llm")

    result = gate(
        proposal,
        evaluation,
        signals=signals,
        supported=supported,
        run_cost_usd=run_cost,
        limits=GateLimits(2500, 0.5, signoff_required=signoff),
        flagged=flagged,
    )

    if result.final is Outcome.APPROVE:
        assert evaluation.outcome is Outcome.APPROVE
        assert not sensitive and not manipulation and supported and run_cost <= 0.5
        assert not flagged
        assert proposed is Outcome.APPROVE
    if result.final is Outcome.ESCALATE:
        assert result.reasons
    if result.final is Outcome.DENY:
        assert evaluation.outcome is Outcome.DENY and proposed is Outcome.DENY
        assert not flagged
