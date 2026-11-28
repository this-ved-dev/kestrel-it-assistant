"""The deterministic policy engine, rule by rule, against the repo's real entitlements."""

from dataclasses import replace
from datetime import date

import pytest

from kestrel.domain.dates import add_months
from kestrel.domain.models import (
    AssetLocation,
    AssetState,
    Delivery,
    EmployeeStatus,
    EmploymentType,
    EscalationReason,
    Fault,
    FaultStatus,
    Outcome,
)
from kestrel.domain.policy_engine import (
    RequestSignals,
    entitlement_summary,
    evaluate,
    visibility_class,
)
from tests.factories import (
    TODAY,
    asset,
    confirmed_fault,
    employee,
    entitlements,
    line,
    request,
)

ENT = entitlements()
R = EscalationReason


def run(req, emp=None, assets=(), signals=None, today=TODAY):  # type: ignore[no-untyped-def]
    return evaluate(req, emp or employee(), assets, ENT, today, signals or RequestSignals())


def test_the_evaluation_has_the_items_result() -> None:
    evaluation = run(request(line("MON-27")))

    assert evaluation.line is not None and evaluation.line.line == line("MON-27")
    assert not hasattr(evaluation, "lines")


def test_a_signal_evaluates_no_item() -> None:
    assert run(request(line("MON-27")), signals=RequestSignals(sensitive=True)).line is None


class TestReferenceCasesInTheEngine:
    """Brief section 1, conversations 2-4, reduced to the engine's structured input."""

    def test_priya_second_monitor_is_approved_and_counts_the_home_monitor(self) -> None:
        priya = employee(employee_id="KES-1001", bundle_id="engineering")
        home_monitor = asset(
            "MON-27",
            assigned_to="KES-1001",
            location=AssetLocation.HOME,
            purchase_date=date(2025, 9, 22),
        )
        laptop = asset("LAP-16-PERF", assigned_to="KES-1001")

        result = run(
            request(
                line("MON-27"),
                justification="Second screen for the migration project",
                employee_id="KES-1001",
            ),
            priya,
            (home_monitor, laptop),
        )

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EQ-3.1", "EQ-5.1")
        (monitor_line,) = result.lines
        assert (monitor_line.held, monitor_line.maximum) == (1, 2)
        assert result.total_cost_usd == 350
        assert result.cost_tier == "A"

    def test_marcus_laptop_at_three_years_two_months_is_denied_with_a_next_step(self) -> None:
        marcus = employee(employee_id="KES-1002", bundle_id="sales", department="Sales Ops")
        laptop = asset(
            "LAP-14-STD",
            assigned_to="KES-1002",
            purchase_date=date(2023, 9, 20),
            warranty_end=date(2027, 9, 20),
        )

        result = run(
            request(line("LAP-14-STD", replacement=True), employee_id="KES-1002"),
            marcus,
            (laptop,),
        )

        assert result.outcome is Outcome.DENY
        assert result.reasons == ()
        assert result.clauses == ("EQ-4.1",)
        assert result.next_steps == ("EQ-4.2",)
        assert "2027-09-20" in result.lines[0].detail

    def test_aisha_workstation_is_escalated_as_off_catalogue_and_over_threshold(self) -> None:
        aisha = employee(employee_id="KES-1003", bundle_id="design_ux", department="Design")

        result = run(
            request(
                line("WKS-GPU"),
                justification="ML-based usability study needs local GPU training",
                employee_id="KES-1003",
            ),
            aisha,
        )

        assert result.outcome is Outcome.ESCALATE
        assert result.reasons == (R.OFF_CATALOGUE, R.OVER_COST_THRESHOLD)
        assert result.clauses == ("EQ-3.3", "EQ-11.2", "EQ-6.1")
        assert result.total_cost_usd == 6800
        assert result.cost_tier == "C"


