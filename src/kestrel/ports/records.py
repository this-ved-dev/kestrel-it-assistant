"""Systems-of-record ports: HR directory, asset inventory, entitlements, ticketing, bindings.

:class:`RecordAccess` is how tools reach these records (brief section 4.6, layer 4): read
tools get a :class:`ReadRecords` view with no write methods, write tools a
:class:`WriteRecords` view that can change requests and nothing else.
"""

from __future__ import annotations

from collections.abc import Collection
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import Asset, Employee
from kestrel.domain.requests import DecisionRecord, NewRequest, RequestRecord, RequestStatus


@runtime_checkable
class EmployeeDirectory(Protocol):
    """The HR record. Read-only: the assistant never changes HR data."""

    def get(self, employee_id: str) -> Employee | None:
        """Return the employee, or None if there is no such ID."""
        ...

    def all(self) -> list[Employee]:
        """Return every employee, in employee-ID order."""
        ...

    def reviewers(self) -> list[Employee]:
        """Return the employees who may act on the review queue, in employee-ID order."""
        ...


@runtime_checkable
class AssetInventory(Protocol):
    """The asset register. Read-only in v1."""

    def assets_of(self, employee_id: str) -> list[Asset]:
        """Every asset record assigned to the employee, held or not, in asset-tag order."""
        ...

    def get(self, asset_tag: str) -> Asset | None:
        """Return the asset, or None if there is no such tag."""
        ...

    def with_serial(self, serial_number: str) -> list[Asset]:
        """Every record with this serial, in tag order. More than one is a record conflict."""
        ...


@runtime_checkable
class EntitlementCatalog(Protocol):
    """The structured entitlement data the policy engine checks against (ADR 0008)."""

    def entitlements(self) -> Entitlements:
        """Return the current entitlements, reflecting the latest edit to the source."""
        ...


@runtime_checkable
class TicketingSystem(Protocol):
    """Requests: read them, create one, write the decision, work notes and assignment.

    Every write to an unknown request number raises
    :class:`~kestrel.domain.requests.UnknownRequestError`.
    """

    def create(self, new: NewRequest) -> RequestRecord:
        """Open a request in RECEIVED status with the next request number.

        If a request with the same idempotency key exists, return it unchanged instead.
        """
        ...

    def get(self, request_number: str) -> RequestRecord | None:
        """Return the request, or None if there is no such number."""
        ...

    def list_for_employee(self, employee_id: str) -> list[RequestRecord]:
        """The employee's requests, newest first."""
        ...

    def list_by_status(self, statuses: Collection[RequestStatus]) -> list[RequestRecord]:
        """Requests in any of these statuses, oldest first (the review queue order)."""
        ...

    def set_status(self, request_number: str, status: RequestStatus) -> RequestRecord:
        """Move the request to ``status`` and return the updated record."""
        ...

    def record_decision(self, request_number: str, decision: DecisionRecord) -> RequestRecord:
        """Write the decision, stamp ``decided_at`` and move to the decision's status."""
        ...

    def add_work_note(self, request_number: str, author: str, text: str) -> RequestRecord:
        """Append a work note stamped with the current time."""
        ...

    def assign(self, request_number: str, assignee: str) -> RequestRecord:
        """Assign the request to a person or queue."""
        ...


@runtime_checkable
class ConversationLookup(Protocol):
    """Which employee a conversation belongs to. Read-only."""

    def employee_of(self, conversation_id: str) -> str | None:
        """The bound employee's ID, or None if the conversation was never bound."""
        ...


@runtime_checkable
class ConversationDirectory(ConversationLookup, Protocol):
    """Conversation bindings. Only the Conversation API binds; tools only look up."""

    def bind(self, conversation_id: str, employee_id: str) -> None:
        """Bind the conversation to the employee. Binding again to the same one is a no-op.

        Raises:
            ConversationBindingError: If it is already bound to someone else.
            ValueError: If either ID is blank.
        """
        ...


@runtime_checkable
class RequestReader(Protocol):
    """The read half of :class:`TicketingSystem`."""

    def get(self, request_number: str) -> RequestRecord | None:
        """Return the request, or None if there is no such number."""
        ...

    def list_for_employee(self, employee_id: str) -> list[RequestRecord]:
        """The employee's requests, newest first."""
        ...

    def list_by_status(self, statuses: Collection[RequestStatus]) -> list[RequestRecord]:
        """Requests in any of these statuses, oldest first."""
        ...


@dataclass(frozen=True)
class ReadRecords:
    """What a read tool can reach: no write methods anywhere."""

    directory: EmployeeDirectory
    inventory: AssetInventory
    requests: RequestReader
    conversations: ConversationLookup


@dataclass(frozen=True)
class WriteRecords:
    """What a write tool can reach: request writes, plus reads to check scope."""

    directory: EmployeeDirectory
    inventory: AssetInventory
    ticketing: TicketingSystem
    conversations: ConversationLookup


@runtime_checkable
class RecordAccess(Protocol):
    """Opens a view of the records for one tool call."""

    def reading(self) -> AbstractContextManager[ReadRecords]:
        """A read-only view, closed when the block ends."""
        ...

    def writing(self) -> AbstractContextManager[WriteRecords]:
        """A view that can write requests, closed when the block ends."""
        ...
