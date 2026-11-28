"""flag_for_human_review(employee_id, request, reason): the one side-effecting tool."""

import pytest

from kestrel.domain.requests import RequestStatus
from kestrel.mcp_server.functions import ToolFailure

from .conftest import AISHA, MARCUS, PRIYA, Env


def status(env: Env, number: str) -> RequestStatus:
    with env.records.reading() as view:
        record = view.requests.get(number)
    assert record is not None
    return record.status


class TestNormal:
    def test_escalates_the_request(self, env: Env) -> None:
        number = env.request(AISHA, "WKS-GPU")

        ticket = env.functions.flag_for_human_review(AISHA, number, "Not in the bundle.")

        assert (ticket.request, ticket.status, ticket.queue) == (
            number,
            "escalated",
            "IT Equipment Review",
        )
        assert (ticket.reason, ticket.already_flagged) == ("Not in the bundle.", False)
        assert status(env, number) is RequestStatus.ESCALATED

    def test_flagging_twice_returns_the_same_ticket(self, env: Env) -> None:
        number = env.request(AISHA, "WKS-GPU")
        first = env.functions.flag_for_human_review(AISHA, number, "First reason.")

        again = env.functions.flag_for_human_review(AISHA, number, "Second reason.")

        assert again.already_flagged
        assert (again.reason, again.flagged_at) == (first.reason, first.flagged_at)

    def test_records_whether_code_or_the_model_flagged_it(self, env: Env) -> None:
        number = env.request(AISHA, "WKS-GPU")

        env.functions.flag_for_human_review(AISHA, number, "The gate requires it.", by="code")

        with env.records.reading() as view:
            record = view.requests.get(number)
        assert record is not None and record.flag is not None and record.flag.by == "code"


class TestEdges:
    def test_an_unknown_request_is_not_found(self, env: Env) -> None:
        with pytest.raises(ToolFailure) as caught:
            env.functions.flag_for_human_review(AISHA, "REQ-999999", "Reason.")

        assert caught.value.code == "not_found"

    def test_another_employees_request_is_not_found_and_untouched(self, env: Env) -> None:
        number = env.request(MARCUS, "MON-27")

        with pytest.raises(ToolFailure) as caught:
            env.functions.flag_for_human_review(PRIYA, number, "Reason.")

        assert caught.value.code == "not_found"
        assert status(env, number) is RequestStatus.CHECKING_POLICY

    def test_an_unknown_employee_is_not_found(self, env: Env) -> None:
        number = env.request(MARCUS, "MON-27")

        with pytest.raises(ToolFailure) as caught:
            env.functions.flag_for_human_review("KES-9999", number, "Reason.")

        assert caught.value.code == "not_found"

    @pytest.mark.parametrize("reason", ["", "   ", "x" * 501])
    def test_a_blank_or_overlong_reason_is_invalid(self, env: Env, reason: str) -> None:
        number = env.request(AISHA, "WKS-GPU")

        with pytest.raises(ToolFailure) as caught:
            env.functions.flag_for_human_review(AISHA, number, reason)

        assert caught.value.code == "invalid_argument"
        assert status(env, number) is RequestStatus.CHECKING_POLICY

    def test_a_decided_request_conflicts(self, env: Env) -> None:
        number = env.decided(PRIYA, "MON-27")

        with pytest.raises(ToolFailure) as caught:
            env.functions.flag_for_human_review(PRIYA, number, "Too late.")

        assert caught.value.code == "conflict"
        assert status(env, number) is RequestStatus.APPROVED
