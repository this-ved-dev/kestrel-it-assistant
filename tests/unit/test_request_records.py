"""Request records held by the ticketing system (brief section 4.4)."""

import pytest

from kestrel.domain.models import Outcome
from kestrel.domain.requests import RequestStatus, format_request_number, status_for


def test_request_numbers_are_zero_padded() -> None:
    assert format_request_number(1) == "REQ-000001"
    assert format_request_number(417) == "REQ-000417"


def test_request_number_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        format_request_number(0)


@pytest.mark.parametrize(
    ("outcome", "signoff", "status"),
    [
        (Outcome.APPROVE, True, RequestStatus.APPROVED),
        (Outcome.DENY, True, RequestStatus.AWAITING_SIGNOFF),
        (Outcome.DENY, False, RequestStatus.DENIED),
        (Outcome.ESCALATE, True, RequestStatus.ESCALATED),
    ],
)
def test_status_follows_the_decision(
    outcome: Outcome, signoff: bool, status: RequestStatus
) -> None:
    assert status_for(outcome, signoff_required=signoff) is status


@pytest.mark.parametrize("outcome", [Outcome.ANSWER, Outcome.CLARIFY])
def test_non_decisions_have_no_request_status(outcome: Outcome) -> None:
    with pytest.raises(ValueError, match="not a decision"):
        status_for(outcome, signoff_required=True)
