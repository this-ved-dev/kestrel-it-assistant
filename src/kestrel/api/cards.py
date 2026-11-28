"""The versioned card schema (brief, Cards; ADR 0022).

Every card the API returns has ``card_schema_version``. A card is a type from
``CardType``, its text, the clauses and next steps behind it, structured data, the
actions the brief lists for it, and, for a decided request, a Phoenix trace link.

- A private case never has a trace link, actions or anything the employee wrote.
- A manipulation case is shown as "Can't do that here" whatever its status.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kestrel.domain.models import CardType
from kestrel.orchestration.conversation_graph import Reply
from kestrel.orchestration.pipelines.guarded_handoff import MANIPULATION_TEXT, SENSITIVE_TEXT
from kestrel.telemetry.setup import phoenix_trace_url

CARD_SCHEMA_VERSION = "1"
_VIEW = ("view_request", "View request")
_TICKET = ("open_diagnostic_ticket", "Open a diagnostic ticket")
ACTIONS: Mapping[CardType, tuple[tuple[str, str], ...]] = {
    CardType.CONFIRM_REQUEST: (("submit", "Submit"), ("edit", "Edit"), ("cancel", "Cancel")),
    CardType.CLARIFICATION: (("cancel", "Cancel"),),  # its reply chips are data (sent as turns)
    CardType.REQUEST_RECEIVED: (_VIEW,),
    CardType.APPROVED: (_VIEW,),
    CardType.DENIED: (_TICKET, _VIEW),
    CardType.AWAITING_SIGNOFF: (_TICKET, _VIEW),
    CardType.ESCALATED: (_VIEW,),
    CardType.CANT_DO_THAT_HERE: (_VIEW,),
    CardType.REQUEST_STATUS: (_VIEW,),
    CardType.DIAGNOSTIC_TICKET: (("view_ticket", "View"),),
    CardType.SOMETHING_WENT_WRONG: (("try_again", "Try again"),),
}
_BY_STATUS = {
    "received": CardType.REQUEST_RECEIVED,
    "checking_policy": CardType.REQUEST_RECEIVED,
    "approved": CardType.APPROVED,
    "denied": CardType.DENIED,
    "awaiting_signoff": CardType.AWAITING_SIGNOFF,
    "escalated": CardType.ESCALATED,
}
RECEIVED_TEXT = "Your request is being checked against the policy."


class CardAction(BaseModel):
    """A button on a card."""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str


class Card(BaseModel):
    """One employee card."""

    model_config = ConfigDict(extra="forbid")

    card_schema_version: str = CARD_SCHEMA_VERSION
    type: CardType
    text: str
    clauses: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    request_number: str | None = None
    status: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    actions: list[CardAction] = Field(default_factory=list)
    trace_url: str | None = None


def _actions(card: CardType) -> list[CardAction]:
    return [CardAction(id=i, label=label) for i, label in ACTIONS.get(card, ())]


def card_for_reply(reply: Reply, phoenix_url: str) -> Card:
    """The card for a conversation reply (no trace link: the run isn't a decision)."""
    del phoenix_url  # reply cards link no trace; kept for one signature for both builders
    return Card(
        type=reply.card,
        text=reply.text,
        clauses=list(reply.clauses),
        next_steps=list(reply.next_steps),
        request_number=reply.request_number,
        status=reply.data.get("status") if reply.card is CardType.REQUEST_RECEIVED else None,
        data=dict(reply.data),
        actions=_actions(reply.card),
    )


def card_for_request(
    detail: Mapping[str, Any],
    next_steps: Sequence[str],
    phoenix_url: str,
    *,
    review_within: str,
) -> Card:
    """The card for one of the employee's requests, from ``get_my_request``'s detail.

    ``next_steps`` come from the decision run (the request record keeps only clauses).
    """
    status = str(detail["status"])
    request_type = str(detail["request_type"])
    decision = detail.get("decision") or None
    number = str(detail["request_number"])
    if request_type == "sensitive":
        return Card(
            type=CardType.PRIVATE_HANDOFF,
            text=SENSITIVE_TEXT,
            clauses=list(decision["clauses"]) if decision else [],
            request_number=number,
            status=status,
        )
    card = _BY_STATUS[status]
    text = decision["explanation"] if decision else RECEIVED_TEXT
    if request_type == "suspected_manipulation":
        card, text = CardType.CANT_DO_THAT_HERE, MANIPULATION_TEXT
    data: dict[str, Any] = {"summary": detail.get("summary"), "status": status}
    trace_url = None
    if decision and decision.get("trace_id"):
        data["trace_id"] = decision["trace_id"]
        trace_url = phoenix_trace_url(decision["trace_id"], base_url=phoenix_url)
    if card is CardType.AWAITING_SIGNOFF:
        data["review_within"] = review_within
    return Card(
        type=card,
        text=text,
        clauses=list(decision["clauses"]) if decision else [],
        next_steps=list(next_steps) if card in (CardType.DENIED, CardType.AWAITING_SIGNOFF) else [],
        request_number=number,
        status=status,
        data=data,
        actions=_actions(card),
        trace_url=trace_url,
    )
