"""get_policy_limits(role): what a role is eligible for, and how often."""

import pytest

from kestrel.mcp_server.functions import PolicyLimits, ToolFailure

from .conftest import Env


def allowance(limits: PolicyLimits, category: str):  # type: ignore[no-untyped-def]
    return next(a for a in limits.allowances if a.category == category)


class TestNormal:
    def test_lists_each_allowance_with_its_maximum(self, env: Env) -> None:
        limits = env.functions.get_policy_limits("engineering")

        assert (limits.role, limits.role_name, limits.clause) == (
            "engineering",
            "Engineering",
            "EQ-3.1",
        )
        assert allowance(limits, "monitor").maximum == 2
        assert [i.item_id for i in allowance(limits, "monitor").items] == ["MON-27"]
        assert allowance(limits, "laptop").maximum == 1

    def test_says_how_often_a_laptop_is_replaced(self, env: Env) -> None:
        limits = env.functions.get_policy_limits("engineering")

        assert (limits.laptop_refresh_months, limits.refresh_clause) == (48, "EQ-4.1")

    def test_lists_consumables_and_the_thresholds(self, env: Env) -> None:
        limits = env.functions.get_policy_limits("engineering")

        assert "KB-STD" in [i.item_id for i in limits.consumables]
        assert limits.consumable_max_per_request == 2
        assert limits.exception_threshold_usd == 2500

    def test_executives_refresh_sooner(self, env: Env) -> None:
        assert env.functions.get_policy_limits("executive").laptop_refresh_months == 36


class TestEdges:
    def test_contractor_laptops_are_never_refreshed(self, env: Env) -> None:
        assert env.functions.get_policy_limits("contractor").laptop_refresh_months is None

    def test_a_role_without_an_item_does_not_list_it(self, env: Env) -> None:
        categories = [a.category for a in env.functions.get_policy_limits("sales").allowances]

        assert "dock" not in categories

    @pytest.mark.parametrize("role", ["astronaut", "", "Engineering"])
    def test_an_unknown_role_is_not_found(self, env: Env, role: str) -> None:
        with pytest.raises(ToolFailure) as caught:
            env.functions.get_policy_limits(role)

        assert caught.value.code == "not_found"
