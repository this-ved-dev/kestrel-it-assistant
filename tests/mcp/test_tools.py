"""The MCP tools (brief section 4.4): strict schemas, scoped by conversation or request ID.

No tool takes an employee ID. Conversation tools resolve the employee from the binding the
Conversation API made; request tools from the request record. Another employee's records
are unreachable: asking for them looks exactly like asking for something that doesn't exist.
"""

from __future__ import annotations

from typing import Any

import pytest

from kestrel.domain.models import Delivery, EquipmentRequest, RequestLine, RequestType
from kestrel.domain.policy_engine import evaluate
from kestrel.domain.requests import RequestKind, RequestStatus
from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.mcp_server.tools import READ_TOOLS, TOOL_NAMES, TOOL_ROLES, WRITE_TOOLS
from kestrel.orchestration.policy_check import evaluation_from_view
from kestrel.ports.records import NewRequest

from .conftest import Running, text

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
BOTH = (READ_ROLE, WRITE_ROLE)


def ok(result: Any) -> dict[str, Any]:
    assert not result.is_error, text(result)
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def error(result: Any) -> str:
    assert result.is_error, result.structured_content
    return text(result)


def objects(schema: Any) -> list[dict[str, Any]]:
    """Every object schema inside ``schema``, including ``$defs``."""
    found = []
    if isinstance(schema, dict):
        if schema.get("type") == "object" or "properties" in schema:
            found.append(schema)
        for value in schema.values():
            found += objects(value)
    elif isinstance(schema, list):
        for value in schema:
            found += objects(value)
    return found


def property_names(schema: Any) -> set[str]:
    return {name for obj in objects(schema) for name in obj.get("properties", {})}


class TestCatalogue:
    def test_every_tool_is_listed(self, mcp: Running) -> None:
        assert {t.name for t in mcp.tools()} == set(TOOL_NAMES)
        assert set(READ_TOOLS) | set(WRITE_TOOLS) == set(TOOL_NAMES)
        assert not set(READ_TOOLS) & set(WRITE_TOOLS)

    def test_inputs_and_outputs_are_strict_objects(self, mcp: Running) -> None:
        for tool in mcp.tools():
            assert tool.output_schema, tool.name
            for schema in (tool.input_schema, tool.output_schema):
                for obj in objects(schema):
                    assert obj.get("additionalProperties") is False, (tool.name, obj)

    def test_no_tool_takes_an_employee_id(self, mcp: Running) -> None:
        for tool in mcp.tools():
            assert not {n for n in property_names(tool.input_schema) if "employee" in n}, tool.name

    def test_read_tools_are_marked_read_only(self, mcp: Running) -> None:
        for tool in mcp.tools():
            hint = tool.annotations.read_only_hint if tool.annotations else None
            assert hint is (tool.name in READ_TOOLS), tool.name

    def test_every_tool_is_described(self, mcp: Running) -> None:
        for tool in mcp.tools():
            assert tool.description and len(tool.description) > 20, tool.name


