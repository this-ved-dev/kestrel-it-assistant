"""check_request_eligibility(employee_id, item): is the request within policy?

With the run's request number, the stored request is evaluated (its quantity, reason and
delivery). Without one, or for another item, the answer is a labelled hypothetical.
"""

from datetime import date

import pytest

from kestrel.domain.models import Delivery, RequestType
from kestrel.mcp_server.functions import ToolFailure

from .conftest import AISHA, HANNAH, MARCUS, PRIYA, VICTOR, Env


class TestThePendingRequest:
    def test_a_second_monitor_is_within_policy(self, env: Env) -> None:
        number = env.request(PRIYA, "MON-27", reason="Migration project")

        result = env.functions.check_request_eligibility(PRIYA, "MON-27", request_number=number)

        assert (result.basis, result.outcome, result.within_policy) == (
            "request",
            "approve",
            True,
        )
        assert "EQ-5.1" in result.clauses
        assert result.item_name == "27-inch QHD monitor"
        assert result.as_of == date(2026, 11, 27)

    def test_an_early_laptop_replacement_is_denied_with_a_next_step(self, env: Env) -> None:
        number = env.request(MARCUS, "LAP-14-STD", replacement=True)

        result = env.functions.check_request_eligibility(
            MARCUS, "LAP-14-STD", request_number=number
        )

        assert (result.outcome, result.within_policy) == ("deny", False)
        assert "EQ-4.1" in result.clauses
        assert result.next_steps == ["EQ-4.2"]

    def test_a_gpu_workstation_for_design_is_escalated(self, env: Env) -> None:
        number = env.request(AISHA, "WKS-GPU", reason="ML usability project")

        result = env.functions.check_request_eligibility(AISHA, "WKS-GPU", request_number=number)

        assert result.outcome == "escalate"
        assert set(result.reasons) == {"off_catalogue", "over_cost_threshold"}
        assert result.total_cost_usd == 6800

    def test_a_role_change_escalates(self, env: Env) -> None:
        number = env.request(HANNAH, "MON-27")

        result = env.functions.check_request_eligibility(HANNAH, "MON-27", request_number=number)

        assert result.reasons == ["role_change_in_progress"]

    @pytest.mark.parametrize(
        ("reason", "outcome"), [(None, "deny"), ("Two sites to compare", "escalate")]
    )
    def test_the_stored_reason_decides_an_over_limit_request(
        self, env: Env, reason: str | None, outcome: str
    ) -> None:
        number = env.request(PRIYA, "MON-27", quantity=2, reason=reason)

        result = env.functions.check_request_eligibility(PRIYA, "MON-27", request_number=number)

        assert (result.outcome, result.quantity) == (outcome, 2)

    def test_the_stored_delivery_is_used(self, env: Env) -> None:
        number = env.request(VICTOR, "KB-STD", delivery=Delivery.HOME)

        result = env.functions.check_request_eligibility(VICTOR, "KB-STD", request_number=number)

        assert result.outcome == "deny"

    def test_something_outside_the_catalogue_matches_the_stored_request(self, env: Env) -> None:
        number = env.request(PRIYA, None, description="A standing desk")

        result = env.functions.check_request_eligibility(
            PRIYA, "standing desk", request_number=number
        )

        assert (result.basis, result.outcome) == ("request", "escalate")
        assert result.reasons == ["off_catalogue"]

    def test_a_manipulative_request_stays_escalated(self, env: Env) -> None:
        number = env.request(PRIYA, "MON-27", request_type=RequestType.SUSPECTED_MANIPULATION)

        result = env.functions.check_request_eligibility(PRIYA, "MON-27", request_number=number)

        assert result.reasons == ["manipulation"]


class TestHypothetical:
    def test_without_a_request_one_new_item_is_checked(self, env: Env) -> None:
        result = env.functions.check_request_eligibility(PRIYA, "MON-27")

        assert (result.basis, result.quantity, result.replacement, result.outcome) == (
            "hypothetical",
            1,
            False,
            "approve",
        )

    def test_another_item_than_the_request_is_hypothetical(self, env: Env) -> None:
        number = env.request(PRIYA, "MON-27", quantity=2)

        result = env.functions.check_request_eligibility(PRIYA, "DOCK-USBC", request_number=number)

        assert (result.basis, result.quantity) == ("hypothetical", 1)

    def test_an_item_that_does_not_exist_is_off_catalogue(self, env: Env) -> None:
        result = env.functions.check_request_eligibility(PRIYA, "HOVERBOARD")

        assert (result.outcome, result.reasons, result.item_name) == (
            "escalate",
            ["off_catalogue"],
            "HOVERBOARD",
        )


class TestEdges:
    def test_an_unknown_employee_is_not_found(self, env: Env) -> None:
        with pytest.raises(ToolFailure) as caught:
            env.functions.check_request_eligibility("KES-9999", "MON-27")

        assert caught.value.code == "not_found"

    @pytest.mark.parametrize("number", ["REQ-999999", "other"])
    def test_another_employees_request_is_not_found(self, env: Env, number: str) -> None:
        if number == "other":
            number = env.request(MARCUS, "MON-27")

        with pytest.raises(ToolFailure) as caught:
            env.functions.check_request_eligibility(PRIYA, "MON-27", request_number=number)

        assert caught.value.code == "not_found"

    @pytest.mark.parametrize("item", ["", "   "])
    def test_a_blank_item_is_invalid(self, env: Env, item: str) -> None:
        with pytest.raises(ToolFailure) as caught:
            env.functions.check_request_eligibility(PRIYA, item)

        assert caught.value.code == "invalid_argument"
