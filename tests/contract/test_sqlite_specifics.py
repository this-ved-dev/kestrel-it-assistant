"""Properties only the SQLite adapters have: persistence and read-only connections."""

import json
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


def test_read_views_open_the_database_read_only_and_write_views_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kestrel.adapters.sqlite import access

    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        create_schema(conn)
    opened: list[bool] = []
    real = access.connect

    def spy(p: Path, *, read_only: bool = False) -> sqlite3.Connection:
        opened.append(read_only)
        return real(p, read_only=read_only)

    monkeypatch.setattr(access, "connect", spy)
    records = access.SqliteRecordAccess(path, FixedClock(START))

    with records.reading():
        pass
    with records.writing():
        pass

    assert opened == [True, False]


def test_each_view_closes_its_connection(tmp_path: Path) -> None:
    from kestrel.adapters.sqlite.access import SqliteRecordAccess

    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        create_schema(conn)
    records = SqliteRecordAccess(path, FixedClock(START))

    with records.reading() as read:
        pass

    with pytest.raises(sqlite3.ProgrammingError):
        read.requests.get("REQ-000001")


def test_conversation_bindings_survive_a_new_connection(tmp_path: Path) -> None:
    from kestrel.adapters.sqlite.records import SqliteConversationDirectory

    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        create_schema(conn)
        SqliteConversationDirectory(conn, FixedClock(START)).bind("conv-1", "KES-1001")

    with connect(path, read_only=True) as conn:
        bound = SqliteConversationDirectory(conn, FixedClock(START)).employee_of("conv-1")

    assert bound == "KES-1001"


def test_a_decision_stored_before_per_item_outcomes_loads_with_none(tmp_path: Path) -> None:
    """Rows written before ``lines`` existed have no key for them in ``decision_json``."""
    with connect(tmp_path / "kestrel.db") as conn:
        create_schema(conn)
        system = SqliteTicketingSystem(conn, FixedClock(START))
        number = system.create(
            NewRequest("KES-1001", "c", "Monitor", "k", RequestType.IN_BUNDLE_REQUEST, None)
        ).request_number
        old = {
            "outcome": "approve", "status": "approved", "clauses": ["EQ-3.1"], "reasons": [],
            "pipeline": "rules_first", "strategy": "rules-first", "trace_id": None,
            "explanation": "Approved under EQ-3.1.",
        }  # fmt: skip
        conn.execute(
            "UPDATE requests SET decision_json = ?, status = 'approved' WHERE request_number = ?",
            (json.dumps(old), number),
        )

        record = system.get(number)

    assert record is not None and record.decision is not None
    assert record.decision.lines == ()