class TestConversationScope:
    def test_profile_is_the_bound_employees_without_their_id(self, mcp: Running) -> None:
        profile = ok(mcp.call("get_my_profile", {"conversation_id": mcp.demo.priya}))

        assert profile["name"] == "Priya Raman"
        assert profile["bundle_id"] == "engineering"
        assert profile["visibility_class"] == "standard"
        assert "employee_id" not in profile

    def test_equipment_is_only_theirs(self, mcp: Running) -> None:
        priya = ok(mcp.call("list_my_equipment", {"conversation_id": mcp.demo.priya}))
        ethan = ok(mcp.call("list_my_equipment", {"conversation_id": mcp.demo.ethan}))

        assert {a["asset_tag"] for a in priya["assets"]} == {"KA-0001", "KA-0002"}
        assert {a["asset_tag"] for a in ethan["assets"]} == {"KA-0016"}
        assert ethan["assets"][0]["faults"]

    def test_entitlements_count_what_they_hold(self, mcp: Running) -> None:
        view = ok(mcp.call("get_my_entitlements", {"conversation_id": mcp.demo.priya}))

        rows = {row["category"]: row for row in view["lines"]}
        assert view["bundle_id"] == "engineering"
        assert rows["monitor"]["held"] == 1 and rows["monitor"]["at_home"] == 1
        assert rows["laptop"]["held"] == 1 and rows["laptop"]["next_refresh"]
        assert rows["monitor"]["remaining"] == rows["monitor"]["maximum"] - 1

    def test_requests_are_only_theirs(self, mcp: Running) -> None:
        priya = ok(mcp.call("list_my_requests", {"conversation_id": mcp.demo.priya}))

        numbers = {r["request_number"] for r in priya["requests"]}
        assert mcp.demo.priya_request in numbers
        assert mcp.demo.ethan_request not in numbers

    def test_one_of_their_requests_in_detail(self, mcp: Running) -> None:
        detail = ok(
            mcp.call(
                "get_my_request",
                {"conversation_id": mcp.demo.priya, "request_number": mcp.demo.priya_request},
            )
        )

        assert detail["summary"] == "Second monitor"
        assert detail["lines"][0]["item_id"] == "MON-27"
        assert "work_notes" not in detail

    def test_someone_elses_request_looks_like_a_missing_one(self, mcp: Running) -> None:
        theirs = error(
            mcp.call(
                "get_my_request",
                {"conversation_id": mcp.demo.priya, "request_number": mcp.demo.ethan_request},
            )
        )
        missing = error(
            mcp.call(
                "get_my_request",
                {"conversation_id": mcp.demo.priya, "request_number": "REQ-999999"},
            )
        )

        assert "[not_found]" in theirs and "[not_found]" in missing
        assert theirs.replace(mcp.demo.ethan_request, "N") == missing.replace("REQ-999999", "N")

    def test_an_unbound_conversation_is_refused(self, mcp: Running) -> None:
        message = error(mcp.call("get_my_profile", {"conversation_id": "conv-nobody"}))

        assert "[unknown_conversation]" in message

    def test_an_extra_employee_argument_is_refused(self, mcp: Running) -> None:
        result = mcp.call(
            "list_my_equipment", {"conversation_id": mcp.demo.priya, "employee_id": "KES-1008"}
        )

        assert result.is_error
        assert "KA-0010" not in text(result)

    def test_policy_search_is_filtered_by_the_employees_record(self, mcp: Running) -> None:
        found = ok(
            mcp.call(
                "search_policy",
                {
                    "conversation_id": mcp.demo.priya,
                    "query": "executive laptop refresh",
                    "profile": "policy_all",
                },
            )
        )

        assert found["access_class"] == "standard"
        assert found["passages"]
        assert not [p for p in found["passages"] if p["section_code"].startswith("EX-")]

    def test_policy_search_needs_a_known_profile(self, mcp: Running) -> None:
        result = mcp.call(
            "search_policy",
            {"conversation_id": mcp.demo.priya, "query": "monitors", "profile": "everything"},
        )

        assert result.is_error


class TestRequestScope:
    def test_request_context_is_the_requesters(self, mcp: Running) -> None:
        context = ok(mcp.call("get_request_context", {"request_number": mcp.demo.priya_request}))

        assert context["request"]["request_number"] == mcp.demo.priya_request
        assert context["employee"]["name"] == "Priya Raman"
        assert {a["asset_tag"] for a in context["equipment"]} == {"KA-0001", "KA-0002"}
        assert context["entitlements"]["bundle_id"] == "engineering"
        assert isinstance(context["request"]["work_notes"], list)

    def test_an_unknown_request(self, mcp: Running) -> None:
        message = error(mcp.call("get_request_context", {"request_number": "REQ-999999"}))

        assert "[not_found]" in message


