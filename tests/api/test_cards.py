"""The versioned card schema (brief, Cards): what each card shows and which actions it offers."""

from __future__ import annotations

from typing import Any

import pytest

from kestrel.api.cards import CARD_SCHEMA_VERSION, card_for_reply, card_for_request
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
        "decision": made,
    }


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
