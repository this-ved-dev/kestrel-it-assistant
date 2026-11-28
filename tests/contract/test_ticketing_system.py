"""TicketingSystem contract: read requests, create one, write the decision, notes and assignment.

Every adapter must pass this suite unchanged (brief section 4.3).
"""

from collections.abc import Callable
from datetime import timedelta

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.domain.models import EscalationReason, Outcome, RequestType
from kestrel.domain.requests import (
    DecisionRecord,
    LineDecision,
    NewRequest,
    RequestKind,
    RequestStatus,
    UnknownRequestError,
)
from kestrel.ports.records import TicketingSystem
from tests.factories import line, request

from .conftest import START


def new(employee_id: str = "KES-1001", key: str = "k1", **overrides: object) -> NewRequest:
    fields: dict[str, object] = {
        "employee_id": employee_id,
        "conversation_id": "conv-1",
        "summary": "Second monitor",
        "idempotency_key": key,
        "request_type": RequestType.IN_BUNDLE_REQUEST,
        "request": request(line("MON-27"), employee_id=employee_id),
    }
    fields.update(overrides)
    return NewRequest(**fields)  # type: ignore[arg-type]


def decision(**overrides: object) -> DecisionRecord:
    fields: dict[str, object] = {
        "outcome": Outcome.APPROVE,
        "status": RequestStatus.APPROVED,
        "clauses": ("EQ-3.1", "EQ-5.1"),
        "reasons": (),
        "pipeline": "rules_first",
        "strategy": "rules-first",
        "trace_id": "0af7651916cd43dd8448eb211c80319c",
        "explanation": "Within the engineering bundle.",
    }
    fields.update(overrides)
    return DecisionRecord(**fields)  # type: ignore[arg-type]


class TestCreate:
    def test_new_request_is_received_and_numbered(self, ticketing: TicketingSystem) -> None:
        record = ticketing.create(new())

        assert record.request_number == "REQ-000001"
        assert record.status is RequestStatus.RECEIVED
        assert record.created_at == START
        assert record.kind is RequestKind.EQUIPMENT
        assert record.request == new().request

    def test_numbers_increase(self, ticketing: TicketingSystem) -> None:
        numbers = [ticketing.create(new(key=f"k{i}")).request_number for i in range(3)]

        assert numbers == ["REQ-000001", "REQ-000002", "REQ-000003"]

    def test_same_idempotency_key_returns_the_same_request(
        self, ticketing: TicketingSystem
    ) -> None:
        """A retried submit must never create a second request."""
        first = ticketing.create(new(key="submit-abc"))
        again = ticketing.create(new(key="submit-abc", summary="changed"))

        assert again == first
        assert len(ticketing.list_for_employee("KES-1001")) == 1

    def test_diagnostic_ticket_has_an_asset_and_no_equipment_request(
        self, ticketing: TicketingSystem
    ) -> None:
        record = ticketing.create(
            new(
                kind=RequestKind.DIAGNOSTIC,
                request=None,
                request_type=RequestType.FAULT_REPORT,
                asset_tag="KA-0019",
                summary="Keys fail mid-call",
            )
        )

        assert record.kind is RequestKind.DIAGNOSTIC
        assert record.asset_tag == "KA-0019"
        assert record.request is None


class TestRead:
    def test_get_returns_what_was_created(self, ticketing: TicketingSystem) -> None:
        record = ticketing.create(new())

        assert ticketing.get(record.request_number) == record

    def test_unknown_number_is_none(self, ticketing: TicketingSystem) -> None:
        assert ticketing.get("REQ-999999") is None

    def test_list_for_employee_is_newest_first_and_only_theirs(
        self,
        make_ticketing: Callable[[FixedClock], TicketingSystem],
        clock: FixedClock,
    ) -> None:
        system = make_ticketing(clock)
        a = system.create(new(key="a"))
        clock.advance(timedelta(minutes=5))
        system.create(new("KES-1002", key="b"))
        clock.advance(timedelta(minutes=5))
        c = system.create(new(key="c"))

        assert [r.request_number for r in system.list_for_employee("KES-1001")] == [
            c.request_number,
            a.request_number,
        ]

    def test_list_by_status(self, ticketing: TicketingSystem) -> None:
        a = ticketing.create(new(key="a"))
        b = ticketing.create(new(key="b"))
        ticketing.record_decision(
            b.request_number,
            decision(
                outcome=Outcome.ESCALATE,
                status=RequestStatus.ESCALATED,
                reasons=(EscalationReason.OFF_CATALOGUE,),
            ),
        )

        escalated = ticketing.list_by_status({RequestStatus.ESCALATED})
        received = ticketing.list_by_status({RequestStatus.RECEIVED})

        assert [r.request_number for r in escalated] == [b.request_number]
        assert [r.request_number for r in received] == [a.request_number]


