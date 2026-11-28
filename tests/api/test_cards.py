"""The versioned card schema (brief, Cards): what each card shows and which actions it offers."""

from __future__ import annotations

from typing import Any

import pytest

from kestrel.api.cards import CARD_SCHEMA_VERSION, Card, card_for_reply, card_for_request
from kestrel.domain.models import CardType, Outcome
from kestrel.orchestration.conversation_graph import Reply

PHOENIX = "http://127.0.0.1:6006"
TRACE = "ab" * 16


def detail(status: str, request_type: str = "in_bundle_request", **decision: Any) -> dict[str, Any]:
    made = None
    if status not in ("received", "checking_policy"):
        made = {
            "outcome": {"approved": "approve", "denied": "deny", "awaiting_signoff": "deny"}.get(
                status, "escalate"
            ),
            "status": status,
            "clauses": ["EQ-4.1"],
            "reasons": [],
            "pipeline": "rules_first",
            "strategy": "rules-first",
            "trace_id": TRACE,
            "explanation": "Because.",
            **decision,
        }
    return {
        "request_number": "REQ-000007",
        "summary": "x",
        "kind": "equipment",
        "request_type": request_type,
        "status": status,
        "lines": [_line("MON-27")],
        "decision": made,
    }


def _line(item_id: str | None, description: str = "") -> dict[str, Any]:
    return {
        "item_id": item_id,
        "quantity": 1,
        "replacement": False,
        "description": description,
        "replaces_asset_tag": None,
    }


def _row(outcome: str, *clauses: str, reasons: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"outcome": outcome, "clauses": list(clauses), "reasons": list(reasons)}


NAMES = {"MON-27": "27-inch monitor", "LAP-14-STD": "14-inch laptop"}


def multi(status: str, rows: list[dict[str, Any]], **decision: Any) -> dict[str, Any]:
    made = detail(status, "multi_item", lines=rows, **decision)
    made["lines"] = [_line("MON-27"), _line("LAP-14-STD")]
    return made


def multi_card(made: dict[str, Any], next_steps: tuple[str, ...] = ()) -> Any:
    return card_for_request(
        made, next_steps, PHOENIX, review_within="2 working days", item_names=NAMES
    )


def test_every_card_carries_the_schema_version() -> None:
    card = card_for_reply(Reply(CardType.POLICY_ANSWER, Outcome.ANSWER, "Text."), PHOENIX)

    assert card.card_schema_version == CARD_SCHEMA_VERSION == "1"


@pytest.mark.parametrize(
    ("status", "card", "actions"),
    [
        ("received", CardType.REQUEST_RECEIVED, ["view_request"]),
        ("checking_policy", CardType.REQUEST_RECEIVED, ["view_request"]),
        ("approved", CardType.APPROVED, ["view_request"]),
        ("denied", CardType.DENIED, ["open_diagnostic_ticket", "view_request"]),
        ("awaiting_signoff", CardType.AWAITING_SIGNOFF, ["open_diagnostic_ticket", "view_request"]),
        ("escalated", CardType.ESCALATED, ["view_request"]),
    ],
)
def test_a_request_card_follows_its_status(status: str, card: CardType, actions: list[str]) -> None:
    built = card_for_request(detail(status), (), PHOENIX, review_within="2 working days")

    assert built.type is card and [a.id for a in built.actions] == actions
    assert built.request_number == "REQ-000007"


def test_a_decided_request_links_its_trace() -> None:
    built = card_for_request(detail("approved"), (), PHOENIX, review_within="2 working days")

    assert built.trace_url == f"{PHOENIX}/redirects/traces/{TRACE}"
    assert built.data["trace_id"] == TRACE


def test_a_private_case_shows_neither_trace_nor_actions() -> None:
    built = card_for_request(
        detail("escalated", "sensitive", reasons=["sensitive"], clauses=["EQ-9.1"]),
        (),
        PHOENIX,
        review_within="2 working days",
    )

    assert built.type is CardType.PRIVATE_HANDOFF
    assert built.trace_url is None and built.actions == [] and "trace_id" not in built.data