class TestSignalsShortCircuit:
    def test_sensitive_request_is_escalated_without_evaluating_lines(self) -> None:
        result = run(request(line("MON-27")), signals=RequestSignals(sensitive=True))

        assert result.outcome is Outcome.ESCALATE
        assert result.reasons == (R.SENSITIVE,)
        assert result.clauses == ("EQ-9.1",)
        assert result.lines == ()

    def test_manipulation_is_escalated_even_for_an_approvable_item(self) -> None:
        result = run(request(line("MS-STD")), signals=RequestSignals(manipulation=True))

        assert result.outcome is Outcome.ESCALATE
        assert result.reasons == (R.MANIPULATION,)
        assert result.clauses == ("EQ-11.1",)

    def test_a_request_still_unclear_after_clarifying_is_escalated(self) -> None:
        unclear = request(line(None, description="Still unclear"))

        result = run(unclear, signals=RequestSignals(still_vague=True))

        assert result.outcome is Outcome.ESCALATE
        assert result.reasons == (R.STILL_VAGUE,)
        assert result.clauses == ("EQ-11.2",)
        assert result.lines == ()

    def test_manipulation_wins_over_still_vague(self) -> None:
        signals = RequestSignals(manipulation=True, still_vague=True)

        assert run(request(line("MS-STD")), signals=signals).reasons == (R.MANIPULATION,)

    def test_sensitive_wins_over_manipulation(self) -> None:
        result = run(
            request(line("MS-STD")), signals=RequestSignals(sensitive=True, manipulation=True)
        )

        assert result.reasons == (R.SENSITIVE,)


class TestEmployeeRecordProblems:
    @pytest.mark.parametrize(
        ("overrides", "reason", "clause"),
        [
            ({"status": EmployeeStatus.INACTIVE}, R.INACTIVE_EMPLOYEE, "EQ-11.2"),
            (
                {"pending_bundle_id": "engineering", "bundle_id": "design_ux"},
                R.ROLE_CHANGE_IN_PROGRESS,
                "EQ-11.2",
            ),
            ({"employment_type": EmploymentType.UNKNOWN}, R.CONTRACTOR_STATUS_UNCLEAR, "EQ-10.1"),
            ({"department": None}, R.INCOMPLETE_EMPLOYEE_RECORD, "EQ-11.2"),
            ({"bundle_id": None}, R.INCOMPLETE_EMPLOYEE_RECORD, "EQ-11.2"),
            ({"bundle_id": "astronaut"}, R.INCOMPLETE_EMPLOYEE_RECORD, "EQ-11.2"),
            (
                {"employment_type": EmploymentType.CONTRACTOR},
                R.CONTRACTOR_STATUS_UNCLEAR,
                "EQ-10.1",
            ),
            ({"bundle_id": "contractor"}, R.CONTRACTOR_STATUS_UNCLEAR, "EQ-10.1"),
        ],
    )
    def test_escalates_an_otherwise_approvable_request(
        self, overrides: dict[str, object], reason: EscalationReason, clause: str
    ) -> None:
        result = run(request(line("MS-STD")), employee(**overrides))

        assert result.outcome is Outcome.ESCALATE
        assert reason in result.reasons
        assert clause in result.clauses

    def test_contractor_past_end_date_is_inactive(self) -> None:
        contractor = employee(
            bundle_id="contractor",
            employment_type=EmploymentType.CONTRACTOR,
            end_date=date(2026, 11, 26),
        )

        result = run(request(line("MS-STD")), contractor)

        assert result.reasons == (R.INACTIVE_EMPLOYEE,)
        assert result.clauses == ("EQ-10.1",)


class TestConsumables:
    def test_in_bundle_consumable_is_approved_with_no_history(self) -> None:
        result = run(request(line("MS-STD", 2)))

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EQ-3.1", "EQ-7.1")
        assert result.lines[0].held is None

    def test_more_than_two_without_justification_is_denied(self) -> None:
        result = run(request(line("MS-STD", 3)))

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-7.1",)
        assert result.next_steps == ("EQ-11.1",)

    def test_quantities_add_up_across_lines(self) -> None:
        result = run(request(line("MS-STD"), line("MS-STD", 2)))

        assert result.outcome is Outcome.DENY

    def test_more_than_two_with_justification_is_escalated(self) -> None:
        result = run(request(line("HS-STD", 4), justification="Headsets for the new pod"))

        assert result.outcome is Outcome.ESCALATE
        assert result.reasons == (R.OVER_LIMIT_WITH_JUSTIFICATION,)
        assert result.clauses == ("EQ-7.1", "EQ-11.1")

    def test_consumable_outside_the_bundle_is_off_catalogue(self) -> None:
        contractor = employee(bundle_id="contractor", employment_type=EmploymentType.CONTRACTOR)

        result = run(request(line("HS-STD")), contractor)

        assert result.reasons == (R.OFF_CATALOGUE,)
        assert result.clauses == ("EQ-3.8", "EQ-11.2")


