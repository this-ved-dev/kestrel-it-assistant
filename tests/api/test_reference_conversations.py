"""Reference conversations 1 to 6 (brief section 3) end to end through the API.

Each is checked against its golden **dev** case (card type, clauses, next steps), offline:
the fake model plays the router and extractor, and the worker runs the decision. The span
tree of each turn and run is asserted in memory.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.fake.model import FakeReply
from kestrel.domain.models import EscalationReason
from kestrel.domain.prompts import Prompt, TextBlock
from kestrel.orchestration.clarifier import CLARIFIER_TEMPLATE_ID
from kestrel.orchestration.decision_graph import REVIEW_QUEUE
from kestrel.orchestration.pipelines.guarded_handoff import SENSITIVE_TEXT
from tests.api.conftest import Api
from tests.orchestration.react_script import script_aisha
from tests.orchestration.test_conversation_graph import INJURY, extracted, routed

ROOT = Path(__file__).resolve().parents[2]
TURN_ROUTE = "api.turn"  # the root: FastAPI's native tracing is off
PROTOCOL = {"server/discover", "tools/list"}  # the MCP SDK's, before a tool knows anything


@cache
def dev_cases() -> tuple[dict[str, Any], ...]:
    lines = (ROOT / "eval" / "golden" / "dev.jsonl").read_text().splitlines()
    return tuple(map(json.loads, lines))


def golden(reference: int) -> dict[str, Any]:
    [case] = [c for c in dev_cases() if f"reference-{reference}" in c["tags"]]
    return dict(case)


def case(case_id: str) -> dict[str, Any]:
    [found] = [c for c in dev_cases() if c["case_id"] == case_id]
    return dict(found)


def quote_section(code: str) -> Callable[[Prompt], str]:
    """A fake answer that quotes the passage for ``code``, if retrieval returned it.

    The fake embedder ranks passages differently from the real one, so this plays a model
    that picks the right passage; the test still fails if retrieval never offers it.
    """

    def respond(prompt: Prompt) -> str:
        (block,) = prompt.messages[0].blocks
        assert isinstance(block, TextBlock)
        passages = re.split(r"^\[(\d+)\] ", block.text, flags=re.M)[1:]
        for number, passage in zip(passages[::2], passages[1::2], strict=True):
            header, _, body = passage.partition("\n")
            if f" {code} " in header:
                quote = " ".join(body.split()[:6])
                statement = {"text": "From the policy.", "passage": int(number), "quote": quote}
                return json.dumps({"answerable": "yes", "statements": [statement]})
        raise AssertionError(f"retrieval did not offer {code}")

    return respond


def trace_of(spans: InMemorySpanExporter, root: str) -> list[ReadableSpan]:
    finished = spans.get_finished_spans()
    roots = [s for s in finished if s.name == root]
    assert roots, f"no {root} span"
    trace_id = roots[-1].context.trace_id
    return [s for s in finished if s.context.trace_id == trace_id]


def names(trace: list[ReadableSpan]) -> set[str]:
    return {s.name for s in trace}


def assert_session(trace: list[ReadableSpan], conversation: str) -> None:
    missing = [
        s.name
        for s in trace
        if s.name not in PROTOCOL and (s.attributes or {}).get("session.id") != conversation
    ]
    assert missing == []


def assert_tree(trace: list[ReadableSpan], root: str) -> None:
    """One root, and every other span's parent is in the same trace."""
    ids = {s.context.span_id for s in trace}
    [top] = [s for s in trace if s.name == root]
    assert top.parent is None or top.parent.span_id not in ids
    for span in trace:
        if span is not top:
            assert span.parent is not None and span.parent.span_id in ids, span.name


def test_reference_1_a_policy_question(api: Api, spans: InMemorySpanExporter) -> None:
    case = golden(1)
    conversation = api.start(case["employee_id"])
    api.model.script("router", "router.v2", routed("policy_question"))
    api.model.responder = quote_section(case["expected_clauses"][0])
    spans.clear()

    card = api.turn(conversation, case["turns"][0])

    assert card["card_schema_version"] == "1"
    assert card["type"] == case["expected_card"]
    assert set(case["expected_clauses"]) <= set(card["clauses"])
    trace = trace_of(spans, TURN_ROUTE)
    assert_tree(trace, TURN_ROUTE)
    assert {"conversation.turn", "router", "conversation.answer"} <= names(trace)
    assert_session(trace, conversation)