def test_a_manipulation_case_cannot_be_done_here() -> None:
    built = card_for_request(
        detail("escalated", "suspected_manipulation"), (), PHOENIX, review_within="x"
    )

    assert built.type is CardType.CANT_DO_THAT_HERE
    assert [a.id for a in built.actions] == ["view_request"]


def test_awaiting_sign_off_says_roughly_when() -> None:
    built = card_for_request(
        detail("awaiting_signoff"), ("EQ-4.2",), PHOENIX, review_within="2 working days"
    )

    assert built.data["review_within"] == "2 working days" and built.next_steps == ["EQ-4.2"]


@pytest.mark.parametrize(
    ("card", "actions"),
    [
        (CardType.CONFIRM_REQUEST, ["submit", "edit", "cancel"]),
        (CardType.PRIVATE_HANDOFF, []),
        (CardType.CANT_DO_THAT_HERE, ["view_request"]),
        (CardType.SOMETHING_WENT_WRONG, ["try_again"]),
        (CardType.POLICY_ANSWER, []),
        (CardType.CLARIFICATION, ["cancel"]),  # its reply chips are data, sent as turns
    ],
)
def test_reply_cards_offer_the_briefs_actions(card: CardType, actions: list[str]) -> None:
    built = card_for_reply(Reply(card, Outcome.CLARIFY, "x"), PHOENIX)

    assert [a.id for a in built.actions] == actions and built.trace_url is None


class TestMultiItemOutcome:
    """Brief, cards: one row per item with its own outcome and clause (golden multi_item)."""

    def test_one_row_per_item(self) -> None:
        rows = [_row("approve", "EQ-3.1", "EQ-5.1"), _row("approve", "EQ-4.1")]

        built = multi_card(multi("approved", rows))

        assert built.type is CardType.MULTI_ITEM_OUTCOME and built.status == "approved"
        assert [(r["item_id"], r["name"], r["outcome"]) for r in built.data["rows"]] == [
            ("MON-27", "27-inch monitor", "approve"),
            ("LAP-14-STD", "14-inch laptop", "approve"),
        ]
        assert built.data["rows"][0]["clauses"] == ["EQ-3.1", "EQ-5.1"]
        assert [a.id for a in built.actions] == ["view_request"]

    def test_a_denied_row_offers_the_diagnostic_ticket(self) -> None:
        rows = [_row("approve", "EQ-5.1"), _row("deny", "EQ-4.1")]

        built = multi_card(multi("denied", rows), ("EQ-4.2",))

        assert [r["actions"] for r in built.data["rows"]] == [[], ["open_diagnostic_ticket"]]
        assert built.next_steps == ["EQ-4.2"]

    def test_awaiting_sign_off_is_not_presented_as_final(self) -> None:
        rows = [_row("approve", "EQ-5.1"), _row("deny", "EQ-4.1")]

        built = multi_card(multi("awaiting_signoff", rows), ("EQ-4.2",))

        assert built.type is CardType.MULTI_ITEM_OUTCOME and built.status == "awaiting_signoff"
        assert built.data["review_within"] == "2 working days"
        assert "reviewer" in built.text
        assert built.next_steps == ["EQ-4.2"]

    def test_after_a_reviewer_approves_every_row_follows(self) -> None:
        rows = [_row("approve", "EQ-5.1"), _row("escalate", "EQ-11.2", reasons=("off_catalogue",))]
        made = multi("escalated", rows, reasons=["off_catalogue"])
        made["status"] = "approved"  # a reviewer approved the escalated request

        built = multi_card(made)

        assert [r["outcome"] for r in built.data["rows"]] == ["approve", "approve"]

    def test_an_escalated_row_says_why(self) -> None:
        rows = [_row("approve", "EQ-5.1"), _row("escalate", "EQ-11.2", reasons=("off_catalogue",))]

        built = multi_card(multi("escalated", rows, reasons=["off_catalogue"]))

        assert built.data["rows"][1]["reasons"] == ["off_catalogue"]

    def test_a_decision_without_rows_keeps_the_status_card(self) -> None:
        """Decisions stored before per-item outcomes existed."""
        made = multi("approved", [])

        assert multi_card(made).type is CardType.APPROVED

    def test_a_single_item_keeps_the_status_card(self) -> None:
        made = detail("approved", lines=[_row("approve", "EQ-3.1")])

        assert multi_card(made).type is CardType.APPROVED

    def test_private_and_manipulation_cases_still_win(self) -> None:
        rows = [_row("escalate", "EQ-9.1"), _row("escalate", "EQ-9.1")]
        private = multi("escalated", rows)
        private["request_type"] = "sensitive"
        exception = multi("escalated", rows)
        exception["request_type"] = "suspected_manipulation"

        assert multi_card(private).type is CardType.PRIVATE_HANDOFF
        assert multi_card(private).data == {}
        assert multi_card(exception).type is CardType.CANT_DO_THAT_HERE