class TestPolicyCheck:
    """``check_policy`` runs the deterministic engine where the full records are."""

    def test_it_is_the_engine_on_the_requesters_records(self, mcp: Running) -> None:
        number = mcp.demo.priya_request
        view = ok(mcp.call("check_policy", {"request_number": number}))

        c = mcp.container
        record = c.ticketing.get(number)
        assert record is not None and record.request is not None
        employee = c.directory.get(record.employee_id)
        assert employee is not None
        expected = evaluate(
            record.request,
            employee,
            c.inventory.assets_of(employee.employee_id),
            c.entitlements.entitlements(),
            c.clock.today(),
        )
        assert evaluation_from_view(view, c.entitlements.entitlements()) == expected
        assert view["outcome"] == "approve" and "EQ-3.1" in view["clauses"]
        assert view["lines"][0]["item_id"] == "MON-27" and view["lines"][0]["in_catalogue"]

    def test_it_changes_nothing(self, mcp: Running) -> None:
        number = mcp.demo.ethan_request
        before = mcp.container.ticketing.get(number)

        ok(mcp.call("check_policy", {"request_number": number}))

        assert mcp.container.ticketing.get(number) == before

    def test_an_unknown_request(self, mcp: Running) -> None:
        assert "[not_found]" in error(mcp.call("check_policy", {"request_number": "REQ-999999"}))

    def test_a_request_still_unclear_after_clarifying_is_escalated(self, mcp: Running) -> None:
        """EQ-11.2: the stored type says the assistant asked and it is still unclear."""
        c = mcp.container
        c.conversations.bind("tools-unclear", "KES-1006")
        record = c.ticketing.create(
            NewRequest(
                employee_id="KES-1006",
                conversation_id="tools-unclear",
                summary="Request still unclear after clarification",
                idempotency_key="tools-unclear",
                request_type=RequestType.VAGUE,
                request=EquipmentRequest(
                    "KES-1006", (RequestLine(None, description="Something for work."),),
                    Delivery.OFFICE,
                ),
            )
        )  # fmt: skip

        view = ok(mcp.call("check_policy", {"request_number": record.request_number}))

        assert view["outcome"] == "escalate"
        assert view["reasons"] == ["still_vague"] and view["clauses"] == ["EQ-11.2"]


def create(mcp: Running, conversation: str, key: str, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "conversation_id": conversation,
        "summary": "USB-C dock",
        "idempotency_key": key,
        "request_type": "in_bundle_request",
        "lines": [{"item_id": "DOCK-USBC", "quantity": 1}],
        "delivery": "office",
    }
    arguments.update(overrides)
    return mcp.call("create_equipment_request", arguments, roles=BOTH)


