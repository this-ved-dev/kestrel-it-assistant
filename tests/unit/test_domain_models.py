"""Domain models: validation rules and derived facts that the engine relies on."""

from datetime import date

import pytest

from kestrel.domain.entitlements import Allowance, CatalogueItem, ItemCategory, RoleBundle
from kestrel.domain.models import (
    Asset,
    AssetLocation,
    AssetState,
    Delivery,
    Employee,
    EmployeeStatus,
    EmploymentType,
    EquipmentRequest,
    Fault,
    FaultStatus,
    Office,
    RequestLine,
    RequestType,
    WorkArrangement,
)


def employee(**overrides: object) -> Employee:
    fields: dict[str, object] = {
        "employee_id": "KES-1001",
        "name": "Priya Raman",
        "title": "Senior Data Engineer",
        "bundle_id": "engineering",
        "department": "Data Platform",
        "manager_id": "KES-1018",
        "office": Office.NEW_YORK,
        "work_arrangement": WorkArrangement.HYBRID,
        "employment_type": EmploymentType.EMPLOYEE,
        "status": EmployeeStatus.ACTIVE,
        "hire_date": date(2021, 3, 15),
    }
    fields.update(overrides)
    return Employee(**fields)  # type: ignore[arg-type]


def asset(**overrides: object) -> Asset:
    fields: dict[str, object] = {
        "asset_tag": "KA-0001",
        "serial_number": "SN-1",
        "item_id": "MON-27",
        "category": ItemCategory.MONITOR,
        "model": "27-inch QHD monitor",
        "cost_usd": 350,
        "purchase_date": date(2025, 9, 22),
        "warranty_end": date(2028, 9, 22),
        "state": AssetState.IN_USE,
        "assigned_to": "KES-1001",
        "location": AssetLocation.HOME,
    }
    fields.update(overrides)
    return Asset(**fields)  # type: ignore[arg-type]


class TestEquipmentRequest:
    def test_a_request_is_for_one_item(self) -> None:
        request = EquipmentRequest("KES-1001", RequestLine("MON-27", quantity=2), Delivery.OFFICE)

        assert request.item == RequestLine("MON-27", quantity=2)
        assert not hasattr(request, "lines")

    @pytest.mark.parametrize("quantity", [0, -1])
    def test_quantity_must_be_positive(self, quantity: int) -> None:
        with pytest.raises(ValueError, match="quantity"):
            RequestLine(item_id="MON-27", quantity=quantity)

    def test_a_line_names_a_catalogue_item_or_describes_one(self) -> None:
        with pytest.raises(ValueError, match="item_id or a description"):
            RequestLine(item_id=None)

    def test_blank_justification_counts_as_none(self) -> None:
        request = EquipmentRequest(
            employee_id="KES-1001",
            item=RequestLine(item_id="MON-27"),
            delivery=Delivery.HOME,
            justification="   ",
        )

        assert request.justification is None


class TestEmployee:
    def test_contract_past_its_end_date_is_not_active(self) -> None:
        contractor = employee(
            employment_type=EmploymentType.CONTRACTOR, end_date=date(2026, 10, 31)
        )

        assert contractor.is_active_on(date(2026, 10, 31))
        assert not contractor.is_active_on(date(2026, 11, 1))

    def test_inactive_status_is_never_active(self) -> None:
        assert not employee(status=EmployeeStatus.INACTIVE).is_active_on(date(2026, 1, 1))

    def test_role_change_in_progress(self) -> None:
        assert employee(pending_bundle_id="data_science").role_change_in_progress
        assert not employee().role_change_in_progress


class TestAsset:
    @pytest.mark.parametrize(
        ("state", "held"),
        [
            (AssetState.IN_USE, True),
            (AssetState.IN_REPAIR, True),
            (AssetState.RETIRED, False),
            (AssetState.IN_STOCK, False),
        ],
    )
    def test_counts_as_held_only_while_in_use_or_in_repair(
        self, state: AssetState, held: bool
    ) -> None:
        assert asset(state=state).is_held is held

    def test_only_a_confirmed_open_fault_qualifies(self) -> None:
        reported = Fault(date(2026, 11, 1), "flicker", FaultStatus.REPORTED)
        repaired = Fault(date(2026, 1, 1), "battery", FaultStatus.REPAIRED)
        confirmed = Fault(date(2026, 11, 10), "battery swelling", FaultStatus.CONFIRMED)

        assert not asset(faults=(reported, repaired)).has_confirmed_fault
        assert asset(faults=(reported, confirmed)).has_confirmed_fault


class TestRoleBundle:
    def test_allowance_lookup_by_item(self) -> None:
        monitors = Allowance(ItemCategory.MONITOR, frozenset({"MON-27"}), 2)
        bundle = RoleBundle(
            bundle_id="engineering",
            name="Engineering",
            clause="EQ-3.1",
            allowances=(monitors,),
            consumables=frozenset({"MS-STD"}),
            laptop_refresh_months=48,
            refresh_clause="EQ-4.1",
        )

        assert bundle.allowance_for("MON-27") is monitors
        assert bundle.allowance_for("WKS-GPU") is None
        assert bundle.includes("MS-STD")
        assert not bundle.includes("WKS-GPU")


def test_catalogue_item_rejects_negative_cost() -> None:
    with pytest.raises(ValueError, match="cost"):
        CatalogueItem("MON-27", "Monitor", ItemCategory.MONITOR, -1, tracked=True)


def test_request_type_values_match_the_taxonomy() -> None:
    assert {t.value for t in RequestType} == {
        "policy_question",
        "entitlement_or_equipment_query",
        "in_bundle_request",
        "replacement_refresh",
        "over_limit_with_justification",
        "off_catalogue",
        "multi_item",
        "vague",
        "status_check",
        "fault_report",
        "sensitive",
        "suspected_manipulation",
    }
