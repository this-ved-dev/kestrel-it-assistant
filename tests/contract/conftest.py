"""Builds the SQLite adapter of each records port for the contract suites.

A new adapter (ServiceNow, Snipe-IT) is added here as a fixture parameter and must pass the
same suite unchanged: that is the proof it is a drop-in replacement.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.adapters.sqlite.records import (
    SqliteAssetInventory,
    SqliteEmployeeDirectory,
    SqliteTicketingSystem,
    connect,
    create_schema,
    seed_records,
)
from kestrel.data.dataset import Dataset, load_dataset
from kestrel.ports.records import AssetInventory, EmployeeDirectory, RecordAccess, TicketingSystem

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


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


@pytest.fixture
def directory(sqlite_path: Path) -> Iterator[EmployeeDirectory]:
    conn = connect(sqlite_path, read_only=True)
    yield SqliteEmployeeDirectory(conn)
    conn.close()


@pytest.fixture
def inventory(sqlite_path: Path) -> Iterator[AssetInventory]:
    conn = connect(sqlite_path, read_only=True)
    yield SqliteAssetInventory(conn)
    conn.close()


@pytest.fixture
def make_ticketing(tmp_path: Path) -> Iterator[Callable[[FixedClock], TicketingSystem]]:
    """A factory, so a test can build the system with its own clock."""
    opened = []

    def build(clock: FixedClock) -> TicketingSystem:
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


@pytest.fixture
def records(sqlite_path: Path, clock: FixedClock) -> RecordAccess:
    return SqliteRecordAccess(sqlite_path, clock)