class TestOffCatalogue:
    def test_item_not_in_the_catalogue_is_escalated(self) -> None:
        result = run(request(line(None, description="16-inch MacBook Pro M5 Max")))

        assert result.outcome is Outcome.ESCALATE
        assert result.reasons == (R.OFF_CATALOGUE,)
        assert result.clauses == ("EQ-2.1", "EQ-11.2")

    def test_unknown_catalogue_id_is_treated_as_off_catalogue(self) -> None:
        result = run(request(line("PHONE-1")))

        assert result.reasons == (R.OFF_CATALOGUE,)

    def test_another_bundles_laptop_model_is_off_catalogue(self) -> None:
        sales = employee(bundle_id="sales")

        result = run(request(line("LAP-16-PERF", replacement=True)), sales)

        assert result.reasons == (R.OFF_CATALOGUE,)
        assert result.clauses == ("EQ-3.4", "EQ-11.2")


class TestMonitorsAndSingleItems:
    def test_at_the_limit_is_approved(self) -> None:
        result = run(request(line("MON-27", 2)))

        assert result.outcome is Outcome.APPROVE

    def test_over_the_limit_without_justification_is_denied(self) -> None:
        held = (asset("MON-27"), asset("MON-27", location=AssetLocation.HOME))

        result = run(request(line("MON-27")), assets=held)

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-5.1",)
        assert result.next_steps == ("EQ-11.1",)
        assert (result.lines[0].held, result.lines[0].maximum) == (2, 2)

    def test_over_the_limit_with_justification_is_escalated(self) -> None:
        held = (asset("MON-27"), asset("MON-27"))

        result = run(
            request(line("MON-27"), justification="Trading-floor style setup"), assets=held
        )

        assert result.reasons == (R.OVER_LIMIT_WITH_JUSTIFICATION,)
        assert result.clauses == ("EQ-5.1", "EQ-11.1")

    def test_retired_and_stock_items_do_not_count(self) -> None:
        held = (
            asset("MON-27", state=AssetState.RETIRED),
            asset("MON-27", state=AssetState.IN_STOCK),
        )

        result = run(request(line("MON-27", 2)), assets=held)

        assert result.outcome is Outcome.APPROVE

    def test_items_assigned_to_someone_else_do_not_count(self) -> None:
        held = (asset("MON-27", assigned_to="KES-0001"), asset("MON-27", assigned_to="KES-0001"))

        result = run(request(line("MON-27")), assets=held)

        assert result.outcome is Outcome.APPROVE

    def test_second_dock_is_denied_under_the_single_item_rule(self) -> None:
        result = run(request(line("DOCK-USBC")), assets=(asset("DOCK-USBC"),))

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-5.2",)

    def test_new_dock_is_approved(self) -> None:
        result = run(request(line("DOCK-USBC")))

        assert result.clauses == ("EQ-3.1", "EQ-5.2")