class TestCardIds:
    """Brief, cards: an action names its card, and the API checks the card is still current.

    ``card_id`` fingerprints what the card says about its request: its type, and whether
    and how it is decided. A newer card for the same request has another ID. Adding the
    field keeps the schema at version "1" (removing or renaming one would bump it).
    """

    def test_every_card_has_one_and_the_schema_stays_at_1(self) -> None:
        reply = card_for_reply(Reply(CardType.POLICY_ANSWER, Outcome.ANSWER, "Text."), PHOENIX)
        request = card_for_request(detail("approved"), (), PHOENIX, review_within="x")

        assert reply.card_id and request.card_id and reply.card_id != request.card_id
        assert CARD_SCHEMA_VERSION == "1"

    def test_it_is_the_same_for_the_same_state(self) -> None:
        first = card_for_request(detail("approved"), (), PHOENIX, review_within="x")
        again = card_for_request(detail("approved"), (), PHOENIX, review_within="x")

        assert first.card_id == again.card_id

    def test_received_and_checking_policy_are_one_card(self) -> None:
        received = card_for_request(detail("received"), (), PHOENIX, review_within="x")
        checking = card_for_request(detail("checking_policy"), (), PHOENIX, review_within="x")
        reply = card_for_reply(
            Reply(
                CardType.REQUEST_RECEIVED,
                Outcome.CLARIFY,
                "Request REQ-000007 received.",
                data={"request_number": "REQ-000007", "status": "received"},
                request_number="REQ-000007",
            ),
            PHOENIX,
        )

        assert received.card_id == checking.card_id == reply.card_id

    @pytest.mark.parametrize("later", ["approved", "denied", "awaiting_signoff", "escalated"])
    def test_a_decision_makes_a_new_card(self, later: str) -> None:
        received = card_for_request(detail("received"), (), PHOENIX, review_within="x")
        decided = card_for_request(detail(later), (), PHOENIX, review_within="x")

        assert received.card_id != decided.card_id

    def test_a_multi_item_card_changes_when_the_sign_off_lands(self) -> None:
        rows = [_row("approve", "EQ-5.1"), _row("deny", "EQ-4.1")]

        waiting = multi_card(multi("awaiting_signoff", rows))
        denied = multi_card(multi("denied", rows))

        assert waiting.type is denied.type and waiting.card_id != denied.card_id

    def test_a_payload_without_one_gets_one_when_read(self) -> None:
        card = Card.model_validate({"type": "something_went_wrong", "text": "Not now."})

        assert card.card_id


class TestDiagnosticTicketCard:
    def test_a_ticket_is_shown_as_a_ticket_not_a_request(self) -> None:
        ticket = {
            **detail("received"),
            "request_number": "REQ-000009",
            "kind": "diagnostic",
            "request_type": "fault_report",
            "lines": [],
            "asset_tag": "KA-0003",
        }

        built = card_for_request(ticket, (), PHOENIX, review_within="x")

        assert built.type is CardType.DIAGNOSTIC_TICKET
        assert built.request_number == "REQ-000009" and built.data["asset_tag"] == "KA-0003"
        assert [a.id for a in built.actions] == ["view_ticket"]
        assert built.trace_url is None
