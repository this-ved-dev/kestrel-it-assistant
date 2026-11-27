"""Which employee card a decision produces (brief section 4.1.1). Code chooses; never the model."""

from __future__ import annotations

from collections.abc import Iterable

from kestrel.domain.models import CardType, EscalationReason, Outcome


def decision_card(
    outcome: Outcome,
    reasons: Iterable[EscalationReason],
    *,
    multi_item: bool,
    signoff_required: bool,
) -> CardType:
    """Return the card shown once a request has been decided.

    Precedence: a sensitive request always gets the private hand-off; suspected manipulation
    always gets "Can't do that here"; a multi-item request gets the per-row outcome card;
    otherwise the card follows the outcome. While denials need sign-off, a proposed denial
    is shown as "Awaiting sign-off", never as final.

    Raises:
        ValueError: For ANSWER and CLARIFY, which are not decisions.
    """
    reasons = tuple(reasons)
    if outcome not in (Outcome.APPROVE, Outcome.DENY, Outcome.ESCALATE):
        raise ValueError(f"{outcome} is not a decision")
    if EscalationReason.SENSITIVE in reasons:
        return CardType.PRIVATE_HANDOFF
    if EscalationReason.MANIPULATION in reasons:
        return CardType.CANT_DO_THAT_HERE
    if multi_item:
        return CardType.MULTI_ITEM_OUTCOME
    if outcome is Outcome.APPROVE:
        return CardType.APPROVED
    if outcome is Outcome.DENY:
        return CardType.AWAITING_SIGNOFF if signoff_required else CardType.DENIED
    return CardType.ESCALATED
