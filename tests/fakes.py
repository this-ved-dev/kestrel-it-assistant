"""Test doubles: the fake retrieval adapters, plus a directory and catalogue held in memory."""

from __future__ import annotations

from collections.abc import Iterable

from kestrel.adapters.fake.retrieval import HashingEmbedder, OverlapReranker
from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import Employee

__all__ = ["FixedCatalog", "HashingEmbedder", "ListedDirectory", "OverlapReranker"]


class ListedDirectory:
    """An EmployeeDirectory over a list of employees."""

    def __init__(self, employees: Iterable[Employee]) -> None:
        self._by_id = {e.employee_id: e for e in employees}

    def get(self, employee_id: str) -> Employee | None:
        return self._by_id.get(employee_id)

    def all(self) -> list[Employee]:
        return [self._by_id[k] for k in sorted(self._by_id)]

    def reviewers(self) -> list[Employee]:
        return [e for e in self.all() if e.is_reviewer]


class FixedCatalog:
    """An EntitlementCatalog that returns one fixed value."""

    def __init__(self, entitlements: Entitlements) -> None:
        self._entitlements = entitlements

    def entitlements(self) -> Entitlements:
        return self._entitlements