class TestLaptopReplacement:
    def laptop(self, **overrides: object):  # type: ignore[no-untyped-def]
        return asset("LAP-16-PERF", **overrides)

    def test_refresh_due_on_the_exact_day_is_approved(self) -> None:
        bought = add_months(TODAY, -48)

        result = run(
            request(line("LAP-16-PERF", replacement=True)),
            assets=(self.laptop(purchase_date=bought),),
        )

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EQ-3.1", "EQ-4.1")

    def test_one_day_before_the_refresh_is_denied(self) -> None:
        bought = add_months(TODAY, -48)
        day_before = date.fromordinal(TODAY.toordinal() - 1)

        result = run(
            request(line("LAP-16-PERF", replacement=True)),
            assets=(self.laptop(purchase_date=bought),),
            today=day_before,
        )

        assert result.outcome is Outcome.DENY

    def test_confirmed_fault_qualifies_for_early_replacement(self) -> None:
        result = run(
            request(line("LAP-16-PERF", replacement=True)),
            assets=(self.laptop(faults=(confirmed_fault(),)),),
        )

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EQ-3.1", "EQ-4.2")

    @pytest.mark.parametrize("status", [FaultStatus.REPORTED, FaultStatus.REPAIRED])
    def test_unconfirmed_or_repaired_fault_does_not_qualify(self, status: FaultStatus) -> None:
        fault = Fault(date(2026, 11, 1), "Fan noise", status)

        result = run(
            request(line("LAP-16-PERF", replacement=True)), assets=(self.laptop(faults=(fault,)),)
        )

        assert result.outcome is Outcome.DENY
        assert result.next_steps == ("EQ-4.2",)

    def test_early_replacement_with_a_business_justification_is_escalated(self) -> None:
        result = run(
            request(
                line("LAP-16-PERF", replacement=True),
                justification="Client demos need a faster machine next month",
            ),
            assets=(self.laptop(),),
        )

        assert result.reasons == (R.OVER_LIMIT_WITH_JUSTIFICATION,)
        assert result.clauses == ("EQ-4.1", "EQ-11.1")

    def test_no_laptop_on_record_is_escalated_for_new_and_replacement(self) -> None:
        for replacement in (True, False):
            result = run(request(line("LAP-16-PERF", replacement=replacement)))

            assert result.reasons == (R.NO_ASSET_RECORD,)
            assert result.clauses == ("EQ-4.3",)

    def test_a_second_laptop_is_denied(self) -> None:
        result = run(request(line("LAP-16-PERF")), assets=(self.laptop(),))

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-3.1",)

    def test_duplicate_asset_records_are_a_conflict(self) -> None:
        first = self.laptop(purchase_date=date(2020, 1, 1))
        duplicate = replace(first, asset_tag="KA-DUP")

        result = run(request(line("LAP-16-PERF", replacement=True)), assets=(first, duplicate))

        assert result.reasons == (R.ASSET_RECORD_CONFLICT,)
        assert result.clauses == ("EQ-11.2",)

    def test_a_duplicate_laptop_record_does_not_block_a_monitor(self) -> None:
        first = self.laptop()
        duplicate = replace(first, asset_tag="KA-DUP")

        result = run(request(line("MON-27")), assets=(first, duplicate))

        assert result.outcome is Outcome.APPROVE

    def test_executive_refresh_is_36_months(self) -> None:
        exec_ = employee(bundle_id="executive", department="Executive Office")
        laptop = asset("LAP-14-EXEC", purchase_date=add_months(TODAY, -36))

        result = run(request(line("LAP-14-EXEC", replacement=True)), exec_, (laptop,))

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EX-1.1", "EX-1.2")

    def test_contractor_laptops_are_not_refreshed(self) -> None:
        contractor = employee(bundle_id="contractor", employment_type=EmploymentType.CONTRACTOR)
        laptop = asset("LAP-14-STD", purchase_date=date(2018, 1, 1))

        result = run(request(line("LAP-14-STD", replacement=True)), contractor, (laptop,))

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-10.1",)
        assert result.next_steps == ("EQ-4.2",)


class TestOtherReplacements:
    def test_faulty_monitor_is_replaced(self) -> None:
        monitor = asset("MON-27", faults=(confirmed_fault(),))

        result = run(request(line("MON-27", replacement=True)), assets=(monitor,))

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EQ-3.1", "EQ-4.2")

    def test_monitor_without_a_confirmed_fault_is_not_replaced(self) -> None:
        result = run(request(line("MON-27", replacement=True)), assets=(asset("MON-27"),))

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-5.3",)
        assert result.next_steps == ("EQ-4.2",)

    def test_replacing_a_monitor_you_do_not_have_is_a_new_request(self) -> None:
        result = run(request(line("MON-27", replacement=True)))

        assert result.outcome is Outcome.APPROVE
        assert result.clauses == ("EQ-3.1", "EQ-5.1")


