"""The seeded synthetic dataset: reproducible, internally consistent, with planted problems."""

from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from kestrel.data.dataset import Dataset, load_dataset
from kestrel.data.seed import AS_OF, render_seed_files
from kestrel.domain.dates import whole_months_between
from kestrel.domain.entitlements import ItemCategory
from kestrel.domain.models import (
    AssetLocation,
    Employee,
    EmployeeStatus,
    EmploymentType,
    FaultStatus,
)
from tests.factories import entitlements

SEED_DIR = Path(__file__).resolve().parents[2] / "data" / "seed"
ENT = entitlements()


@pytest.fixture(scope="module")
def data() -> Dataset:
    return load_dataset(SEED_DIR)


def by_name(data: Dataset, first_name: str) -> Employee:
    (match,) = [e for e in data.employees if e.name.split()[0] == first_name]
    return match


def test_committed_files_match_the_generator_byte_for_byte() -> None:
    """The fixed seed makes the dataset reproducible; edit the generator, not the JSON."""
    for name, text in render_seed_files().items():
        assert (SEED_DIR / name).read_text(encoding="utf-8") == text, name


def test_twenty_employees_and_twenty_assets(data: Dataset) -> None:
    assert len(data.employees) == 20
    assert len(data.assets) == 20
    assert data.as_of == AS_OF == date(2026, 11, 27)


def test_ids_are_unique(data: Dataset) -> None:
    assert len({e.employee_id for e in data.employees}) == 20
    assert len({a.asset_tag for a in data.assets}) == 20


def test_named_personas_are_present(data: Dataset) -> None:
    names = {e.name.split()[0] for e in data.employees}

    assert {"Priya", "Marcus", "Aisha", "Dana", "Tom", "Lena", "Raj"} <= names


def test_every_role_bundle_has_an_employee(data: Dataset) -> None:
    assert {e.bundle_id for e in data.employees} >= set(ENT.bundles)


def test_references_resolve(data: Dataset) -> None:
    ids = {e.employee_id for e in data.employees}
    for emp in data.employees:
        assert emp.manager_id is None or emp.manager_id in ids, emp.name
        assert emp.bundle_id is None or emp.bundle_id in ENT.bundles, emp.name
        assert emp.pending_bundle_id is None or emp.pending_bundle_id in ENT.bundles
    for a in data.assets:
        assert a.assigned_to is None or a.assigned_to in ids, a.asset_tag
        item = ENT.catalogue[a.item_id]
        assert item.tracked and item.category is a.category, a.asset_tag
        assert a.cost_usd == item.cost_usd
        assert a.purchase_date <= a.warranty_end
        assert a.purchase_date <= AS_OF


def test_exactly_one_person_has_no_manager(data: Dataset) -> None:
    assert [e.title for e in data.employees if e.manager_id is None] == ["Chief Executive Officer"]


def test_reviewers_are_the_it_team(data: Dataset) -> None:
    reviewers = {e.name.split()[0] for e in data.employees if e.is_reviewer}

    assert reviewers == {"Dana", "Tom"}


class TestReferenceFacts:
    """The facts the brief's reference conversations depend on."""

    def test_priya_has_one_monitor_at_home_issued_14_months_ago(self, data: Dataset) -> None:
        priya = by_name(data, "Priya")
        monitors = [
            a for a in data.assets_of(priya.employee_id) if a.category is ItemCategory.MONITOR
        ]

        (monitor,) = monitors
        assert priya.bundle_id == "engineering"
        assert priya.title == "Senior Data Engineer"
        assert priya.department == "Data Platform"
        assert monitor.location is AssetLocation.HOME
        assert whole_months_between(monitor.purchase_date, AS_OF) == 14

    def test_marcus_laptop_is_3_years_2_months_under_warranty_with_no_faults(
        self, data: Dataset
    ) -> None:
        marcus = by_name(data, "Marcus")
        (laptop,) = [
            a for a in data.assets_of(marcus.employee_id) if a.category is ItemCategory.LAPTOP
        ]

        assert marcus.bundle_id == "sales"
        assert whole_months_between(laptop.purchase_date, AS_OF) == 38
        assert laptop.under_warranty_on(AS_OF)
        assert laptop.faults == ()

    def test_aisha_is_a_ux_researcher_whose_bundle_has_no_workstation(self, data: Dataset) -> None:
        aisha = by_name(data, "Aisha")

        assert aisha.title == "UX Researcher"
        assert not ENT.bundles[aisha.bundle_id or ""].includes("WKS-GPU")


class TestPlantedProblems:
    def test_a_role_change_in_progress(self, data: Dataset) -> None:
        assert [e.name for e in data.employees if e.role_change_in_progress] == ["Hannah Brooks"]

    def test_an_inactive_user_with_assigned_assets(self, data: Dataset) -> None:
        inactive = [e for e in data.employees if e.status is EmployeeStatus.INACTIVE]

        (ben,) = inactive
        assert ben.end_date is not None and ben.end_date < AS_OF
        assert any(a.is_held for a in data.assets_of(ben.employee_id))

    def test_unclear_contractor_status(self, data: Dataset) -> None:
        unclear = [e.name for e in data.employees if e.employment_type is EmploymentType.UNKNOWN]

        assert unclear == ["Nina Kowalski"]

    def test_one_clear_contractor(self, data: Dataset) -> None:
        contractors = [e for e in data.employees if e.employment_type is EmploymentType.CONTRACTOR]

        (victor,) = contractors
        assert victor.bundle_id == "contractor"
        assert victor.end_date is not None and victor.end_date > AS_OF

    def test_a_duplicate_asset_record_that_counts_toward_the_twenty(self, data: Dataset) -> None:
        serials = Counter(a.serial_number for a in data.assets)
        (duplicated,) = [s for s, n in serials.items() if n > 1]
        tags = sorted(a.asset_tag for a in data.assets if a.serial_number == duplicated)

        assert len(tags) == 2

    def test_a_missing_department(self, data: Dataset) -> None:
        assert [e.name for e in data.employees if e.department is None] == ["Maya Thompson"]

    def test_consumables_have_no_asset_records(self, data: Dataset) -> None:
        """Untracked: "no history" for a mouse means nothing; for a laptop it means a lot."""
        assert all(ENT.catalogue[a.item_id].tracked for a in data.assets)

    def test_some_active_employees_have_no_tracked_laptop(self, data: Dataset) -> None:
        with_laptop = {a.assigned_to for a in data.assets if a.category is ItemCategory.LAPTOP}
        without = [
            e.name
            for e in data.employees
            if e.employee_id not in with_laptop and e.status is EmployeeStatus.ACTIVE
        ]

        assert "Sofia Rossi" in without

    def test_fault_histories_cover_confirmed_and_reported(self, data: Dataset) -> None:
        statuses = {f.status for a in data.assets for f in a.faults}

        assert {FaultStatus.CONFIRMED, FaultStatus.REPORTED} <= statuses