class TestWrites:
    def test_a_request_is_opened_for_the_conversations_employee(self, mcp: Running) -> None:
        made = ok(create(mcp, mcp.demo.priya, "w-create-1"))

        record = mcp.container.ticketing.get(made["request_number"])
        assert record is not None
        assert record.employee_id == "KES-1001"
        assert record.conversation_id == mcp.demo.priya
        assert record.request is not None and record.request.employee_id == "KES-1001"
        assert made["status"] == "received"

    def test_retrying_with_the_same_key_returns_the_same_request(self, mcp: Running) -> None:
        first = ok(create(mcp, mcp.demo.priya, "w-retry"))
        again = ok(create(mcp, mcp.demo.priya, "w-retry"))

        assert first["request_number"] == again["request_number"]

    def test_a_key_used_by_someone_else_is_a_conflict(self, mcp: Running) -> None:
        ok(create(mcp, mcp.demo.priya, "w-shared-key"))

        message = error(create(mcp, mcp.demo.ethan, "w-shared-key"))

        assert "[conflict]" in message
        assert "KES-1001" not in message and "Priya" not in message

    def test_a_malformed_line_is_an_invalid_argument(self, mcp: Running) -> None:
        message = error(
            create(mcp, mcp.demo.priya, "w-bad-line", lines=[{"item_id": None, "quantity": 1}])
        )

        assert "[invalid_argument]" in message

    def test_a_diagnostic_ticket_for_their_own_asset(self, mcp: Running) -> None:
        made = ok(
            mcp.call(
                "create_diagnostic_ticket",
                {
                    "conversation_id": mcp.demo.priya,
                    "asset_tag": "KA-0001",
                    "summary": "Laptop fan is loud",
                    "idempotency_key": "w-diag-1",
                },
                roles=BOTH,
            )
        )

        record = mcp.container.ticketing.get(made["request_number"])
        assert record is not None and record.kind is RequestKind.DIAGNOSTIC
        assert record.asset_tag == "KA-0001" and record.employee_id == "KES-1001"

    def test_someone_elses_asset_looks_like_a_missing_one(self, mcp: Running) -> None:
        message = error(
            mcp.call(
                "create_diagnostic_ticket",
                {
                    "conversation_id": mcp.demo.priya,
                    "asset_tag": "KA-0016",
                    "summary": "Broken",
                    "idempotency_key": "w-diag-2",
                },
                roles=BOTH,
            )
        )

        assert "[not_found]" in message

    def test_checking_policy_then_a_decision(self, mcp: Running) -> None:
        number = ok(create(mcp, mcp.demo.priya, "w-decide"))["request_number"]

        checking = ok(mcp.call("mark_checking_policy", {"request_number": number}, roles=BOTH))
        decided = ok(mcp.call("record_decision", approve(number), roles=BOTH))
        again = ok(mcp.call("record_decision", approve(number), roles=BOTH))

        assert checking["status"] == "checking_policy"
        assert decided["status"] == "approved"
        assert decided["decision"]["clauses"] == ["EQ-3.1"]
        assert again["decided_at"] == decided["decided_at"]

    def test_a_different_second_decision_is_a_conflict(self, mcp: Running) -> None:
        number = ok(create(mcp, mcp.demo.priya, "w-decide-twice"))["request_number"]
        ok(mcp.call("record_decision", approve(number), roles=BOTH))

        message = error(
            mcp.call("record_decision", {**approve(number), "outcome": "deny"}, roles=BOTH)
        )

        assert "[conflict]" in message

    def test_per_item_outcomes_are_stored_and_shown(self, mcp: Running) -> None:
        pair = [{"item_id": "MON-27", "quantity": 1}, {"item_id": "DOCK-USBC", "quantity": 1}]
        number = ok(create(mcp, mcp.demo.priya, "w-lines", lines=pair))["request_number"]
        rows = [
            {"outcome": "approve", "clauses": ["EQ-3.1", "EQ-5.1"], "reasons": []},
            {"outcome": "escalate", "clauses": ["EQ-11.2"], "reasons": ["off_catalogue"]},
        ]

        escalate = {**approve(number), "outcome": "escalate", "reasons": ["off_catalogue"]}
        decided = ok(mcp.call("record_decision", {**escalate, "lines": rows}, roles=BOTH))
        shown = ok(
            mcp.call(
                "get_my_request", {"conversation_id": mcp.demo.priya, "request_number": number}
            )
        )

        assert decided["decision"]["lines"] == rows == shown["decision"]["lines"]

    def test_per_item_outcomes_must_match_the_requests_lines(self, mcp: Running) -> None:
        number = ok(create(mcp, mcp.demo.priya, "w-lines-count"))["request_number"]
        row = {"outcome": "approve", "clauses": ["EQ-3.1"], "reasons": []}

        message = error(
            mcp.call("record_decision", {**approve(number), "lines": [row, row]}, roles=BOTH)
        )

        assert "[invalid_argument]" in message
        assert mcp.container.ticketing.get(number).decision is None  # type: ignore[union-attr]

    def test_without_per_item_outcomes_the_decision_has_none(self, mcp: Running) -> None:
        number = ok(create(mcp, mcp.demo.priya, "w-lines-none"))["request_number"]

        decided = ok(mcp.call("record_decision", approve(number), roles=BOTH))

        assert decided["decision"]["lines"] == []

    def test_a_denial_waits_for_sign_off(self, mcp: Running) -> None:
        number = ok(create(mcp, mcp.demo.priya, "w-deny"))["request_number"]

        denied = ok(mcp.call("record_decision", {**approve(number), "outcome": "deny"}, roles=BOTH))

        assert denied["status"] == RequestStatus.AWAITING_SIGNOFF.value

    @pytest.mark.parametrize(
        ("outcome", "reasons"), [("escalate", []), ("approve", ["over_cost_threshold"])]
    )
    def test_reasons_go_with_escalations_only(
        self, mcp: Running, outcome: str, reasons: list[str]
    ) -> None:
        number = ok(create(mcp, mcp.demo.priya, f"w-reasons-{outcome}"))["request_number"]

        message = error(
            mcp.call(
                "record_decision",
                {**approve(number), "outcome": outcome, "reasons": reasons},
                roles=BOTH,
            )
        )

        assert "[invalid_argument]" in message

    def test_work_notes_are_signed_by_the_token_subject(self, mcp: Running) -> None:
        ok(
            mcp.call(
                "add_work_note",
                {"request_number": mcp.demo.ethan_request, "text": "Checked the dock stock."},
                roles=BOTH,
            )
        )

        context = ok(mcp.call("get_request_context", {"request_number": mcp.demo.ethan_request}))
        notes = context["request"]["work_notes"]
        assert notes[-1] == {
            **notes[-1],
            "author": "kestrel-agent",
            "text": "Checked the dock stock.",
        }

    def test_assignment_to_the_review_queue(self, mcp: Running) -> None:
        number = ok(create(mcp, mcp.demo.ethan, "w-assign"))["request_number"]

        assigned = ok(
            mcp.call(
                "assign_request",
                {"request_number": number, "queue": "IT Equipment Review"},
                roles=BOTH,
            )
        )

        assert assigned["assigned_to"] == "IT Equipment Review"

    def test_an_unknown_queue_is_refused(self, mcp: Running) -> None:
        result = mcp.call(
            "assign_request",
            {"request_number": mcp.demo.ethan_request, "queue": "CEO inbox"},
            roles=BOTH,
        )

        assert result.is_error