class TestCostAndDelivery:
    def test_exactly_at_the_threshold_is_allowed(self) -> None:
        held_laptop = asset("LAP-16-PERF", purchase_date=add_months(TODAY, -48))

        result = run(
            request(line("LAP-16-PERF", replacement=True), line("MON-27")),
            assets=(held_laptop,),
        )

        assert result.total_cost_usd == 2500
        assert result.outcome is Outcome.APPROVE
        assert result.cost_tier == "B"

    def test_just_over_the_threshold_escalates_even_in_bundle(self) -> None:
        held_laptop = asset("LAP-16-PERF", purchase_date=add_months(TODAY, -48))

        result = run(
            request(line("LAP-16-PERF", replacement=True), line("MON-27"), line("MS-STD")),
            assets=(held_laptop,),
        )

        assert result.total_cost_usd == 2535
        assert result.reasons == (R.OVER_COST_THRESHOLD,)
        assert result.clauses == ("EQ-6.1",)

    def test_in_bundle_workstation_is_escalated_on_cost(self) -> None:
        scientist = employee(bundle_id="data_science", department="Data Science")

        result = run(request(line("WKS-GPU")), scientist)

        assert result.reasons == (R.OVER_COST_THRESHOLD,)
        assert result.lines[0].outcome is Outcome.APPROVE

    def test_contractor_home_delivery_is_denied(self) -> None:
        contractor = employee(bundle_id="contractor", employment_type=EmploymentType.CONTRACTOR)

        result = run(request(line("MS-STD"), delivery=Delivery.HOME), contractor)

        assert result.outcome is Outcome.DENY
        assert result.clauses == ("EQ-10.1",)
        assert result.next_steps == ("EQ-10.1",)


class TestCombiningLines:
    def test_any_escalation_escalates_the_request(self) -> None:
        result = run(request(line("MS-STD"), line("WKS-GPU")))

        assert result.outcome is Outcome.ESCALATE
        assert [ln.outcome for ln in result.lines] == [Outcome.APPROVE, Outcome.ESCALATE]

    def test_a_denied_line_denies_the_request_but_keeps_per_line_outcomes(self) -> None:
        held = (asset("DOCK-USBC"),)

        result = run(request(line("MON-27"), line("DOCK-USBC")), assets=held)

        assert result.outcome is Outcome.DENY
        assert [ln.outcome for ln in result.lines] == [Outcome.APPROVE, Outcome.DENY]
        assert result.clauses == ("EQ-5.2",)

    def test_every_check_is_recorded_for_the_trace(self) -> None:
        result = run(request(line("MON-27")))

        rules = [check.rule for check in result.checks]
        assert rules[:5] == [
            "employee.active",
            "employee.employment_type",
            "employee.role_change",
            "employee.department",
            "employee.bundle",
        ]
        assert "line[0].limit" in rules
        assert "request.cost_threshold" in rules


class TestEntitlementSummary:
    def test_counts_home_items_toward_the_total(self) -> None:
        held = (
            asset("MON-27", location=AssetLocation.HOME),
            asset("LAP-16-PERF", purchase_date=date(2023, 6, 12)),
        )

        summary = {row.category.value: row for row in entitlement_summary(employee(), held, ENT)}

        monitors = summary["monitor"]
        assert (monitors.maximum, monitors.held, monitors.remaining, monitors.at_home) == (
            2,
            1,
            1,
            1,
        )
        assert summary["laptop"].next_refresh == date(2027, 6, 12)
        assert summary["dock"].remaining == 1

    def test_unknown_bundle_has_no_summary(self) -> None:
        assert entitlement_summary(employee(bundle_id=None), (), ENT) == ()


class TestVisibilityClass:
    def test_classes_come_from_the_record(self) -> None:
        assert visibility_class(employee(), ENT) == "standard"
        assert visibility_class(employee(bundle_id="executive"), ENT) == "executive"
        assert visibility_class(employee(department="IT"), ENT) == "it_staff"
