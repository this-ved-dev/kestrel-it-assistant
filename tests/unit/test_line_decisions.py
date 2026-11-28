"""Per-item outcomes for the Multi-item outcome card (brief, cards; golden multi_item cases).

The gate keeps the engine's outcome for each line, which is what the golden set labels
(``expected_line_outcomes``). Once a reviewer acts on the whole request, the rows follow
that action, so no row contradicts the request's final status.
"""

from __future__ import annotations

import pytest

from kestrel.domain.models import Outcome
from kestrel.domain.requests import DecisionRecord, LineDecision, RequestStatus, row_outcomes
from tests.factories import line
from tests.unit.test_gate import engine, follow, gate

S = RequestStatus
A, D, E = Outcome.APPROVE, Outcome.DENY, Outcome.ESCALATE
ROWS = (LineDecision(A, ("EQ-5.1",)), LineDecision(D, ("EQ-4.1",)))


def decided(status: RequestStatus, rows: tuple[LineDecision, ...] = ROWS) -> DecisionRecord:
    outcome = {S.APPROVED: A, S.DENIED: D, S.AWAITING_SIGNOFF: D, S.ESCALATED: E}[status]
    return DecisionRecord(outcome, status, ("EQ-4.1",), (), "rules_first", "rules-first", None, "")


class TestTheGateKeepsTheEnginesRows:
    def test_one_row_per_line_with_its_own_outcome_and_clauses(self) -> None:
        evaluation = engine(line("MON-27"), line("WKS-GPU"))

        result = gate(follow(evaluation), evaluation, multi_item=True)

        assert result.lines == tuple(
            LineDecision(ln.outcome, ln.clauses, ln.reasons) for ln in evaluation.lines
        )
        assert result.lines[1].reasons  # the escalated line says why
        assert [row.outcome for row in result.lines] == [A, E]

    def test_rows_are_the_engines_even_when_the_request_escalates_as_a_whole(self) -> None:
        """Like golden G-0177: every line approves, but a request-level rule escalates."""
        evaluation = engine(line("MON-27"), line("MS-STD"))
        result = gate(follow(evaluation), evaluation, multi_item=True, run_cost_usd=9.0)

        assert result.final is E
        assert [row.outcome for row in result.lines] == [A, A]


class TestRowsAfterAReview:
    @pytest.mark.parametrize("status", [S.APPROVED, S.DENIED, S.AWAITING_SIGNOFF, S.ESCALATED])
    def test_before_any_review_the_rows_stand(self, status: RequestStatus) -> None:
        record = DecisionRecord(
            D, status, (), (), "rules_first", "rules-first", None, "", lines=ROWS
        )

        assert row_outcomes(record, status) == (A, D)

    def test_a_sign_off_confirms_the_rows(self) -> None:
        record = DecisionRecord(
            D, S.AWAITING_SIGNOFF, (), (), "rules_first", "rules-first", None, "", lines=ROWS
        )

        assert row_outcomes(record, S.DENIED) == (A, D)

    @pytest.mark.parametrize(
        ("was", "now", "rows"),
        [
            (S.AWAITING_SIGNOFF, S.APPROVED, (A, A)),
            (S.ESCALATED, S.APPROVED, (A, A)),
            (S.ESCALATED, S.DENIED, (D, D)),
        ],
    )
    def test_a_reviewers_decision_applies_to_every_row(
        self, was: RequestStatus, now: RequestStatus, rows: tuple[Outcome, ...]
    ) -> None:
        record = DecisionRecord(E, was, (), (), "rules_first", "rules-first", None, "", lines=ROWS)

        assert row_outcomes(record, now) == rows

    def test_a_decision_without_rows_has_none(self) -> None:
        assert row_outcomes(decided(S.APPROVED, rows=()), S.APPROVED) == ()
