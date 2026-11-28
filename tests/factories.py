"""Small builders for domain objects in tests. Defaults describe a clean, active engineer."""

from __future__ import annotations

from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

from kestrel.data.entitlements import load_entitlements
from kestrel.domain.entitlements import Entitlements, ItemCategory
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
    WorkArrangement,
)

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 11, 27)

_CATEGORY = {
    "LAP-14-STD": ItemCategory.LAPTOP,
    "LAP-16-PERF": ItemCategory.LAPTOP,
    "LAP-14-EXEC": ItemCategory.LAPTOP,
    "WKS-GPU": ItemCategory.WORKSTATION,
    "MON-27": ItemCategory.MONITOR,
    "DOCK-USBC": ItemCategory.DOCK,
    "TAB-11": ItemCategory.TABLET,
}


@cache
def entitlements() -> Entitlements:
    """The repo's real structured policy."""
    return load_entitlements(ROOT / "policy" / "entitlements.yaml")


def employee(**overrides: Any) -> Employee:
    fields: dict[str, Any] = {
        "employee_id": "KES-9001",
        "name": "Test Engineer",
        "title": "Software Engineer",
        "bundle_id": "engineering",
        "department": "Data Platform",
        "manager_id": "KES-9000",
        "office": Office.NEW_YORK,
        "work_arrangement": WorkArrangement.HYBRID,
        "employment_type": EmploymentType.EMPLOYEE,
        "status": EmployeeStatus.ACTIVE,
        "hire_date": date(2020, 1, 6),
    }
    fields.update(overrides)
    return Employee(**fields)


_serial = iter(range(1, 1_000_000))


def asset(item_id: str = "LAP-16-PERF", **overrides: Any) -> Asset:
    n = next(_serial)
    fields: dict[str, Any] = {
        "asset_tag": f"KA-T{n:05d}",
        "serial_number": f"SN-T{n:05d}",
        "item_id": item_id,
        "category": _CATEGORY[item_id],
        "model": item_id,
        "cost_usd": entitlements().catalogue[item_id].cost_usd,
        "purchase_date": date(2024, 6, 1),
        "warranty_end": date(2028, 6, 1),
        "state": AssetState.IN_USE,
        "assigned_to": "KES-9001",
        "location": AssetLocation.OFFICE,
    }
    fields.update(overrides)
    return Asset(**fields)


def confirmed_fault() -> Fault:
    return Fault(date(2026, 11, 10), "Battery swelling", FaultStatus.CONFIRMED)


def request(
    item: RequestLine,
    *,
    justification: str | None = None,
    delivery: Delivery = Delivery.OFFICE,
    employee_id: str = "KES-9001",
) -> EquipmentRequest:
    return EquipmentRequest(
        employee_id=employee_id, item=item, delivery=delivery, justification=justification
    )


def line(item_id: str | None, quantity: int = 1, **kwargs: Any) -> RequestLine:
    return RequestLine(item_id=item_id, quantity=quantity, **kwargs)
