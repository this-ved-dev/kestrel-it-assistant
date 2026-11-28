"""Properties only the SQLite adapters have: persistence and read-only connections."""

import json
import sqlite3
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.sqlite.records import (
    SCHEMA_VERSION,
    SchemaVersionError,
    SqliteTicketingSystem,
    connect,
    create_schema,
    initialise_database,
)
from kestrel.data.dataset import Dataset
from kestrel.domain.models import Delivery, EquipmentRequest, RequestLine, RequestType
from kestrel.domain.requests import NewRequest, RequestStatus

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


OLD_REQUESTS_TABLE = """
CREATE TABLE requests (
    seq INTEGER PRIMARY KEY, request_number TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE, employee_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL, kind TEXT NOT NULL, request_type TEXT NOT NULL,
    summary TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL,
    request_json TEXT, asset_tag TEXT, decision_json TEXT, decided_at TEXT, assigned_to TEXT
);
INSERT INTO requests (seq, request_number, idempotency_key, employee_id, conversation_id,
    kind, request_type, summary, created_at, status)
VALUES (1, 'REQ-000001', 'old', 'KES-1001', 'c', 'equipment', 'in_bundle_request', 'Monitor',
    '2026-11-27T09:00:00+00:00', 'received');
"""


class TestDatabaseSettings:
    def test_the_database_uses_write_ahead_logging(self, tmp_path: Path) -> None:
        path = tmp_path / "kestrel.db"
        with connect(path) as conn:
            create_schema(conn)

        with connect(path) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"

    @pytest.mark.parametrize("read_only", [False, True])
    def test_connections_wait_for_a_lock(self, sqlite_path: Path, read_only: bool) -> None:
        with connect(sqlite_path, read_only=read_only) as conn:
            assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 10_000

    def test_the_schema_version_is_stamped(self, sqlite_path: Path) -> None:
        with connect(sqlite_path) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION

    def test_a_newer_database_is_refused(self, sqlite_path: Path) -> None:
        with connect(sqlite_path) as conn:
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")

        with connect(sqlite_path) as conn, pytest.raises(SchemaVersionError):
            create_schema(conn)

    def test_an_older_requests_table_gains_the_new_columns(self, tmp_path: Path) -> None:
        path = tmp_path / "kestrel.db"
        with connect(path) as conn:
            conn.executescript(OLD_REQUESTS_TABLE)

        with connect(path) as conn:
            create_schema(conn)
            record = SqliteTicketingSystem(conn, FixedClock(START)).get("REQ-000001")

        assert record is not None
        assert record.status is RequestStatus.RECEIVED
        assert (record.request_text, record.private, record.flag, record.steps) == (
            None,
            False,
            None,
            (),
        )


class TestInitialise:
    def test_seeds_an_empty_database_once(self, tmp_path: Path, dataset: Dataset) -> None:
        path = tmp_path / "kestrel.db"
        loads: list[int] = []

        def load() -> Dataset:
            loads.append(1)
            return dataset

        for _ in range(2):
            with connect(path) as conn:
                initialise_database(conn, load)
                assert conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 20

        assert loads == [1]


class TestFreeText:
    def test_request_text_round_trips(self, sqlite_path: Path) -> None:
        with connect(sqlite_path) as conn:
            ticketing = SqliteTicketingSystem(conn, FixedClock(START))
            number = ticketing.create(_new(request_text="A second monitor")).request_number
            record = ticketing.get(number)

        assert record is not None and record.request_text == "A second monitor"
        assert not record.private

    @pytest.mark.parametrize(
        "fields",
        [
            {"request_text": "My wrist hurts"},
            {
                "request": EquipmentRequest(
                    "KES-1001", (RequestLine("MON-27"),), Delivery.OFFICE, "My wrist hurts"
                )
            },
            {
                "request": EquipmentRequest(
                    "KES-1001",
                    (RequestLine(None, description="A wrist rest"),),
                    Delivery.OFFICE,
                )
            },
        ],
        ids=["text", "reason", "description"],
    )
    def test_a_private_request_holds_no_free_text(self, fields: dict[str, object]) -> None:
        with pytest.raises(ValueError, match="private"):
            _new(private=True, **fields)


def _new(**fields: object) -> NewRequest:
    base: dict[str, object] = {
        "employee_id": "KES-1001",
        "conversation_id": "c",
        "summary": "Monitor",
        "idempotency_key": "k",
        "request_type": RequestType.IN_BUNDLE_REQUEST,
        "request": None,
    }
    return NewRequest(**{**base, **fields})  # type: ignore[arg-type]
