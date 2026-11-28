"""In-memory systems of record."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import replace

from kestrel.domain.conversations import check_binding, rebinding_error
from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import Asset, Employee
from kestrel.domain.requests import (
    DecisionRecord,
    NewRequest,
    RequestRecord,
    RequestStatus,
    UnknownRequestError,
    WorkNote,
    format_request_number,
)
from kestrel.ports.clock import Clock


class InMemoryEmployeeDirectory:
    """Employees held in a dict."""

    def __init__(self, employees: Iterable[Employee]) -> None:
        self._by_id = {e.employee_id: e for e in employees}

    def get(self, employee_id: str) -> Employee | None:
        """Return the employee, or None."""
        return self._by_id.get(employee_id)

    def all(self) -> list[Employee]:
        """Every employee, in ID order."""
        return [self._by_id[k] for k in sorted(self._by_id)]

    def reviewers(self) -> list[Employee]:
        """Reviewers, in ID order."""
        return [e for e in self.all() if e.is_reviewer]


class InMemoryAssetInventory:
    """Assets held in a list."""

    def __init__(self, assets: Iterable[Asset]) -> None:
        self._assets = sorted(assets, key=lambda a: a.asset_tag)

    def assets_of(self, employee_id: str) -> list[Asset]:
        """The employee's asset records, in tag order."""
        return [a for a in self._assets if a.assigned_to == employee_id]

    def get(self, asset_tag: str) -> Asset | None:
        """Return the asset, or None."""
        return next((a for a in self._assets if a.asset_tag == asset_tag), None)

    def with_serial(self, serial_number: str) -> list[Asset]:
        """Records sharing this serial, in tag order."""
        return [a for a in self._assets if a.serial_number == serial_number]


class InMemoryEntitlementCatalog:
    """A fixed :class:`Entitlements` value."""

    def __init__(self, entitlements: Entitlements) -> None:
        self._entitlements = entitlements

    def entitlements(self) -> Entitlements:
        """The entitlements this catalog was built with."""
        return self._entitlements


class InMemoryTicketingSystem:
    """Requests held in a dict, in creation order."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._records: dict[str, RequestRecord] = {}

    def create(self, new: NewRequest) -> RequestRecord:
        """Open a request, or return the one with the same idempotency key."""
        for record in self._records.values():
            if record.idempotency_key == new.idempotency_key:
                return record
        number = format_request_number(len(self._records) + 1)
        record = RequestRecord.open(new, number, self._clock.now())
        self._records[number] = record
        return record

    def get(self, request_number: str) -> RequestRecord | None:
        """Return the request, or None."""
        return self._records.get(request_number)

    def list_for_employee(self, employee_id: str) -> list[RequestRecord]:
        """The employee's requests, newest first."""
        mine = [r for r in self._records.values() if r.employee_id == employee_id]
        return sorted(mine, key=lambda r: (r.created_at, r.request_number), reverse=True)

    def list_by_status(self, statuses: Collection[RequestStatus]) -> list[RequestRecord]:
        """Requests in these statuses, oldest first."""
        found = [r for r in self._records.values() if r.status in statuses]
        return sorted(found, key=lambda r: (r.created_at, r.request_number))

    def set_status(self, request_number: str, status: RequestStatus) -> RequestRecord:
        """Move the request to ``status``."""
        return self._update(request_number, lambda r: replace(r, status=status))

    def record_decision(self, request_number: str, decision: DecisionRecord) -> RequestRecord:
        """Write the decision back."""
        at = self._clock.now()
        return self._update(request_number, lambda r: r.decided(decision, at))

    def add_work_note(self, request_number: str, author: str, text: str) -> RequestRecord:
        """Append a work note."""
        note = WorkNote(self._clock.now(), author, text)
        return self._update(request_number, lambda r: r.noted(note))

    def assign(self, request_number: str, assignee: str) -> RequestRecord:
        """Assign the request."""
        return self._update(request_number, lambda r: replace(r, assigned_to=assignee))

    def _update(
        self, request_number: str, change: Callable[[RequestRecord], RequestRecord]
    ) -> RequestRecord:
        record = self._records.get(request_number)
        if record is None:
            raise UnknownRequestError(f"no request {request_number}")
        self._records[request_number] = updated = change(record)
        return updated


class InMemoryConversationDirectory:
    """Conversation bindings in a dict."""

    def __init__(self) -> None:
        self._bound: dict[str, str] = {}

    def bind(self, conversation_id: str, employee_id: str) -> None:
        """Bind once; the same binding again is a no-op."""
        check_binding(conversation_id, employee_id)
        current = self._bound.setdefault(conversation_id, employee_id)
        if current != employee_id:
            raise rebinding_error(conversation_id)

    def employee_of(self, conversation_id: str) -> str | None:
        """The bound employee, or None."""
        return self._bound.get(conversation_id)
