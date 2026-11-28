"""What a reviewer's action does to a request, by status (pure rule behind record_review)."""

from __future__ import annotations

import pytest

from kestrel.domain.models import Outcome
from kestrel.domain.requests import RequestStatus, review_outcome

S = RequestStatus


@pytest.mark.parametrize(
    ("status", "action", "outcome"),
    [
        (S.AWAITING_SIGNOFF, "sign_off", Outcome.DENY),
        (S.AWAITING_SIGNOFF, "deny", Outcome.DENY),
        (S.AWAITING_SIGNOFF, "approve", Outcome.APPROVE),
        (S.ESCALATED, "approve", Outcome.APPROVE),
        (S.ESCALATED, "deny", Outcome.DENY),
    ],
)
def test_allowed(status: RequestStatus, action: str, outcome: Outcome) -> None:
    assert review_outcome(status, action) is outcome


def test_an_escalation_is_not_signed_off() -> None:
    with pytest.raises(ValueError, match="not signed off"):
        review_outcome(S.ESCALATED, "sign_off")


@pytest.mark.parametrize("status", [S.RECEIVED, S.CHECKING_POLICY, S.APPROVED, S.DENIED])
def test_nothing_to_review(status: RequestStatus) -> None:
    with pytest.raises(LookupError):
        review_outcome(status, "approve")


def test_an_unknown_action() -> None:
    with pytest.raises(ValueError, match="unknown"):
        review_outcome(S.ESCALATED, "teleport")
