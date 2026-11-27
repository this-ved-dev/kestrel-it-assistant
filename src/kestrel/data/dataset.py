"""Load the seed dataset (``data/seed/*.json``) into domain objects."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from kestrel.domain.entitlements import ItemCategory
from kestrel.domain.models import (
    Asset,
    AssetLocation,
    AssetState,
    Employee,
    EmployeeStatus,
    EmploymentType,
    Fault,
    FaultStatus,
    Office,
    WorkArrangement,
)


@dataclass(frozen=True)
class Dataset:
    """The systems-of-record seed.

    Attributes:
        as_of: The date the dataset describes; the demo clock and the golden set use it.
        employees: The HR feed.
        assets: The asset register.
    """

    as_of: date
    employees: tuple[Employee, ...]
    assets: tuple[Asset, ...]

    def employee(self, employee_id: str) -> Employee:
        """Return one employee.

        Raises:
            KeyError: If there is no such employee.
        """
        for emp in self.employees:
            if emp.employee_id == employee_id:
                return emp
        raise KeyError(employee_id)

    def assets_of(self, employee_id: str) -> tuple[Asset, ...]:
        """Every asset record assigned to the employee, held or not."""
        return tuple(a for a in self.assets if a.assigned_to == employee_id)


def load_dataset(directory: Path) -> Dataset:
    """Read ``employees.json`` and ``assets.json`` from ``directory``.

    Raises:
        ValueError: If the two files disagree on ``as_of``.
    """
    people = json.loads((directory / "employees.json").read_text(encoding="utf-8"))
    register = json.loads((directory / "assets.json").read_text(encoding="utf-8"))
    if people["as_of"] != register["as_of"]:
        raise ValueError("employees.json and assets.json have different as_of dates")
    return Dataset(
        as_of=date.fromisoformat(people["as_of"]),
        employees=tuple(employee_from_dict(raw) for raw in people["employees"]),
        assets=tuple(asset_from_dict(raw) for raw in register["assets"]),
    )


def _date(value: str | None) -> date | None:
    return None if value is None else date.fromisoformat(value)


def employee_from_dict(raw: Mapping[str, Any]) -> Employee:
    """Build an employee from its seed-file (or database row) fields."""
    return Employee(
        employee_id=raw["employee_id"],
        name=raw["name"],
        title=raw["title"],
        bundle_id=raw["bundle_id"],
        department=raw["department"],
        manager_id=raw["manager_id"],
        office=Office(raw["office"]),
        work_arrangement=WorkArrangement(raw["work_arrangement"]),
        employment_type=EmploymentType(raw["employment_type"]),
        status=EmployeeStatus(raw["status"]),
        hire_date=date.fromisoformat(raw["hire_date"]),
        end_date=_date(raw["end_date"]),
        pending_bundle_id=raw["pending_bundle_id"],
        is_reviewer=bool(raw["is_reviewer"]),
    )


def asset_from_dict(raw: Mapping[str, Any]) -> Asset:
    """Build an asset from its seed-file fields; ``faults`` is a list of fault dicts."""
    return Asset(
        asset_tag=raw["asset_tag"],
        serial_number=raw["serial_number"],
        item_id=raw["item_id"],
        category=ItemCategory(raw["category"]),
        model=raw["model"],
        cost_usd=int(raw["cost_usd"]),
        purchase_date=date.fromisoformat(raw["purchase_date"]),
        warranty_end=date.fromisoformat(raw["warranty_end"]),
        state=AssetState(raw["state"]),
        assigned_to=raw["assigned_to"],
        location=AssetLocation(raw["location"]),
        faults=tuple(
            Fault(date.fromisoformat(f["logged_on"]), f["summary"], FaultStatus(f["status"]))
            for f in raw["faults"]
        ),
    )


def employee_to_dict(emp: Employee) -> dict[str, Any]:
    """The seed-file fields of an employee (the inverse of :func:`employee_from_dict`)."""
    return {
        "employee_id": emp.employee_id,
        "name": emp.name,
        "title": emp.title,
        "bundle_id": emp.bundle_id,
        "department": emp.department,
        "manager_id": emp.manager_id,
        "office": emp.office.value,
        "work_arrangement": emp.work_arrangement.value,
        "employment_type": emp.employment_type.value,
        "status": emp.status.value,
        "hire_date": emp.hire_date.isoformat(),
        "end_date": None if emp.end_date is None else emp.end_date.isoformat(),
        "pending_bundle_id": emp.pending_bundle_id,
        "is_reviewer": emp.is_reviewer,
    }


def asset_to_dict(asset: Asset) -> dict[str, Any]:
    """The seed-file fields of an asset (the inverse of :func:`asset_from_dict`)."""
    return {
        "asset_tag": asset.asset_tag,
        "serial_number": asset.serial_number,
        "item_id": asset.item_id,
        "category": asset.category.value,
        "model": asset.model,
        "cost_usd": asset.cost_usd,
        "purchase_date": asset.purchase_date.isoformat(),
        "warranty_end": asset.warranty_end.isoformat(),
        "state": asset.state.value,
        "assigned_to": asset.assigned_to,
        "location": asset.location.value,
        "faults": [
            {"logged_on": f.logged_on.isoformat(), "summary": f.summary, "status": f.status.value}
            for f in asset.faults
        ],
    }
