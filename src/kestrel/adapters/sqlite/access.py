"""RecordAccess over SQLite: a fresh read-only connection per tool call.

Read views open the database with ``mode=ro``, so SQLite itself refuses any write (brief
section 4.6, layer 4). Each view's connection is closed when its block ends; tool calls run
on worker threads, and a connection is never shared between them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from kestrel.adapters.sqlite.records import (
    SqliteAssetInventory,
    SqliteEmployeeDirectory,
    SqliteTicketingSystem,
    connect,
)
from kestrel.adapters.views import ReadOnlyRequests
from kestrel.ports.clock import Clock
from kestrel.ports.records import ReadRecords


class SqliteRecordAccess:
    """Views over the SQLite systems of record at ``path``."""

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._clock = clock

    @contextmanager
    def reading(self) -> Iterator[ReadRecords]:
        """A view on a read-only connection."""
        conn = connect(self._path, read_only=True)
        try:
            yield ReadRecords(
                directory=SqliteEmployeeDirectory(conn),
                inventory=SqliteAssetInventory(conn),
                requests=ReadOnlyRequests(SqliteTicketingSystem(conn, self._clock)),
            )
        finally:
            conn.close()
