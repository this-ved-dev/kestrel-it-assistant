"""AssetInventory contract: every adapter returns the asset register exactly as seeded."""

from kestrel.data.dataset import Dataset
from kestrel.ports.records import AssetInventory


def test_assets_of_each_employee_in_tag_order(inventory: AssetInventory, dataset: Dataset) -> None:
    for emp in dataset.employees:
        expected = sorted(dataset.assets_of(emp.employee_id), key=lambda a: a.asset_tag)
        assert inventory.assets_of(emp.employee_id) == expected, emp.employee_id


def test_get_by_tag(inventory: AssetInventory, dataset: Dataset) -> None:
    for asset in dataset.assets:
        assert inventory.get(asset.asset_tag) == asset


def test_unknown_tag_and_employee(inventory: AssetInventory) -> None:
    assert inventory.get("KA-9999") is None
    assert inventory.assets_of("KES-9999") == []


def test_duplicate_serial_is_visible(inventory: AssetInventory) -> None:
    """KA-0014 and KA-0015 share a serial: the planted asset-record conflict."""
    serial = inventory.get("KA-0014")
    assert serial is not None

    assert [a.asset_tag for a in inventory.with_serial(serial.serial_number)] == [
        "KA-0014",
        "KA-0015",
    ]


def test_faults_round_trip_in_order(inventory: AssetInventory, dataset: Dataset) -> None:
    faulty = [a for a in dataset.assets if a.faults]
    assert faulty

    for asset in faulty:
        found = inventory.get(asset.asset_tag)
        assert found is not None and found.faults == asset.faults