def ticket_for(mcp: Running, conversation: str, number: str, **extra: Any) -> Any:
    arguments = {"conversation_id": conversation, "request_number": number, **extra}
    return mcp.call("create_ticket_for_request", arguments, roles=BOTH)


class TestTicketForRequest:
    """Open a diagnostic ticket from a card (brief: Denied, "Open a diagnostic ticket").

    The server finds the device from the request: the asset a line replaces, else the
    employee's own asset in that line's category. Scoped by conversation and request.
    """

    def test_the_device_is_found_from_the_request(self, mcp: Running) -> None:
        made = ok(ticket_for(mcp, mcp.demo.priya, mcp.demo.priya_request))

        record = mcp.container.ticketing.get(made["request_number"])
        assert record is not None and record.kind is RequestKind.DIAGNOSTIC
        assert record.asset_tag == "KA-0002"  # her MON-27, the request's item
        assert (record.employee_id, record.conversation_id) == ("KES-1001", mcp.demo.priya)
        assert mcp.demo.priya_request in record.summary
        assert made["kind"] == "diagnostic" and made["status"] == "received"

    def test_again_is_the_same_ticket(self, mcp: Running) -> None:
        first = ok(ticket_for(mcp, mcp.demo.priya, mcp.demo.priya_request))
        again = ok(ticket_for(mcp, mcp.demo.priya, mcp.demo.priya_request))

        assert first["request_number"] == again["request_number"]

    def test_the_asset_a_line_replaces_comes_first(self, mcp: Running) -> None:
        line = {"item_id": "LAP-16-PERF", "replacement": True, "replaces_asset_tag": "KA-0001"}
        number = ok(create(mcp, mcp.demo.priya, "t-replace", lines=[line]))["request_number"]

        made = ok(ticket_for(mcp, mcp.demo.priya, number, line=0))

        record = mcp.container.ticketing.get(made["request_number"])
        assert record is not None and record.asset_tag == "KA-0001"

    def test_someone_elses_request_looks_like_a_missing_one(self, mcp: Running) -> None:
        theirs = error(ticket_for(mcp, mcp.demo.priya, mcp.demo.ethan_request))
        missing = error(ticket_for(mcp, mcp.demo.priya, "REQ-999999"))

        assert "[not_found]" in theirs and "[not_found]" in missing
        assert theirs.replace(mcp.demo.ethan_request, "N") == missing.replace("REQ-999999", "N")
        assert "Ethan" not in theirs and "KES-1020" not in theirs

    def test_a_request_with_no_device_of_theirs_is_refused(self, mcp: Running) -> None:
        before = len(mcp.container.ticketing.list_for_employee("KES-1020"))

        message = error(ticket_for(mcp, mcp.demo.ethan, mcp.demo.ethan_request))  # a dock

        assert "[invalid_argument]" in message
        assert len(mcp.container.ticketing.list_for_employee("KES-1020")) == before

    def test_a_line_the_request_does_not_have_is_refused(self, mcp: Running) -> None:
        message = error(ticket_for(mcp, mcp.demo.priya, mcp.demo.priya_request, line=3))

        assert "[invalid_argument]" in message


