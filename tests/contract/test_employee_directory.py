"""EmployeeDirectory contract: every adapter returns the HR record exactly as seeded."""

from kestrel.data.dataset import Dataset
from kestrel.ports.records import EmployeeDirectory


def test_returns_the_seeded_employee(directory: EmployeeDirectory, dataset: Dataset) -> None:
    for emp in dataset.employees:
        assert directory.get(emp.employee_id) == emp


def test_unknown_employee_is_none(directory: EmployeeDirectory) -> None:
    assert directory.get("KES-9999") is None


def test_lists_everyone_in_id_order(directory: EmployeeDirectory, dataset: Dataset) -> None:
    assert directory.all() == sorted(dataset.employees, key=lambda e: e.employee_id)


def test_reviewers_are_dana_and_tom(directory: EmployeeDirectory) -> None:
    assert [e.employee_id for e in directory.reviewers()] == ["KES-1004", "KES-1005"]


def test_planted_record_problems_survive(directory: EmployeeDirectory) -> None:
    """Nulls and pending changes must round-trip, or the gate can't see them."""
    maya, hannah, ben = (directory.get(i) for i in ("KES-1017", "KES-1013", "KES-1016"))

    assert maya is not None and maya.department is None
    assert hannah is not None and hannah.pending_bundle_id == "engineering"
    assert ben is not None and ben.end_date is not None
