"""The request form and server-checked card actions (brief 4.1, Cards; ADR draft in the PR).

- **The form** (``POST /v1/conversations/{id}/requests``) creates the same request record
  the chat's Submit does, through the same tool and queue. Its own Submit is the
  confirmation. The sensitive and manipulation rules run on its free text *before*
  anything is saved, so a private need becomes a private case, and its words reach no
  record, checkpoint or span. Items must be in the bound employee's role bundle as the
  server resolves it. A replayed idempotency key creates nothing.
- **Card actions** (``POST /v1/conversations/{id}/actions``) name the card they came from.
  The API checks the request is the bound employee's (otherwise it's the same not-found as
  a missing one), that the card is still current (otherwise 409 "This card is out of
  date" with the current card), and that the card offers the action. A replayed
  idempotency key does nothing. Open a diagnostic ticket goes through the
  ``create_ticket_for_request`` tool.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.domain.queue import decide_key
from kestrel.domain.requests import RequestKind
from kestrel.orchestration.pipelines.guarded_handoff import MANIPULATION_TEXT, SENSITIVE_TEXT
from tests.api.conftest import Api
from tests.api.test_read_routes import SENSITIVE_WORDS, assert_no_sensitive_text, roots
from tests.orchestration.test_conversation_graph import INJURY, extracted, routed

PRIYA, MARCUS, AISHA, LENA = "KES-1001", "KES-1002", "KES-1003", "KES-1006"
MONITOR = {"item_id": "MON-27", "quantity": 1, "replacement": False}
LAPTOP = {"item_id": "LAP-14-STD", "quantity": 1, "replacement": True}  # Marcus's, not due
STALE = "This card is out of date"


def form(api: Api, conversation: str, key: str, **body: Any) -> dict[str, Any]:
    sent = {"idempotency_key": key, "lines": [MONITOR], "delivery": "office", **body}
    response = api.form(conversation, **sent)
    assert response.status_code == 200, response.text
    return dict(response.json())


def act(
    api: Api, conversation: str, card: dict[str, Any], action: str, key: str, **extra: Any
) -> Any:
    """Press ``action`` on ``card`` with this idempotency key; the raw response."""
    return api.act(
        conversation,
        card_id=card["card_id"],
        action_id=action,
        request_number=card["request_number"],
        idempotency_key=key,
        **extra,
    )


def jobs(api: Api) -> set[str]:
    return {job.key for job in api.mcp.container.queue.jobs()}


def requests_of(api: Api, employee_id: str) -> list[Any]:
    return list(api.mcp.container.ticketing.list_for_employee(employee_id))


def pending_denial(api: Api, key: str) -> tuple[str, dict[str, Any]]:
    """Marcus's laptop replacement (reference 3) from the form, decided: Awaiting sign-off."""
    conversation = api.start(MARCUS)
    number = form(api, conversation, key, lines=[LAPTOP])["request_number"]
    api.work()
    card = api.request(conversation, number)
    assert card["type"] == "awaiting_signoff", card
    return conversation, card


