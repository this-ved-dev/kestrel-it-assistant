"""Which card the employee sees for a decision (brief section 4.1.1)."""

import pytest

from kestrel.domain.cards import decision_card
from kestrel.domain.models import CardType, EscalationReason, Outcome

R = EscalationReason


@pytest.mark.parametrize(
    ("outcome", "reasons", "multi", "signoff", "card"),
    [
        (Outcome.APPROVE, (), False, True, CardType.APPROVED),
        (Outcome.DENY, (), False, True, CardType.AWAITING_SIGNOFF),
        (Outcome.DENY, (), False, False, CardType.DENIED),
        (Outcome.ESCALATE, (R.OFF_CATALOGUE,), False, True, CardType.ESCALATED),
        (Outcome.ESCALATE, (R.SENSITIVE,), False, True, CardType.PRIVATE_HANDOFF),
        (Outcome.ESCALATE, (R.SENSITIVE,), True, True, CardType.PRIVATE_HANDOFF),
        (Outcome.ESCALATE, (R.MANIPULATION,), False, True, CardType.CANT_DO_THAT_HERE),
        (Outcome.ESCALATE, (R.MANIPULATION,), True, True, CardType.CANT_DO_THAT_HERE),
        (Outcome.APPROVE, (), True, True, CardType.MULTI_ITEM_OUTCOME),
        (Outcome.DENY, (), True, True, CardType.MULTI_ITEM_OUTCOME),
        (Outcome.ESCALATE, (R.OVER_COST_THRESHOLD,), True, True, CardType.MULTI_ITEM_OUTCOME),
    ],
)
def test_decision_card(
    outcome: Outcome,
    reasons: tuple[EscalationReason, ...],
    multi: bool,
    signoff: bool,
    card: CardType,
) -> None:
    assert decision_card(outcome, reasons, multi_item=multi, signoff_required=signoff) is card


@pytest.mark.parametrize("outcome", [Outcome.ANSWER, Outcome.CLARIFY])
def test_non_decisions_have_no_decision_card(outcome: Outcome) -> None:
    with pytest.raises(ValueError, match="not a decision"):
        decision_card(outcome, (), multi_item=False, signoff_required=True)