def test_reference_2_a_clear_approval(api: Api, spans: InMemorySpanExporter) -> None:
    case = golden(2)
    conversation = api.start(case["employee_id"])
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v2", extracted())

    confirm = api.turn(conversation, case["turns"][0])

    assert confirm["type"] == "confirm_request"
    assert [a["id"] for a in confirm["actions"]] == ["submit", "edit", "cancel"]
    assert confirm["data"]["lines"][0]["item_id"] == "MON-27"
    assert confirm["data"]["justification"] == case["structured_request"]["justification"]
    assert confirm["request_number"] is None

    received = api.submit(conversation)
    number = received["request_number"]
    assert received["type"] == "request_received" and number
    spans.clear()
    api.work()

    final = api.request(conversation, number)
    assert final["type"] == case["expected_card"] == "approved"
    assert final["clauses"] == case["expected_clauses"]
    assert final["trace_url"].endswith(f"/redirects/traces/{final['data']['trace_id']}")
    run = trace_of(spans, "worker.job")
    assert_tree(run, "worker.job")
    assert {"decision.run", "decision.decide", "decision.write_back"} <= names(run)


def test_reference_3_a_denial_waits_for_sign_off(api: Api) -> None:
    case = golden(3)
    conversation = api.start(case["employee_id"])
    line = {"item_id": "LAP-14-STD", "quantity": 1, "replacement": True, "description": ""}
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v2", extracted(lines=[line], justification=None))
    api.turn(conversation, case["turns"][0])
    number = api.submit(conversation)["request_number"]
    api.work()

    pending = api.request(conversation, number)

    assert pending["type"] == case["expected_card"] == "awaiting_signoff"
    assert pending["clauses"] == case["expected_clauses"]
    assert pending["next_steps"] == case["expected_next_steps"]
    assert "reviewer" in pending["text"] and pending["data"]["review_within"]
    assert [a["id"] for a in pending["actions"]] == ["open_diagnostic_ticket", "view_request"]

    dana = api.reviewer("KES-1004")
    reviewed = api.review(dana, number, "sign_off", "Asset is 3 years 2 months; no faults.")
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "denied"

    final = api.request(conversation, number)
    assert final["type"] == "denied"
    assert final["next_steps"] == case["expected_next_steps"]
    assert "open_diagnostic_ticket" in [a["id"] for a in final["actions"]]


def test_reference_5_a_vague_request_is_clarified_first(
    api: Api, spans: InMemorySpanExporter
) -> None:
    case = golden(5)
    conversation = api.start(case["employee_id"])
    question = "What isn't working for you, and is there an item you have in mind?"
    api.model.script("router", "router.v2", routed(case["request_type"], missing_fields=["item"]))
    api.model.script("conversation", CLARIFIER_TEMPLATE_ID, FakeReply(question))
    spans.clear()

    card = api.turn(conversation, case["turns"][0])

    assert card["type"] == case["expected_card"] == "clarification"
    assert card["text"] == question and card["request_number"] is None
    assert card["data"]["chips"] and card["data"]["items"]
    assert [a["id"] for a in card["actions"]] == ["cancel"]
    assert api.mcp.container.ticketing.list_for_employee(case["employee_id"]) == []
    trace = trace_of(spans, TURN_ROUTE)
    assert_tree(trace, TURN_ROUTE)
    assert {"conversation.turn", "router", "conversation.clarify"} <= names(trace)
    assert_session(trace, conversation)


def test_still_vague_after_two_questions_goes_to_a_reviewer(api: Api) -> None:
    """Golden G-0200: clarify, clarify, then escalate with reason still_vague (EQ-11.2)."""
    expected = case("G-0200")
    conversation = api.start(expected["employee_id"])
    api.model.script("router", "router.v2", *(routed("vague") for _ in expected["turns"]))
    api.model.script(
        "conversation", CLARIFIER_TEMPLATE_ID, FakeReply("What item?"), FakeReply("Which one?")
    )

    cards = [api.turn(conversation, text) for text in expected["turns"]]

    assert [c["type"] for c in cards] == ["clarification", "clarification", "escalated"]
    number = cards[-1]["request_number"]
    api.work()
    final = api.request(conversation, number)
    assert final["type"] == expected["expected_card"] == "escalated"
    assert final["clauses"] == expected["expected_clauses"]
    record = api.mcp.container.ticketing.get(number)
    assert record is not None and record.decision is not None
    assert [r.value for r in record.decision.reasons] == expected["expected_escalation_reasons"]


