"""RecordAccess contract: tools read through a view that cannot write.

Read tools get a view with no write methods at all (brief section 4.6, layer 4). The SQLite
adapter also opens that view's connection read-only, so SQLite itself refuses writes (see
``test_sqlite_specifics.py``). Writes go through the RunStore, never this view.
"""

from pathlib import Path

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.sqlite.runs import SqliteRunStore
from kestrel.domain.models import RequestType
from kestrel.domain.requests import NewRequest
from kestrel.ports.records import RecordAccess

WRITE_METHODS = {"create", "set_status", "record_decision", "add_work_note", "assign"}


def new(key: str = "k1") -> NewRequest:
    return NewRequest(
        employee_id="KES-1001",
        conversation_id="conv-1",
        summary="Second monitor",
        idempotency_key=key,
        request_type=RequestType.IN_BUNDLE_REQUEST,
        request=None,
    )


def test_the_read_view_has_no_write_methods(records: RecordAccess) -> None:
    with records.reading() as read:
        assert not {m for m in WRITE_METHODS if hasattr(read.requests, m)}


def test_the_read_view_sees_seeded_hr_and_asset_records(records: RecordAccess) -> None:
    with records.reading() as read:
        employee = read.directory.get("KES-1001")
        assets = read.inventory.assets_of("KES-1001")

    assert employee is not None and employee.name
    assert assets and all(a.assigned_to == "KES-1001" for a in assets)


def test_a_run_store_write_is_visible_to_the_next_read(
    records: RecordAccess, sqlite_path: Path, clock: FixedClock
) -> None:
    record, _ = SqliteRunStore(sqlite_path, clock).start(new())

    with records.reading() as read:
        stored = read.requests.get(record.request_number)
        mine = read.requests.list_for_employee("KES-1001")
        queue = read.requests.list_by_status({record.status})

    assert stored is not None and stored.status is record.status
    assert [r.request_number for r in mine] == [record.request_number]
    assert [r.request_number for r in queue] == [record.request_number]
