"""The versioned card schema (brief, Cards; ADR 0022).

Every card the API returns has ``card_schema_version``. A card is a type from
``CardType``, its text, the clauses and next steps behind it, structured data, the
actions the brief lists for it, and, for a decided request, a Phoenix trace link.

- A private case never has a trace link, actions or anything the employee wrote.
- A manipulation case is shown as "Can't do that here" whatever its status.
- A diagnostic ticket is shown as a Diagnostic ticket card, never as a request.
- **Every card has a ``card_id``**, a fingerprint of what it says about its request: its
  type, and whether and how it's decided (received and checking policy are one state).
  A card action names it, and the API refuses an action from a card that a newer one has
  replaced (``POST .../actions``). A card about no request is fingerprinted by its type
  and text. Adding the field kept the schema at version "1".
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kestrel.domain.models import CardType, Outcome
from kestrel.domain.requests import DecisionRecord, LineDecision, RequestStatus, row_outcomes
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
    CardType.MULTI_ITEM_OUTCOME: (_VIEW,),  # each row carries its own actions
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
MULTI_ITEM_TEXT = {
    "approved": "Here's the outcome for each item.",
    "denied": "Here's the outcome for each item.",
    "awaiting_signoff": (
        "Here's the proposed outcome for each item. A reviewer will confirm it before it's final."
    ),
    "escalated": "A reviewer will look at this request; here's where each item stands.",
}
_ROW_ACTIONS = {Outcome.DENY: [_TICKET[0]]}
_UNDECIDED = frozenset({"", "received", "checking_policy"})
TICKET_TEXT = (
    "A diagnostic ticket is open for this device. IT will check it and get in touch. If "
    "they confirm a hardware fault, it qualifies for early replacement."
)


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
    card_id: str = ""

    @model_validator(mode="after")
    def _fingerprint(self) -> Card:
        if not self.card_id:
            self.card_id = card_id_for(self)
        return self


def card_id_for(card: Card) -> str:
    """The card's fingerprint (see the module docstring): equal for the same state."""
    if card.request_number:
        state = "" if (card.status or "") in _UNDECIDED else str(card.status)
        basis: tuple[str, ...] = ("request", card.type.value, card.request_number, state)
    else:
        basis = ("reply", card.type.value, card.text)
    return "card-" + hashlib.sha256("\x1f".join(basis).encode()).hexdigest()[:24]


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
    item_names: Mapping[str, str] | None = None,
) -> Card:
    """The card for one of the employee's requests, from ``get_my_request``'s detail.

    ``next_steps`` come from the decision run (the request record keeps only clauses). A
    decided request with more than one line, whose decision has a row per line, gets the
    Multi-item outcome card; ``item_names`` names its rows.
    """
    status = str(detail["status"])
    request_type = str(detail["request_type"])
    decision = detail.get("decision") or None
    number = str(detail["request_number"])
    if detail.get("kind") == "diagnostic":
        return Card(
            type=CardType.DIAGNOSTIC_TICKET,
            text=TICKET_TEXT,
            request_number=number,
            status=status,
            data={"asset_tag": detail.get("asset_tag"), "summary": detail.get("summary")},
            actions=_actions(CardType.DIAGNOSTIC_TICKET),
        )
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
    data: dict[str, Any] = {"summary": detail.get("summary"), "status": status}
    rows = _rows(detail, decision, item_names or {})
    if request_type == "suspected_manipulation":
        card, text = CardType.CANT_DO_THAT_HERE, MANIPULATION_TEXT
    elif rows and status in MULTI_ITEM_TEXT:
        card, text = CardType.MULTI_ITEM_OUTCOME, f"{MULTI_ITEM_TEXT[status]} {text}"
        data["rows"] = rows
    trace_url = None
    if decision and decision.get("trace_id"):
        data["trace_id"] = decision["trace_id"]
        trace_url = phoenix_trace_url(decision["trace_id"], base_url=phoenix_url)
    waiting = card is CardType.AWAITING_SIGNOFF or (
        card is CardType.MULTI_ITEM_OUTCOME and status == "awaiting_signoff"
    )
    if waiting:
        data["review_within"] = review_within
    denied = status in ("denied", "awaiting_signoff") and card is not CardType.CANT_DO_THAT_HERE
    return Card(
        type=card,
        text=text,
        clauses=list(decision["clauses"]) if decision else [],
        next_steps=list(next_steps) if denied else [],
        request_number=number,
        status=status,
        data=data,
        actions=_actions(card),
        trace_url=trace_url,
    )


def _rows(
    detail: Mapping[str, Any], decision: Mapping[str, Any] | None, names: Mapping[str, str]
) -> list[dict[str, Any]]:
    """The Multi-item outcome rows, or none (one line, or a decision without rows)."""
    lines = list(detail.get("lines") or [])
    stored = list((decision or {}).get("lines") or [])
    if decision is None or len(lines) < 2 or len(stored) != len(lines):
        return []
    record = DecisionRecord(
        Outcome(decision["outcome"]),
        RequestStatus(decision["status"]),
        (), (), "", "", None, "",
        lines=tuple(LineDecision(Outcome(row["outcome"]), ()) for row in stored),
    )  # fmt: skip
    outcomes = row_outcomes(record, RequestStatus(detail["status"]))
    return [
        {
            "item_id": line["item_id"],
            "name": names.get(line["item_id"] or "") or line["description"] or "Item",
            "quantity": line["quantity"],
            "description": line["description"],
            "outcome": outcome.value,
            "clauses": list(row["clauses"]),
            "reasons": list(row["reasons"]),
            "actions": list(_ROW_ACTIONS.get(outcome, [])),
        }
        for line, row, outcome in zip(lines, stored, outcomes, strict=True)
    ]