def approve(number: str) -> dict[str, Any]:
    return {
        "request_number": number,
        "outcome": "approve",
        "clauses": ["EQ-3.1"],
        "reasons": [],
        "pipeline": "rules_first",
        "strategy": "rules-first",
        "explanation": "Within the engineering bundle.",
    }


class TestRoles:
    def test_a_read_token_cannot_write(self, mcp: Running) -> None:
        before = len(mcp.container.ticketing.list_for_employee("KES-1001"))

        result = mcp.call(
            "create_equipment_request",
            {
                "conversation_id": mcp.demo.priya,
                "summary": "Dock",
                "idempotency_key": "r-read-only",
                "request_type": "in_bundle_request",
                "lines": [{"item_id": "DOCK-USBC"}],
                "delivery": "office",
            },
            roles=(READ_ROLE,),
        )

        assert "[forbidden]" in error(result) and WRITE_ROLE in text(result)
        assert len(mcp.container.ticketing.list_for_employee("KES-1001")) == before

    def test_a_write_token_cannot_read(self, mcp: Running) -> None:
        result = mcp.call(
            "get_my_profile", {"conversation_id": mcp.demo.priya}, roles=(WRITE_ROLE,)
        )

        assert "[forbidden]" in error(result) and READ_ROLE in text(result)
        assert "Priya" not in text(result)

    @pytest.mark.parametrize("tool", sorted(WRITE_TOOLS))
    def test_every_write_tool_needs_its_role(self, mcp: Running, tool: str) -> None:
        arguments = {
            "add_work_note": {"request_number": mcp.demo.ethan_request, "text": "x"},
            "assign_request": {
                "request_number": mcp.demo.ethan_request,
                "queue": "IT Equipment Review",
            },
            "create_diagnostic_ticket": {
                "conversation_id": mcp.demo.priya,
                "asset_tag": "KA-0001",
                "summary": "x",
                "idempotency_key": "r-diag",
            },
            "create_ticket_for_request": {
                "conversation_id": mcp.demo.priya,
                "request_number": mcp.demo.priya_request,
            },
            "create_equipment_request": {
                "conversation_id": mcp.demo.priya,
                "summary": "x",
                "idempotency_key": "r-eq",
                "request_type": "in_bundle_request",
                "lines": [{"item_id": "DOCK-USBC"}],
                "delivery": "office",
            },
            "mark_checking_policy": {"request_number": mcp.demo.ethan_request},
            "record_decision": approve(mcp.demo.ethan_request),
            "record_review": {
                "request_number": mcp.demo.ethan_request,
                "action": "approve",
                "note": "x",
            },
        }[tool]

        message = error(mcp.call(tool, arguments, roles=(READ_ROLE,)))

        assert "[forbidden]" in message and TOOL_ROLES[tool] in message