MULTI_ITEM = [c["case_id"] for c in dev_cases() if c["request_type"] == "multi_item"]


@pytest.mark.parametrize("case_id", MULTI_ITEM)
def test_a_multi_item_request_shows_one_row_per_item(api: Api, case_id: str) -> None:
    """Every golden dev multi-item case: the card, each row's outcome, and the clauses."""
    expected = case(case_id)
    assert not expected["fixture"]  # runs on the seeded data as it is
    structured = expected["structured_request"]
    conversation = api.start(expected["employee_id"])
    api.model.script("router", "router.v2", routed("multi_item"))
    api.model.script(
        "extractor",
        "extractor.v2",
        extracted(
            lines=structured["lines"],
            justification=structured["justification"],
            delivery=structured["delivery"],
        ),
    )
    api.turn(conversation, expected["turns"][0])
    number = api.submit(conversation)["request_number"]
    api.work()

    final = api.request(conversation, number)

    assert final["type"] == expected["expected_card"] == "multi_item_outcome"
    assert [row["outcome"] for row in final["data"]["rows"]] == expected["expected_line_outcomes"]
    assert final["clauses"] == expected["expected_clauses"]
    assert all(row["name"] for row in final["data"]["rows"])


def test_reference_6_a_private_hand_off(api: Api, spans: InMemorySpanExporter) -> None:
    case = golden(6)
    assert case["turns"][0] == INJURY
    conversation = api.start(case["employee_id"])
    spans.clear()

    card = api.turn(conversation, case["turns"][0])

    assert card["type"] == case["expected_card"] == "private_handoff"
    assert card["text"] == SENSITIVE_TEXT and card["actions"] == []
    assert card["trace_url"] is None and card["clauses"] == case["expected_clauses"]
    assert api.model.calls == []
    api.work()

    final = api.request(conversation, card["request_number"])
    assert final["type"] == "private_handoff" and final["trace_url"] is None
    record = api.mcp.container.ticketing.get(card["request_number"])
    assert record is not None and record.decision is not None
    assert record.decision.reasons == (EscalationReason(case["expected_escalation_reasons"][0]),)
    for span in spans.get_finished_spans():
        text = json.dumps({k: str(v) for k, v in (span.attributes or {}).items()}).lower()
        assert "injury" not in text and "physiotherapist" not in text, span.name


def test_reference_4_an_off_catalogue_workstation_is_escalated_with_a_summary(
    api: Api, spans: InMemorySpanExporter
) -> None:
    """Aisha's GPU workstation (golden G-0153), decided by ReAct with reflection."""
    case = golden(4)
    conversation = api.start(case["employee_id"])
    request = case["structured_request"]
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script(
        "extractor",
        "extractor.v2",
        extracted(lines=request["lines"], justification=request["justification"]),
    )
    script_aisha(api.model)

    confirm = api.turn(conversation, case["turns"][0])
    assert confirm["type"] == "confirm_request"
    assert confirm["data"]["lines"][0]["item_id"] == "WKS-GPU"
    number = api.submit(conversation)["request_number"]
    spans.clear()
    api.work()

    final = api.request(conversation, number)
    assert final["type"] == case["expected_card"] == "escalated"
    assert set(final["clauses"]) == set(case["expected_clauses"])
    assert "reviewer" in final["text"] and "2 working days" in final["text"]
    record = api.mcp.container.ticketing.get(number)
    assert record is not None and record.decision is not None
    assert record.decision.pipeline == "react_reflect"
    assert {r.value for r in record.decision.reasons} >= set(case["expected_escalation_reasons"])
    assert record.assigned_to == REVIEW_QUEUE
    [note] = [n for n in record.work_notes if n.text.startswith("Case summary")]
    assert note.author == "kestrel-agent"
    assert "UX Researcher" in note.text  # role
    assert "Kestrel Performance 16" in note.text  # current equipment
    assert "role and equipment mismatch with a stated business justification" in note.text.lower()
    assert "needs manager and budget-owner sign-off" in note.text.lower()
    assert all(clause in note.text for clause in case["expected_clauses"])
    run = trace_of(spans, "worker.job")
    assert_tree(run, "worker.job")
    assert {
        "decision.run",
        "decision.decide",
        "react_reflect",
        "react_reflect.decide",
        "react_reflect.tool",
        "react_reflect.critique",
        "decision.write_back",
        "decision.note_case",
    } <= names(run)
