"""RecordAccess contract: tools read through a read-only view and write through a narrow one.

Read tools get a view with no write methods at all (brief section 4.6, layer 4). The SQLite
adapter also opens that view's connection read-only, so SQLite itself refuses writes (see
``test_sqlite_specifics.py``). Write tools get the ticketing system, and nothing that can
change HR, asset or conversation records.
"""

from kestrel.domain.models import RequestType
from kestrel.domain.requests import NewRequest, RequestStatus
from kestrel.ports.records import ConversationDirectory, RecordAccess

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
        assert not hasattr(read.conversations, "bind")


def test_the_write_view_cannot_bind_conversations(records: RecordAccess) -> None:
    with records.writing() as write:
        assert not hasattr(write.conversations, "bind")


def test_the_read_view_sees_seeded_hr_and_asset_records(records: RecordAccess) -> None:
    with records.reading() as read:
        employee = read.directory.get("KES-1001")
        assets = read.inventory.assets_of("KES-1001")

    assert employee is not None and employee.name
    assert assets and all(a.assigned_to == "KES-1001" for a in assets)


def test_a_write_is_visible_to_the_next_read(records: RecordAccess) -> None:
    with records.writing() as write:
        number = write.ticketing.create(new()).request_number
        write.ticketing.set_status(number, RequestStatus.CHECKING_POLICY)

    with records.reading() as read:
        record = read.requests.get(number)
        mine = read.requests.list_for_employee("KES-1001")
        queue = read.requests.list_by_status({RequestStatus.CHECKING_POLICY})

    assert record is not None and record.status is RequestStatus.CHECKING_POLICY
    assert [r.request_number for r in mine] == [number]
    assert [r.request_number for r in queue] == [number]


def test_both_views_resolve_conversations_bound_elsewhere(
    records: RecordAccess, binder: ConversationDirectory
) -> None:
    binder.bind("conv-1", "KES-1001")

    with records.reading() as read:
        assert read.conversations.employee_of("conv-1") == "KES-1001"
        assert read.conversations.employee_of("conv-2") is None
    with records.writing() as write:
        assert write.conversations.employee_of("conv-1") == "KES-1001"
