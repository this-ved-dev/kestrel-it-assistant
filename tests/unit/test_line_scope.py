"""Line-scoped evaluations and combined rows, for decompose-and-route (ADR 0028).

- ``line_scoped`` keeps only some request lines of the engine's evaluation and none of its
  request-level checks (employee record, delivery, cost threshold), so a sub-pipeline
  decides those lines without firing a request-level rule a second time.
- ``combine_rows`` puts each line's row in place of the engine's line check and keeps the
  request-level checks: the most cautious outcome wins (escalate > deny > approve).
- ``gated_rows`` is what a sub-run's gate lets each row be.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kestrel.domain.gate import GateLimits, Proposal, apply_gate, combine_rows, gated_rows
from kestrel.domain.models import EmployeeStatus, EscalationReason, Outcome, RequestLine
from kestrel.domain.policy_engine import (
    Evaluation,
    RequestSignals,
    evaluate,
    line_index,
    line_scoped,
)
from kestrel.domain.requests import LineDecision
from tests.factories import TODAY, asset, employee, entitlements, line, request

R = EscalationReason
ENT = entitlements()
LIMITS = GateLimits(cost_threshold_usd=2500, run_cost_ceiling_usd=0.50, signoff_required=True)
ITEMS = [*sorted(ENT.catalogue), None]
REQUEST_LEVEL = ("employee.", "request.", "signal.")


def engine(*lines: RequestLine, justification: str | None = None, **emp: object) -> Evaluation:
    return evaluate(
        request(*lines, justification=justification),
        employee(**emp),
        [asset("LAP-16-PERF"), asset("MON-27")],
        ENT,
        TODAY,
    )


def rows_of(evaluation: Evaluation) -> tuple[LineDecision, ...]:
    return tuple(LineDecision(ln.outcome, ln.clauses, ln.reasons) for ln in evaluation.lines)


def propose(evaluation: Evaluation) -> Proposal:
    return Proposal(
        evaluation.outcome, evaluation.clauses, evaluation.reasons, "rules_first", "rules-first"
    )


requests = st.tuples(
    st.lists(
        st.builds(
            lambda item, qty, repl: RequestLine(
                item, qty, replacement=repl and item is not None, description="An item"
            ),
            st.sampled_from(ITEMS),
            st.integers(1, 3),
            st.booleans(),
        ),
        min_size=1,
        max_size=4,
    ),
    st.one_of(st.none(), st.just("Needed for a client project")),
    st.sampled_from(
        [{}, {"pending_bundle_id": "data_science"}, {"status": EmployeeStatus.INACTIVE}]
    ),
)


class TestLineIndex:
    @pytest.mark.parametrize(
        ("rule", "index"),
        [
            ("line[0].limit", 0),
            ("line[12].replacement", 12),
            ("employee.role_change", None),
            ("request.cost_threshold", None),
            ("signal.sensitive", None),
            ("line[x].limit", None),
        ],
    )
    def test_a_rule_names_its_line_or_none(self, rule: str, index: int | None) -> None:
        assert line_index(rule) == index


class TestLineScoped:
    def test_it_keeps_only_the_lines_asked_for_in_their_order(self) -> None:
        whole = engine(line("MON-27"), line("DOCK-USBC"), line("MS-STD"))

        scoped = line_scoped(whole, [2, 0])

        assert scoped.lines == (whole.lines[2], whole.lines[0])
        assert [c.rule for c in scoped.checks] == ["line[2].limit", "line[0].limit"]

    def test_request_level_checks_are_left_out(self) -> None:
        # Over the threshold, with a role change: both are request-level.
        whole = engine(
            line("LAP-16-PERF", replacement=True),
            line("MON-27"),
            line("WKS-GPU"),
            pending_bundle_id="data_science",
        )
        assert whole.outcome is Outcome.ESCALATE
        assert {R.ROLE_CHANGE_IN_PROGRESS, R.OVER_COST_THRESHOLD} <= set(whole.reasons)

        scoped = line_scoped(whole, [1])

        assert scoped.outcome is Outcome.APPROVE
        assert scoped.reasons == ()
        assert scoped.clauses == whole.lines[1].clauses
        assert not any(c.rule.startswith(REQUEST_LEVEL) for c in scoped.checks)
        assert scoped.total_cost_usd == 0  # the total is the request's, not a line's

    def test_the_gate_on_a_scoped_evaluation_fires_no_request_level_rule(self) -> None:
        whole = engine(line("LAP-16-PERF", replacement=True), line("WKS-GPU"), line("MON-27"))
        assert R.OVER_COST_THRESHOLD in whole.reasons
        scoped = line_scoped(whole, [2])

        result = apply_gate(
            propose(scoped),
            scoped,
            signals=RequestSignals(),
            supported=True,
            run_cost_usd=0.0,
            limits=LIMITS,
        )

        assert result.final is Outcome.APPROVE
        assert result.lines == rows_of(whole)[2:3]

    def test_a_scoped_denial_keeps_its_next_step(self) -> None:
        whole = engine(line("MON-27"), line("LAP-16-PERF", replacement=True))
        assert whole.lines[1].outcome is Outcome.DENY

        scoped = line_scoped(whole, [1])

        assert scoped.outcome is Outcome.DENY
        assert scoped.next_steps == whole.next_steps

    @pytest.mark.parametrize("lines", [[], [0, 0], [3], [-1]])
    def test_it_refuses_lines_the_evaluation_does_not_have(self, lines: list[int]) -> None:
        whole = engine(line("MON-27"), line("DOCK-USBC"))

        with pytest.raises(ValueError):
            line_scoped(whole, lines)

    def test_it_refuses_an_evaluation_whose_checks_do_not_match_its_lines(self) -> None:
        whole = engine(line("MON-27"), line("DOCK-USBC"))
        broken = replace(whole, checks=whole.checks[:-3])  # drops a line check

        with pytest.raises(ValueError, match="line checks"):
            line_scoped(broken, [0])

    @given(requests, st.data())
    def test_a_scoped_row_is_the_engines_row(
        self, case: tuple[list[RequestLine], str | None, dict[str, object]], data: st.DataObject
    ) -> None:
        lines, justification, problems = case
        whole = engine(*lines, justification=justification, **problems)
        if not whole.lines:
            return
        picked = data.draw(st.permutations(range(len(whole.lines))).map(lambda p: p[:2]))

        scoped = line_scoped(whole, picked)

        assert scoped.lines == tuple(whole.lines[i] for i in picked)
        worst = {ln.outcome for ln in scoped.lines}
        expected = next(o for o in (Outcome.ESCALATE, Outcome.DENY, Outcome.APPROVE) if o in worst)
        assert scoped.outcome is expected
        assert not any(c.rule.startswith(REQUEST_LEVEL) for c in scoped.checks)


class TestCombineRows:
    def test_every_row_approves_and_the_total_escalates_the_request(self) -> None:
        # G-0177: each item is within entitlement, the request total is over $2,500.
        whole = engine(line("LAP-16-PERF", replacement=True), line("WKS-GPU"), line("MON-27"))

        proposal = combine_rows(
            whole, (LineDecision(Outcome.APPROVE, ("EQ-3.1",)),) * 3, "decompose_route", "d"
        )

        assert proposal.outcome is Outcome.ESCALATE
        assert proposal.reasons == (R.OVER_COST_THRESHOLD,)
        assert proposal.clauses == (ENT.clauses.cost_threshold,)

    def test_a_role_change_escalates_a_request_whose_rows_approve(self) -> None:
        # G-0185.
        whole = engine(line("MON-27"), line("DOCK-USBC"), pending_bundle_id="data_science")
        rows = rows_of(whole)
        assert {r.outcome for r in rows} == {Outcome.APPROVE}

        proposal = combine_rows(whole, rows, "decompose_route", "d")

        assert (proposal.outcome, proposal.reasons) == (
            Outcome.ESCALATE,
            (R.ROLE_CHANGE_IN_PROGRESS,),
        )

    def test_the_most_cautious_row_wins(self) -> None:
        whole = engine(line("MON-27"), line("DOCK-USBC"))
        approve = LineDecision(Outcome.APPROVE, ("EQ-3.1",))
        deny = LineDecision(Outcome.DENY, ("EQ-4.1",))
        escalate = LineDecision(Outcome.ESCALATE, ("EQ-11.2",), (R.OFF_CATALOGUE,))

        denied = combine_rows(whole, (approve, deny), "d", "d")
        escalated = combine_rows(whole, (deny, escalate), "d", "d")

        assert (denied.outcome, denied.clauses, denied.reasons) == (Outcome.DENY, ("EQ-4.1",), ())
        assert (escalated.outcome, escalated.clauses, escalated.reasons) == (
            Outcome.ESCALATE,
            ("EQ-11.2",),
            (R.OFF_CATALOGUE,),
        )

    def test_an_escalated_row_without_reasons_still_gives_one(self) -> None:
        whole = engine(line("MON-27"), line("DOCK-USBC"))
        bare = LineDecision(Outcome.ESCALATE, ("EQ-11.2",))

        proposal = combine_rows(whole, (bare, bare), "d", "d")

        assert proposal.outcome is Outcome.ESCALATE
        assert proposal.reasons == (R.NO_SUPPORTING_POLICY,)

    def test_it_needs_one_row_per_line(self) -> None:
        whole = engine(line("MON-27"), line("DOCK-USBC"))

        with pytest.raises(ValueError, match="one row per line"):
            combine_rows(whole, rows_of(whole)[:1], "d", "d")

    def test_a_scoped_evaluation_combines_by_position(self) -> None:
        whole = engine(line("MON-27"), line("LAP-16-PERF", replacement=True), line("MS-STD"))
        scoped = line_scoped(whole, [2, 1])

        proposal = combine_rows(scoped, rows_of(scoped), "d", "d")

        assert (proposal.outcome, proposal.clauses) == (scoped.outcome, scoped.clauses)

    @given(requests)
    def test_the_engines_own_rows_give_the_engines_decision(
        self, case: tuple[list[RequestLine], str | None, dict[str, object]]
    ) -> None:
        lines, justification, problems = case
        whole = engine(*lines, justification=justification, **problems)

        proposal = combine_rows(whole, rows_of(whole), "d", "d")

        assert proposal.outcome is whole.outcome
        assert proposal.clauses == whole.clauses
        assert proposal.reasons == whole.reasons


class TestGatedRows:
    def gate(self, proposal: Proposal, evaluation: Evaluation, run_cost_usd: float = 0.0):  # type: ignore[no-untyped-def]
        return apply_gate(
            proposal,
            evaluation,
            signals=RequestSignals(),
            supported=True,
            run_cost_usd=run_cost_usd,
            limits=LIMITS,
        )

    def test_rows_stand_when_the_gate_agrees(self) -> None:
        whole = engine(line("MON-27"), line("LAP-16-PERF", replacement=True))

        result = self.gate(propose(whole), whole)

        assert result.final is Outcome.DENY
        assert gated_rows(result) == rows_of(whole)

    def test_an_agreed_escalation_keeps_the_rows_that_approve(self) -> None:
        whole = engine(line("MON-27"), line("WKS-GPU"), line(None, description="A desk"))
        scoped = line_scoped(whole, [0, 2])

        result = self.gate(propose(scoped), scoped)

        assert result.final is Outcome.ESCALATE and not result.overridden
        assert [r.outcome for r in gated_rows(result)] == [Outcome.APPROVE, Outcome.ESCALATE]

    def test_an_override_escalates_every_row_it_did_not_vouch_for(self) -> None:
        whole = engine(line("MON-27"), line("LAP-16-PERF", replacement=True))

        result = self.gate(propose(whole), whole, run_cost_usd=9.0)

        assert result.final is Outcome.ESCALATE and result.overridden
        rows = gated_rows(result)
        assert [r.outcome for r in rows] == [Outcome.ESCALATE, Outcome.ESCALATE]
        assert all(R.RUN_COST_CEILING in r.reasons for r in rows)
        assert [r.clauses for r in rows] == [ln.clauses for ln in whole.lines]
