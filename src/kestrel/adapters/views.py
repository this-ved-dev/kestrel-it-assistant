"""Narrow views over adapters, so a tool is handed only the methods it may call.

A view holds its adapter privately and forwards the allowed methods; anything else isn't
there to call. The SQLite record access also opens read views read-only, so the database
refuses writes even if a view were bypassed.
"""

from __future__ import annotations

from collections.abc import Collection

from kestrel.domain.models import Employee
from kestrel.domain.requests import RequestRecord, RequestStatus
from kestrel.ports.records import ConversationLookup, RecordAccess, RequestReader


class ReadOnlyRequests:
    """The read methods of a ticketing system, and nothing else."""

    __slots__ = ("_inner",)

    def __init__(self, inner: RequestReader) -> None:
        self._inner = inner

    def get(self, request_number: str) -> RequestRecord | None:
        """Return the request, or None."""
        return self._inner.get(request_number)

    def list_for_employee(self, employee_id: str) -> list[RequestRecord]:
        """The employee's requests, newest first."""
        return self._inner.list_for_employee(employee_id)

    def list_by_status(self, statuses: Collection[RequestStatus]) -> list[RequestRecord]:
        """Requests in these statuses, oldest first."""
        return self._inner.list_by_status(statuses)


class ConversationLookupOnly:
    """Looks up a conversation's employee; cannot bind."""

    __slots__ = ("_inner",)

    def __init__(self, inner: ConversationLookup) -> None:
        self._inner = inner

    def employee_of(self, conversation_id: str) -> str | None:
        """The bound employee's ID, or None."""
        return self._inner.employee_of(conversation_id)


class DirectoryThroughAccess:
    """An EmployeeDirectory that reads through a fresh read-only view on every call.

    The retriever resolves the employee's access filter with it, so policy search from a
    tool thread never shares a SQLite connection with another thread.
    """

    __slots__ = ("_records",)

    def __init__(self, records: RecordAccess) -> None:
        self._records = records

    def get(self, employee_id: str) -> Employee | None:
        """Return the employee, or None."""
        with self._records.reading() as read:
            return read.directory.get(employee_id)

    def all(self) -> list[Employee]:
        """Every employee, in ID order."""
        with self._records.reading() as read:
            return read.directory.all()

    def reviewers(self) -> list[Employee]:
        """Reviewers, in ID order."""
        with self._records.reading() as read:
            return read.directory.reviewers()