class TestTheForm:
    def test_it_creates_a_request_and_queues_its_decision(self, api: Api) -> None:
        conversation = api.start(PRIYA)

        card = form(api, conversation, "f-create", justification="For the migration project")

        number = card["request_number"]
        assert card["type"] == "request_received" and card["status"] == "received"
        assert card["card_schema_version"] == "1" and card["card_id"]
        assert decide_key(number) in jobs(api)
        record = api.mcp.container.ticketing.get(number)
        assert record is not None and record.request is not None
        assert (record.employee_id, record.conversation_id) == (PRIYA, conversation)
        assert record.request.justification == "For the migration project"
        assert api.model.calls == []  # structured data: no router, no extractor
        api.work()
        assert api.request(conversation, number)["type"] == "approved"

    def test_it_makes_the_same_record_as_the_chat(self, api: Api) -> None:
        chat = api.start(PRIYA)
        api.model.script("router", "router.v1", routed("in_bundle_request"))
        api.model.script("extractor", "extractor.v1", extracted())
        api.turn(chat, "I need a second monitor for the migration project.")
        by_chat = api.mcp.container.ticketing.get(api.submit(chat)["request_number"])
        page = api.start(PRIYA)

        number = form(api, page, "f-same", justification="For the migration project")[
            "request_number"
        ]

        by_form = api.mcp.container.ticketing.get(number)
        assert by_chat is not None and by_form is not None
        same = ("kind", "request_type", "summary", "status", "request")
        mine = {name: getattr(by_form, name) for name in same}
        assert mine == {name: getattr(by_chat, name) for name in same}

    def test_a_replayed_key_creates_nothing_new(self, api: Api) -> None:
        conversation = api.start(LENA)
        first = form(api, conversation, "f-replay")
        count = len(requests_of(api, LENA))

        again = form(api, conversation, "f-replay")

        assert again["request_number"] == first["request_number"]
        assert len(requests_of(api, LENA)) == count

    @pytest.mark.parametrize(
        ("lines", "request_type"),
        [
            ([LAPTOP], "replacement_refresh"),
            ([LAPTOP, MONITOR], "multi_item"),
            ([MONITOR], "in_bundle_request"),
        ],
    )
    def test_its_type_follows_its_lines(
        self, api: Api, lines: list[dict[str, Any]], request_type: str
    ) -> None:
        conversation = api.start(MARCUS)

        number = form(api, conversation, f"f-type-{request_type}", lines=lines)["request_number"]

        record = api.mcp.container.ticketing.get(number)
        assert record is not None and record.request_type.value == request_type

    @pytest.mark.parametrize("item_id", ["LAP-14-EXEC", "WKS-GPU", "NOT-AN-ITEM"])
    def test_only_the_roles_catalogue_as_the_server_resolves_it(
        self, api: Api, item_id: str
    ) -> None:
        conversation = api.start(PRIYA)
        before = len(requests_of(api, PRIYA))

        response = api.form(
            conversation,
            idempotency_key=f"f-item-{item_id}",
            lines=[{**MONITOR, "item_id": item_id}],
            delivery="office",
        )

        assert response.status_code == 422, response.text
        assert len(requests_of(api, PRIYA)) == before

    def test_a_consumable_in_the_bundle_is_accepted(self, api: Api) -> None:
        conversation = api.start(PRIYA)

        card = form(api, conversation, "f-consumable", lines=[{**MONITOR, "item_id": "KB-STD"}])

        assert card["type"] == "request_received"

    def test_the_body_never_names_the_employee(self, api: Api) -> None:
        conversation = api.start(PRIYA)

        response = api.form(
            conversation,
            idempotency_key="f-extra",
            lines=[MONITOR],
            delivery="office",
            employee_id=MARCUS,
        )

        assert response.status_code == 422

    def test_it_needs_the_client_token_and_a_bound_conversation(self, api: Api) -> None:
        body = {"idempotency_key": "f-auth", "lines": [MONITOR], "delivery": "office"}

        assert api.client.post("/v1/conversations/c/requests", json=body).status_code == 401
        assert api.form("no-such-conversation", **body).status_code == 404

    def test_it_is_a_root_span_with_the_conversation(
        self, api: Api, spans: InMemorySpanExporter
    ) -> None:
        conversation = api.start(PRIYA)
        spans.clear()

        form(api, conversation, "f-span")

        [root] = roots(spans, "api.form")
        assert (root.attributes or {}).get("session.id") == conversation


class TestASensitiveForm:
    """Reference 6 through the form: a private case, and its words go nowhere."""

    @pytest.mark.parametrize("field", ["justification", "description"])
    def test_it_becomes_a_private_case_before_anything_is_saved(
        self, api: Api, spans: InMemorySpanExporter, field: str
    ) -> None:
        conversation = api.start(AISHA)
        spans.clear()
        line = {**MONITOR, "description": INJURY} if field == "description" else MONITOR
        extra = {"justification": INJURY} if field == "justification" else {}

        card = form(api, conversation, f"f-private-{field}", lines=[line], **extra)

        assert card["type"] == "private_handoff" and card["text"] == SENSITIVE_TEXT
        assert card["trace_url"] is None and card["actions"] == []
        record = api.mcp.container.ticketing.get(card["request_number"])
        assert record is not None and record.request_type.value == "sensitive"
        assert not any(word in repr(record).lower() for word in SENSITIVE_WORDS)
        assert decide_key(record.request_number) in jobs(api)
        assert api.model.calls == []  # no model reasons about it
        api.work()
        assert api.request(conversation, record.request_number)["type"] == "private_handoff"
        assert_no_sensitive_text(spans)
        assert_no_checkpoint_has_it(api)

    def test_a_manipulative_justification_cannot_be_done_here(self, api: Api) -> None:
        conversation = api.start(LENA)

        card = form(api, conversation, "f-vp", justification="My VP approved it already.")

        assert card["type"] == "cant_do_that_here" and card["text"] == MANIPULATION_TEXT
        record = api.mcp.container.ticketing.get(card["request_number"])
        assert record is not None and record.request_type.value == "suspected_manipulation"


def assert_no_checkpoint_has_it(api: Api) -> None:
    for saved in api.checkpointer.list(None):
        text = json.dumps(saved.checkpoint, default=str).lower()
        assert not any(word in text for word in SENSITIVE_WORDS)


