"""Properties only the SQLite adapters have: persistence and read-only connections."""

import sqlite3
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.sqlite.records import SqliteTicketingSystem, connect, create_schema
from kestrel.domain.models import RequestType
from kestrel.domain.requests import NewRequest

from .conftest import START


def test_requests_survive_a_new_connection(tmp_path: Path) -> None:
    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        create_schema(conn)
        number = (
            SqliteTicketingSystem(conn, FixedClock(START))
            .create(
                NewRequest(
                    employee_id="KES-1001",
                    conversation_id="c",
                    summary="Monitor",
                    idempotency_key="k",
                    request_type=RequestType.IN_BUNDLE_REQUEST,
                    request=None,
                )
            )
            .request_number
        )

    with connect(path, read_only=True) as conn:
        record = SqliteTicketingSystem(conn, FixedClock(START)).get(number)

    assert record is not None and record.summary == "Monitor"


def test_read_only_connection_refuses_writes(sqlite_path: Path) -> None:
    """MCP read tools use this connection (brief section 4.6)."""
    with (
        connect(sqlite_path, read_only=True) as conn,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        conn.execute("DELETE FROM employees")


def test_create_schema_is_idempotent(sqlite_path: Path) -> None:
    with connect(sqlite_path) as conn:
        create_schema(conn)
        assert conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 20