class TestWrite:
    def test_record_decision_stores_every_field(
        self, ticketing: TicketingSystem, clock: FixedClock
    ) -> None:
        number = ticketing.create(new()).request_number
        clock.advance(timedelta(seconds=30))

        updated = ticketing.record_decision(number, decision())

        assert updated.status is RequestStatus.APPROVED
        assert updated.decision == decision()
        assert updated.decided_at == START + timedelta(seconds=30)
        assert ticketing.get(number) == updated

    def test_escalation_reasons_round_trip(self, ticketing: TicketingSystem) -> None:
        number = ticketing.create(new()).request_number
        reasons = (EscalationReason.OFF_CATALOGUE, EscalationReason.OVER_COST_THRESHOLD)

        updated = ticketing.record_decision(
            number,
            decision(outcome=Outcome.ESCALATE, status=RequestStatus.ESCALATED, reasons=reasons),
        )

        assert updated.decision is not None and updated.decision.reasons == reasons

    def test_per_item_outcomes_round_trip(self, ticketing: TicketingSystem) -> None:
        number = ticketing.create(new()).request_number
        rows = (
            LineDecision(Outcome.APPROVE, ("EQ-3.1", "EQ-5.1")),
            LineDecision(Outcome.ESCALATE, ("EQ-11.2",), (EscalationReason.OFF_CATALOGUE,)),
        )

        updated = ticketing.record_decision(
            number,
            decision(
                outcome=Outcome.ESCALATE,
                status=RequestStatus.ESCALATED,
                reasons=(EscalationReason.OFF_CATALOGUE,),
                lines=rows,
            ),
        )

        assert updated.decision is not None and updated.decision.lines == rows
        stored = ticketing.get(number)
        assert stored is not None and stored.decision == updated.decision

    def test_set_status(self, ticketing: TicketingSystem) -> None:
        number = ticketing.create(new()).request_number

        assert ticketing.set_status(number, RequestStatus.CHECKING_POLICY).status is (
            RequestStatus.CHECKING_POLICY
        )

    def test_work_notes_append_in_order(
        self, ticketing: TicketingSystem, clock: FixedClock
    ) -> None:
        number = ticketing.create(new()).request_number
        ticketing.add_work_note(number, "system", "Routed to rules-first.")
        clock.advance(timedelta(minutes=1))
        updated = ticketing.add_work_note(number, "KES-1004", "Confirmed with the manager.")

        assert [(n.author, n.text) for n in updated.work_notes] == [
            ("system", "Routed to rules-first."),
            ("KES-1004", "Confirmed with the manager."),
        ]
        assert updated.work_notes[1].at == START + timedelta(minutes=1)

    def test_assign(self, ticketing: TicketingSystem) -> None:
        number = ticketing.create(new()).request_number

        assert ticketing.assign(number, "KES-1004").assigned_to == "KES-1004"

    @pytest.mark.parametrize("method", ["record_decision", "set_status", "add_work_note", "assign"])
    def test_writes_to_an_unknown_request_raise(
        self, ticketing: TicketingSystem, method: str
    ) -> None:
        args: dict[str, tuple[object, ...]] = {
            "record_decision": (decision(),),
            "set_status": (RequestStatus.ESCALATED,),
            "add_work_note": ("system", "note"),
            "assign": ("KES-1004",),
        }

        with pytest.raises(UnknownRequestError, match="REQ-999999"):
            getattr(ticketing, method)("REQ-999999", *args[method])

    def test_returned_records_are_snapshots(self, ticketing: TicketingSystem) -> None:
        before = ticketing.create(new())
        ticketing.assign(before.request_number, "KES-1004")

        assert before.assigned_to is None
