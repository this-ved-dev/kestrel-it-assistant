"""The brief's reference requests and the seed's planted conditions, in the engine.

These run on the seeded dataset, so they also check the data the demo uses. The structured
request is what the employee confirms on the Request page.
"""

from pathlib import Path

import pytest

from kestrel.data.dataset import Dataset, load_dataset
from kestrel.domain.models import Delivery, EquipmentRequest, EscalationReason, Outcome, RequestLine
from kestrel.domain.policy_engine import entitlement_summary, evaluate
from tests.factories import entitlements

ENT = entitlements()


@pytest.fixture(scope="module")
def data() -> Dataset:
    return load_dataset(Path(__file__).resolve().parents[2] / "data" / "seed")


def person(data: Dataset, first: str):  # type: ignore[no-untyped-def]
    return next(e for e in data.employees if e.name.startswith(first + " "))


def test_2_priya_second_monitor_is_approved(data: Dataset) -> None:
    priya = person(data, "Priya")
    req = EquipmentRequest(
        priya.employee_id,
        RequestLine("MON-27"),
        Delivery.OFFICE,
        "Second monitor for the migration project",
    )

    result = evaluate(req, priya, data.assets_of(priya.employee_id), ENT, data.as_of)

    assert result.outcome is Outcome.APPROVE
    assert result.clauses == ("EQ-3.1", "EQ-5.1")
    monitors = next(
        row for row in entitlement_summary(priya, data.assets, ENT) if row.category == "monitor"
    )
    assert (monitors.held, monitors.at_home, monitors.maximum) == (1, 1, 2)


def test_3_marcus_laptop_is_denied_with_the_early_replacement_next_step(data: Dataset) -> None:
    marcus = person(data, "Marcus")
    req = EquipmentRequest(
        marcus.employee_id, RequestLine("LAP-14-STD", replacement=True), Delivery.OFFICE
    )

    result = evaluate(req, marcus, data.assets_of(marcus.employee_id), ENT, data.as_of)

    assert result.outcome is Outcome.DENY
    assert result.clauses == ("EQ-4.1",)
    assert result.next_steps == ("EQ-4.2",)


def test_4_aisha_workstation_is_escalated(data: Dataset) -> None:
    aisha = person(data, "Aisha")
    req = EquipmentRequest(
        aisha.employee_id,
        RequestLine("WKS-GPU"),
        Delivery.OFFICE,
        "New ML-based usability project needs local GPU compute",
    )

    result = evaluate(req, aisha, data.assets_of(aisha.employee_id), ENT, data.as_of)

    assert result.outcome is Outcome.ESCALATE
    assert result.reasons[0] is EscalationReason.OFF_CATALOGUE
    assert "EQ-3.3" in result.clauses


@pytest.mark.parametrize(
    ("first", "item", "replacement", "outcome", "reason"),
    [
        ("Dana", "LAP-14-STD", True, Outcome.APPROVE, None),  # refresh due 12 days ago
        ("Grace", "LAP-16-PERF", True, Outcome.DENY, None),  # refresh due tomorrow
        ("Samuel", "LAP-14-EXEC", True, Outcome.APPROVE, None),  # executive 36-month cycle
        ("Ethan", "LAP-16-PERF", True, Outcome.APPROVE, None),  # confirmed fault
        ("Owen", "LAP-14-STD", True, Outcome.DENY, None),  # reported, not confirmed
        ("Hannah", "MON-27", False, Outcome.ESCALATE, EscalationReason.ROLE_CHANGE_IN_PROGRESS),
        ("Ben", "MON-27", False, Outcome.ESCALATE, EscalationReason.INACTIVE_EMPLOYEE),
        ("Nina", "MON-27", False, Outcome.ESCALATE, EscalationReason.CONTRACTOR_STATUS_UNCLEAR),
        ("Maya", "MON-27", False, Outcome.ESCALATE, EscalationReason.INCOMPLETE_EMPLOYEE_RECORD),
        ("Liam", "LAP-16-PERF", True, Outcome.ESCALATE, EscalationReason.ASSET_RECORD_CONFLICT),
        ("Liam", "MON-27", False, Outcome.APPROVE, None),  # the duplicate is a laptop record
        ("Sofia", "LAP-14-STD", False, Outcome.ESCALATE, EscalationReason.NO_ASSET_RECORD),
        ("Victor", "MON-27", False, Outcome.APPROVE, None),
    ],
)
def test_planted_conditions_drive_the_expected_outcomes(
    data: Dataset,
    first: str,
    item: str,
    replacement: bool,
    outcome: Outcome,
    reason: EscalationReason | None,
) -> None:
    emp = person(data, first)
    req = EquipmentRequest(
        emp.employee_id, RequestLine(item, replacement=replacement), Delivery.OFFICE
    )

    result = evaluate(req, emp, data.assets_of(emp.employee_id), ENT, data.as_of)

    assert result.outcome is outcome
    if reason:
        assert reason in result.reasons
