"""Builds every adapter of each port, so one contract suite runs against all of them.

A new adapter (ServiceNow, Snipe-IT, Jira Service Management) is added here and must pass
the same suite unchanged: that is the proof it's a drop-in replacement (brief section 4.3).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.memory.access import InMemoryRecordAccess
from kestrel.adapters.memory.records import (
    InMemoryAssetInventory,
    InMemoryConversationDirectory,
    InMemoryEmployeeDirectory,
    InMemoryTicketingSystem,
)
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.adapters.sqlite.records import (
    SqliteAssetInventory,
    SqliteConversationDirectory,
    SqliteEmployeeDirectory,
    SqliteTicketingSystem,
    connect,
    create_schema,
    seed_records,
)
from kestrel.data.dataset import Dataset, load_dataset
from kestrel.ports.records import (
    AssetInventory,
    ConversationDirectory,
    EmployeeDirectory,
    RecordAccess,
    TicketingSystem,
)

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)
RECORD_ADAPTERS = ["memory", "sqlite"]


@pytest.fixture(scope="session")
def dataset() -> Dataset:
    return load_dataset(ROOT / "data" / "seed")


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(START)


@pytest.fixture
def sqlite_path(tmp_path: Path, dataset: Dataset) -> Path:
    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        create_schema(conn)
        seed_records(conn, dataset)
    return path


@pytest.fixture(params=RECORD_ADAPTERS)
def directory(
    request: pytest.FixtureRequest, dataset: Dataset, tmp_path: Path
) -> Iterator[EmployeeDirectory]:
    if request.param == "memory":
        yield InMemoryEmployeeDirectory(dataset.employees)
    else:
        conn = connect(request.getfixturevalue("sqlite_path"), read_only=True)
        yield SqliteEmployeeDirectory(conn)
        conn.close()


@pytest.fixture(params=RECORD_ADAPTERS)
def inventory(request: pytest.FixtureRequest, dataset: Dataset) -> Iterator[AssetInventory]:
    if request.param == "memory":
        yield InMemoryAssetInventory(dataset.assets)
    else:
        conn = connect(request.getfixturevalue("sqlite_path"), read_only=True)
        yield SqliteAssetInventory(conn)
        conn.close()


@pytest.fixture(params=RECORD_ADAPTERS)
def make_ticketing(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[Callable[[FixedClock], TicketingSystem]]:
    """A factory, so a test can build the system with its own clock."""
    opened = []

    def build(clock: FixedClock) -> TicketingSystem:
        if request.param == "memory":
            return InMemoryTicketingSystem(clock)
        conn = connect(tmp_path / f"tickets-{len(opened)}.db")
        create_schema(conn)
        opened.append(conn)
        return SqliteTicketingSystem(conn, clock)

    yield build
    for conn in opened:
        conn.close()


@pytest.fixture
def ticketing(
    make_ticketing: Callable[[FixedClock], TicketingSystem], clock: FixedClock
) -> TicketingSystem:
    return make_ticketing(clock)


@pytest.fixture(params=RECORD_ADAPTERS)
def conversations(
    request: pytest.FixtureRequest, tmp_path: Path, clock: FixedClock
) -> Iterator[ConversationDirectory]:
    if request.param == "memory":
        yield InMemoryConversationDirectory()
    else:
        conn = connect(tmp_path / "conversations.db")
        create_schema(conn)
        yield SqliteConversationDirectory(conn, clock)
        conn.close()


@pytest.fixture(params=RECORD_ADAPTERS)
def record_pair(
    request: pytest.FixtureRequest, dataset: Dataset, clock: FixedClock
) -> Iterator[tuple[RecordAccess, ConversationDirectory]]:
    """A RecordAccess and, over the same storage, the directory the Conversation API binds with."""
    if request.param == "memory":
        bound = InMemoryConversationDirectory()
        access = InMemoryRecordAccess(
            directory=InMemoryEmployeeDirectory(dataset.employees),
            inventory=InMemoryAssetInventory(dataset.assets),
            ticketing=InMemoryTicketingSystem(clock),
            conversations=bound,
        )
        yield access, bound
    else:
        path = request.getfixturevalue("sqlite_path")
        conn = connect(path)
        yield SqliteRecordAccess(path, clock), SqliteConversationDirectory(conn, clock)
        conn.close()


@pytest.fixture
def records(record_pair: tuple[RecordAccess, ConversationDirectory]) -> RecordAccess:
    return record_pair[0]


@pytest.fixture
def binder(record_pair: tuple[RecordAccess, ConversationDirectory]) -> ConversationDirectory:
    return record_pair[1]
