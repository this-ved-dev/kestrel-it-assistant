"""RecordAccess over the in-memory adapters (tests, CI and the MCP Inspector checks).

There is no read-only connection to open in memory, so the read view's lack of write
methods is the guard. A lock serialises tool calls, which run on worker threads.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from kestrel.adapters.views import ConversationLookupOnly, ReadOnlyRequests
from kestrel.ports.records import (
    AssetInventory,
    ConversationLookup,
    EmployeeDirectory,
    ReadRecords,
    TicketingSystem,
    WriteRecords,
)


class InMemoryRecordAccess:
    """Views over shared in-memory adapters."""

    def __init__(
        self,
        *,
        directory: EmployeeDirectory,
        inventory: AssetInventory,
        ticketing: TicketingSystem,
        conversations: ConversationLookup,
    ) -> None:
        self._lock = threading.RLock()
        self._read = ReadRecords(
            directory=directory,
            inventory=inventory,
            requests=ReadOnlyRequests(ticketing),
            conversations=ConversationLookupOnly(conversations),
        )
        self._write = WriteRecords(
            directory=directory,
            inventory=inventory,
            ticketing=ticketing,
            conversations=ConversationLookupOnly(conversations),
        )

    @contextmanager
    def reading(self) -> Iterator[ReadRecords]:
        """The read-only view."""
        with self._lock:
            yield self._read

    @contextmanager
    def writing(self) -> Iterator[WriteRecords]:
        """The request-writing view."""
        with self._lock:
            yield self._write