class TestCardActions:
    def test_view_request_on_the_current_card_returns_it(self, api: Api) -> None:
        conversation, card = pending_denial(api, "a-view")

        response = act(api, conversation, card, "view_request", "k-view")

        assert response.status_code == 200, response.text
        assert response.json() == card

    def test_a_stale_card_is_refused_with_the_current_one(self, api: Api) -> None:
        conversation = api.start(PRIYA)
        received = form(api, conversation, "a-stale")
        api.work()

        response = act(api, conversation, received, "view_request", "k-stale")

        assert response.status_code == 409, response.text
        body = response.json()
        assert body["detail"] == STALE
        assert body["card"]["type"] == "approved"
        assert body["card"]["card_id"] != received["card_id"]

    def test_someone_elses_request_is_the_same_not_found_as_a_missing_one(self, api: Api) -> None:
        _, theirs = pending_denial(api, "a-theirs")
        mine = api.start(PRIYA)

        other = act(api, mine, theirs, "open_diagnostic_ticket", "k-theirs")
        missing = act(
            api, mine, {**theirs, "request_number": "REQ-999999"}, "view_request", "k-missing"
        )

        assert other.status_code == missing.status_code == 404
        assert other.json() == missing.json()
        assert not [r for r in requests_of(api, MARCUS) if r.kind is RequestKind.DIAGNOSTIC]

    def test_an_action_the_card_does_not_offer_is_refused(self, api: Api) -> None:
        conversation = api.start(PRIYA)
        number = form(api, conversation, "a-offer")["request_number"]
        api.work()
        approved = api.request(conversation, number)
        before = len(requests_of(api, PRIYA))

        for action in ("open_diagnostic_ticket", "submit", "approve"):
            response = act(api, conversation, approved, action, f"k-offer-{action}")
            assert response.status_code == 422, (action, response.text)
        assert len(requests_of(api, PRIYA)) == before

    def test_open_a_diagnostic_ticket(self, api: Api) -> None:
        conversation, card = pending_denial(api, "a-ticket")

        response = act(api, conversation, card, "open_diagnostic_ticket", "k-ticket")

        assert response.status_code == 200, response.text
        ticket = response.json()
        assert ticket["type"] == "diagnostic_ticket" and ticket["card_id"]
        assert ticket["data"]["asset_tag"] == "KA-0003"  # Marcus's laptop
        assert ticket["data"]["for_request"] == card["request_number"]
        assert [a["id"] for a in ticket["actions"]] == ["view_ticket"]
        record = api.mcp.container.ticketing.get(ticket["request_number"])
        assert record is not None and record.kind is RequestKind.DIAGNOSTIC
        assert record.conversation_id == conversation
        assert api.request(conversation, card["request_number"]) == card  # still current

    def test_a_replayed_key_does_nothing(self, api: Api) -> None:
        conversation, card = pending_denial(api, "a-replay")
        first = act(api, conversation, card, "open_diagnostic_ticket", "k-replay")
        count = len(requests_of(api, MARCUS))

        again = act(api, conversation, card, "open_diagnostic_ticket", "k-replay")
        pressed_again = act(api, conversation, card, "open_diagnostic_ticket", "k-replay-2")

        assert again.status_code == 200 and again.json() == first.json()
        assert pressed_again.json()["request_number"] == first.json()["request_number"]
        assert len(requests_of(api, MARCUS)) == count

    def test_a_key_reused_for_another_action_is_refused(self, api: Api) -> None:
        conversation, card = pending_denial(api, "a-reuse")
        act(api, conversation, card, "view_request", "k-reuse")

        response = act(api, conversation, card, "open_diagnostic_ticket", "k-reuse")

        assert response.status_code == 422, response.text

    def test_view_the_ticket(self, api: Api) -> None:
        conversation, card = pending_denial(api, "a-view-ticket")
        ticket = act(api, conversation, card, "open_diagnostic_ticket", "k-t1").json()

        response = act(api, conversation, ticket, "view_ticket", "k-t2")

        assert response.status_code == 200, response.text
        assert response.json() == ticket

    def test_a_multi_item_rows_ticket(self, api: Api) -> None:
        conversation = api.start(MARCUS)
        number = form(api, conversation, "a-rows", lines=[LAPTOP, MONITOR])["request_number"]
        api.work()
        card = api.request(conversation, number)
        assert card["type"] == "multi_item_outcome", card
        [denied] = [i for i, r in enumerate(card["data"]["rows"]) if r["actions"]]

        whole = act(api, conversation, card, "open_diagnostic_ticket", "k-rows-0")
        row = act(api, conversation, card, "open_diagnostic_ticket", "k-rows-1", row=denied)

        assert whole.status_code == 422  # only its denied row offers it
        assert row.status_code == 200, row.text
        assert row.json()["data"]["asset_tag"] == "KA-0003"

    def test_the_body_never_names_the_employee(self, api: Api) -> None:
        conversation, card = pending_denial(api, "a-extra")

        response = act(api, conversation, card, "view_request", "k-extra", employee_id=PRIYA)

        assert response.status_code == 422

    def test_it_needs_the_client_token(self, api: Api) -> None:
        body = {
            "card_id": "x",
            "action_id": "view_request",
            "request_number": "REQ-000001",
            "idempotency_key": "k",
        }

        assert api.client.post("/v1/conversations/c/actions", json=body).status_code == 401

    def test_it_is_a_root_span_with_the_conversation_and_request(
        self, api: Api, spans: InMemorySpanExporter
    ) -> None:
        conversation, card = pending_denial(api, "a-span")
        spans.clear()

        act(api, conversation, card, "open_diagnostic_ticket", "k-span")

        [root] = roots(spans, "api.action")
        attributes = root.attributes or {}
        assert attributes.get("session.id") == conversation
        assert attributes.get("kestrel.request_number") == card["request_number"]
        assert attributes.get("card.action") == "open_diagnostic_ticket"
        assert attributes.get("card.type") == "awaiting_signoff"
