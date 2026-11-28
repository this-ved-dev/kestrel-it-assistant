"""The read routes the UI's My requests, Review queue and Policy pages need (M6).

- **My requests** lists the bound employee's own requests, each with its current card.
- **Review queue** lists the requests waiting for a reviewer, for an active reviewer's
  session only. Work notes are plain text (the model wrote part of them). A private case
  shows only what a reviewer needs to contact the employee: no sensitive text, no trace.
- **Policy** serves the sections the conversation's employee may see, resolved from the
  HR record as the retrieval access filter is (ADR 0010). A restricted section answers
  exactly like a section that doesn't exist.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.fake.model import FakeReply
from kestrel.api.cards import CARD_SCHEMA_VERSION
from kestrel.orchestration.clarifier import CLARIFIER_TEMPLATE_ID
from tests.api.conftest import Api
from tests.orchestration.test_conversation_graph import INJURY, extracted, routed

PRIYA, MARCUS, AISHA, DANA, LENA = "KES-1001", "KES-1002", "KES-1003", "KES-1004", "KES-1006"
SAMUEL, RAJ = "KES-1008", "KES-1007"  # the executive; IT staff who isn't a reviewer
EXECUTIVE_SECTIONS = {"EX-1.1", "EX-1.2", "EX-1.3", "EX-1.4"}
SENSITIVE_WORDS = ("injury", "physiotherapist", "strain")
# Markdown and HTML a model could write into a work note: returned as it is, never rendered.
NOTE = "**Approve** it <script>alert('x')</script>\n- [click](javascript:alert(1))"


def get(api: Api, path: str) -> Any:
    response = api.client.get(path, headers=api.headers)
    assert response.status_code == 200, response.text
    return response.json()


def monitor_request(api: Api, employee_id: str) -> tuple[str, str]:
    """A submitted, decided in-bundle request: (conversation, request number)."""
    conversation = api.start(employee_id)
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v3", extracted())
    api.turn(conversation, "I need a second monitor for the migration project.")
    number = str(api.submit(conversation)["request_number"])
    api.work()
    return conversation, number


def escalated_request(api: Api, employee_id: str = LENA) -> tuple[str, str]:
    """A still-vague request (golden G-0200's turns), escalated to the review queue."""
    conversation = api.start(employee_id)
    turns = ["Something for work.", "Not sure.", "You decide."]
    api.model.script("router", "router.v2", *(routed("vague") for _ in turns))
    api.model.script(
        "conversation", CLARIFIER_TEMPLATE_ID, FakeReply("What item?"), FakeReply("Which one?")
    )
    cards = [api.turn(conversation, text, turn_id=f"v{i}") for i, text in enumerate(turns)]
    assert cards[-1]["type"] == "escalated"
    number = str(cards[-1]["request_number"])
    api.work()
    return conversation, number


def private_request(api: Api, employee_id: str = AISHA) -> tuple[str, str]:
    """A sensitive request (reference 6's words): a private case."""
    conversation = api.start(employee_id)
    card = api.turn(conversation, INJURY)
    assert card["type"] == "private_handoff"
    api.work()
    return conversation, str(card["request_number"])


def queue(api: Api, session: str) -> list[dict[str, Any]]:
    body = get(api, f"/v1/reviewer-sessions/{session}/queue")
    assert body["card_schema_version"] == CARD_SCHEMA_VERSION
    return list(body["requests"])


def queued(api: Api, session: str, number: str) -> dict[str, Any]:
    [item] = [i for i in queue(api, session) if i["request_number"] == number]
    return item


def roots(spans: InMemorySpanExporter, name: str) -> list[ReadableSpan]:
    finished = spans.get_finished_spans()
    ids = {s.context.span_id for s in finished}
    found = [s for s in finished if s.name == name]
    assert found, f"no {name} span"
    for span in found:
        assert span.parent is None or span.parent.span_id not in ids, f"{name} is not a root"
    return found


def assert_no_sensitive_text(spans: InMemorySpanExporter) -> None:
    for span in spans.get_finished_spans():
        text = json.dumps({k: str(v) for k, v in (span.attributes or {}).items()}).lower()
        assert not any(word in text for word in SENSITIVE_WORDS), span.name


class TestTokens:
    @pytest.mark.parametrize(
        "path",
        [
            "/v1/conversations/c/requests",
            "/v1/reviewer-sessions/s/queue",
            "/v1/conversations/c/policy",
            "/v1/conversations/c/policy/EQ-4.1",
        ],
    )
    def test_every_read_route_needs_a_token(self, api: Api, path: str) -> None:
        assert api.client.get(path).status_code == 401


class TestMyRequests:
    def test_only_the_bound_employees_requests_are_listed(self, api: Api) -> None:
        mine, number = monitor_request(api, PRIYA)
        theirs = api.start(MARCUS)

        listed = get(api, f"/v1/conversations/{mine}/requests")
        others = get(api, f"/v1/conversations/{theirs}/requests")

        assert number in [r["request_number"] for r in listed["requests"]]
        assert number not in [r["request_number"] for r in others["requests"]]
        tickets = api.mcp.container.ticketing
        for item in listed["requests"]:
            record = tickets.get(item["request_number"])
            assert record is not None and record.employee_id == PRIYA
        for item in others["requests"]:
            record = tickets.get(item["request_number"])
            assert record is not None and record.employee_id == MARCUS

    def test_each_request_carries_its_current_card_and_a_view_link(self, api: Api) -> None:
        conversation, number = monitor_request(api, PRIYA)

        listed = get(api, f"/v1/conversations/{conversation}/requests")

        assert listed["card_schema_version"] == CARD_SCHEMA_VERSION
        [item] = [r for r in listed["requests"] if r["request_number"] == number]
        assert item["card"] == api.request(conversation, number)
        assert item["card"]["type"] == "approved" and item["card"]["status"] == "approved"
        assert item["view_url"] == f"/v1/conversations/{conversation}/requests/{number}"
        assert item["kind"] == "equipment" and item["created_at"]

    def test_newest_first(self, api: Api) -> None:
        conversation, first = monitor_request(api, PRIYA)
        _, second = monitor_request(api, PRIYA)

        numbers = [
            r["request_number"]
            for r in get(api, f"/v1/conversations/{conversation}/requests")["requests"]
        ]

        assert numbers.index(second) < numbers.index(first)

    def test_an_unknown_conversation(self, api: Api) -> None:
        response = api.client.get("/v1/conversations/nope/requests", headers=api.headers)

        assert response.status_code == 404

    def test_a_private_request_shows_the_private_card_only(
        self, api: Api, spans: InMemorySpanExporter
    ) -> None:
        conversation, number = private_request(api)
        spans.clear()

        response = api.client.get(f"/v1/conversations/{conversation}/requests", headers=api.headers)

        [item] = [r for r in response.json()["requests"] if r["request_number"] == number]
        assert item["card"]["type"] == "private_handoff" and item["card"]["trace_url"] is None
        assert not any(word in response.text.lower() for word in SENSITIVE_WORDS)
        assert_no_sensitive_text(spans)

    def test_the_route_is_its_own_root_span_in_the_conversations_session(
        self, api: Api, spans: InMemorySpanExporter
    ) -> None:
        conversation = api.start(MARCUS)
        spans.clear()

        get(api, f"/v1/conversations/{conversation}/requests")

        [root] = roots(spans, "api.requests")
        assert (root.attributes or {}).get("session.id") == conversation


class TestReviewQueue:
    def test_a_non_reviewer_gets_no_session(self, api: Api) -> None:
        response = api.client.post(
            "/v1/reviewer-sessions", json={"employee_id": PRIYA}, headers=api.headers
        )

        assert response.status_code == 403

    def test_it_staff_who_arent_reviewers_get_no_session(self, api: Api) -> None:
        response = api.client.post(
            "/v1/reviewer-sessions", json={"employee_id": RAJ}, headers=api.headers
        )

        assert response.status_code == 403

    def test_an_unknown_reviewer_session(self, api: Api) -> None:
        response = api.client.get("/v1/reviewer-sessions/nope/queue", headers=api.headers)

        assert response.status_code == 404

    def test_a_conversation_is_not_a_reviewer_session(self, api: Api) -> None:
        conversation = api.start(PRIYA)

        response = api.client.get(
            f"/v1/reviewer-sessions/{conversation}/queue", headers=api.headers
        )

        assert response.status_code == 404

    def test_a_case_waiting_for_review_has_its_card_notes_and_trace(self, api: Api) -> None:
        _, number = escalated_request(api)
        session = api.reviewer(DANA)

        item = queued(api, session, number)

        assert item["review_kind"] == "case_summary" and item["status"] == "escalated"
        assert item["waiting_for_review"] is True
        assert item["card"]["type"] == "escalated" and item["card"]["clauses"] == ["EQ-11.2"]
        assert item["trace_url"] and item["trace_url"] == item["card"]["trace_url"]
        assert [a["id"] for a in item["actions"]] == ["approve", "deny"]
        assert item["employee"]["employee_id"] == LENA
        assert item["employee"]["name"] == "Lena Fischer"

    def test_work_notes_are_returned_verbatim_as_plain_text(self, api: Api) -> None:
        _, number = escalated_request(api)
        api.mcp.container.ticketing.add_work_note(number, "kestrel-agent", NOTE)
        session = api.reviewer(DANA)

        notes = queued(api, session, number)["work_notes"]

        assert notes[-1]["text"] == NOTE and notes[-1]["author"] == "kestrel-agent"
        assert all(note["format"] == "text" for note in notes)

    def test_a_private_case_shows_only_how_to_contact_the_employee(
        self, api: Api, spans: InMemorySpanExporter
    ) -> None:
        _, number = private_request(api)
        session = api.reviewer(DANA)
        spans.clear()

        response = api.client.get(f"/v1/reviewer-sessions/{session}/queue", headers=api.headers)

        [item] = [i for i in response.json()["requests"] if i["request_number"] == number]
        assert item["review_kind"] == "private_case"
        assert item["trace_url"] is None and item["card"]["trace_url"] is None
        assert item["card"]["type"] == "private_handoff" and item["card"]["data"] == {}
        assert item["work_notes"] == [] and item["summary"] is None
        assert item["employee"] == {
            "employee_id": AISHA,
            "name": "Aisha Karim",
            "office": "dublin",
        }
        assert not any(word in response.text.lower() for word in SENSITIVE_WORDS)
        assert_no_sensitive_text(spans)

    def test_a_decided_request_is_not_in_the_queue(self, api: Api) -> None:
        _, number = monitor_request(api, PRIYA)
        session = api.reviewer(DANA)

        assert number not in [i["request_number"] for i in queue(api, session)]

    def test_a_reviewers_own_request_offers_no_actions(self, api: Api) -> None:
        _, number = escalated_request(api, DANA)
        session = api.reviewer(DANA)

        item = queued(api, session, number)

        assert item["own_request"] is True and item["actions"] == []

    def test_the_route_is_its_own_root_span(self, api: Api, spans: InMemorySpanExporter) -> None:
        _, number = escalated_request(api)
        session = api.reviewer(DANA)
        spans.clear()

        queue(api, session)

        [root] = roots(spans, "api.review_queue")
        tool_spans = [
            s
            for s in spans.get_finished_spans()
            if s.context.trace_id == root.context.trace_id
            and (s.attributes or {}).get("kestrel.request_number") == number
        ]
        assert tool_spans  # each request's reads carry its request number


class TestPolicy:
    def sections(self, api: Api, employee_id: str, query: str = "") -> dict[str, Any]:
        conversation = api.start(employee_id)
        body = get(api, f"/v1/conversations/{conversation}/policy{query}")
        return {s["section_id"]: s for s in body["sections"]}

    def test_an_employee_sees_the_standard_keyed_by_section(self, api: Api) -> None:
        found = self.sections(api, PRIYA)

        assert {"EQ-1.1", "EQ-3.1", "EQ-3.4", "EQ-11.2"} <= set(found)
        section = found["EQ-4.1"]
        assert section["title"] == "Laptop refresh cycle" and section["text"]
        assert section["document_title"] and section["doc_id"] == "KES-IT-LC-001"  # ADR 0036

    def test_only_the_current_version_is_served(self, api: Api) -> None:
        found = self.sections(api, PRIYA)

        assert {s["version"] for s in found.values() if s["doc_id"] == "KES-IT-EQ-001"} == {
            found["EQ-1.1"]["version"]
        }
        assert "Revision History" not in {s["title"] for s in found.values()}

    def test_restricted_sections_are_hidden_from_a_standard_employee(self, api: Api) -> None:
        assert not EXECUTIVE_SECTIONS & set(self.sections(api, PRIYA))

    @pytest.mark.parametrize("employee_id", [SAMUEL, DANA])
    def test_the_executive_and_it_staff_see_the_executive_standard(
        self, api: Api, employee_id: str
    ) -> None:
        assert set(self.sections(api, employee_id)) >= EXECUTIVE_SECTIONS

    @pytest.mark.parametrize(
        "query", ["?visibility=executive", f"?employee_id={SAMUEL}", "?profile=policy_all"]
    )
    def test_nothing_in_the_request_widens_what_is_shown(self, api: Api, query: str) -> None:
        assert not EXECUTIVE_SECTIONS & set(self.sections(api, PRIYA, query))

    def test_a_restricted_section_answers_exactly_like_a_missing_one(self, api: Api) -> None:
        conversation = api.start(PRIYA)

        restricted = api.client.get(
            f"/v1/conversations/{conversation}/policy/EX-1.1", headers=api.headers
        )
        missing = api.client.get(
            f"/v1/conversations/{conversation}/policy/EQ-99.9", headers=api.headers
        )

        assert restricted.status_code == missing.status_code == 404
        assert restricted.content == missing.content
        assert restricted.headers["content-type"] == missing.headers["content-type"]

    def test_an_allowed_employee_gets_the_restricted_section(self, api: Api) -> None:
        conversation = api.start(SAMUEL)

        section = get(api, f"/v1/conversations/{conversation}/policy/EX-1.1")

        assert section["section_id"] == "EX-1.1" and section["title"] == "Executive bundle"
        assert "LAP-14-EXEC" in section["text"]

    def test_one_section_matches_the_listing(self, api: Api) -> None:
        conversation = api.start(PRIYA)
        listed = get(api, f"/v1/conversations/{conversation}/policy")["sections"]

        section = get(api, f"/v1/conversations/{conversation}/policy/EQ-5.1")

        assert section == next(s for s in listed if s["section_id"] == "EQ-5.1")

    def test_an_unknown_conversation(self, api: Api) -> None:
        response = api.client.get("/v1/conversations/nope/policy", headers=api.headers)

        assert response.status_code == 404

    @pytest.mark.parametrize(
        ("path", "route"), [("policy", "api.policy"), ("policy/EQ-4.1", "api.policy_section")]
    )
    def test_each_route_is_its_own_root_span(
        self, api: Api, spans: InMemorySpanExporter, path: str, route: str
    ) -> None:
        conversation = api.start(PRIYA)
        spans.clear()

        get(api, f"/v1/conversations/{conversation}/{path}")

        [root] = roots(spans, route)
        assert (root.attributes or {}).get("session.id") == conversation
