"""get_employee_info(employee_id): role, tenure and equipment on file."""

from datetime import date

import pytest

from kestrel.mcp_server.functions import ToolFailure

from .conftest import ETHAN, HANNAH, MAYA, OWEN, PRIYA, Env


class TestNormal:
    def test_returns_the_role_and_tenure(self, env: Env) -> None:
        info = env.functions.get_employee_info(PRIYA)

        assert (info.employee_id, info.name, info.role) == (PRIYA, "Priya Raman", "engineering")
        assert info.role_name == "Engineering"
        assert info.hire_date == date(2021, 3, 15)
        assert info.tenure_months == 68  # to the policy date, 2026-11-27
        assert (info.employment_type, info.status) == ("employee", "active")

    def test_lists_the_equipment_on_file(self, env: Env) -> None:
        equipment = env.functions.get_employee_info(PRIYA).equipment

        assert [e.asset_tag for e in equipment] == ["KA-0001", "KA-0002"]
        monitor = equipment[1]
        assert (monitor.item_id, monitor.category, monitor.location) == (
            "MON-27",
            "monitor",
            "home",
        )
        assert monitor.purchase_date == date(2025, 9, 22)
        assert monitor.confirmed_faults == []

    def test_reports_faults_it_has_confirmed(self, env: Env) -> None:
        equipment = env.functions.get_employee_info(ETHAN).equipment

        faults = [f for item in equipment for f in item.confirmed_faults]
        assert faults == ["Battery swelling; diagnosed by IT"]

    def test_leaves_out_a_fault_it_has_not_confirmed(self, env: Env) -> None:
        equipment = env.functions.get_employee_info(OWEN).equipment

        assert equipment and all(item.confirmed_faults == [] for item in equipment)

    def test_shows_a_role_change_in_progress(self, env: Env) -> None:
        assert env.functions.get_employee_info(HANNAH).pending_role == "engineering"


class TestEdges:
    def test_an_employee_with_nothing_on_file_has_an_empty_list(self, env: Env) -> None:
        assert env.functions.get_employee_info(MAYA).equipment == []

    @pytest.mark.parametrize("employee_id", ["KES-9999", "", "priya", "KES-1001 "])
    def test_an_unknown_employee_is_not_found(self, env: Env, employee_id: str) -> None:
        with pytest.raises(ToolFailure) as caught:
            env.functions.get_employee_info(employee_id)

        assert caught.value.code == "not_found"
