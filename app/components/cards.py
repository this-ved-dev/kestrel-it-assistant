"""Render the Conversation API's cards with native Streamlit elements (brief, Cards in the chat).

Rules this module keeps, whatever the payload says:

- **Text from the payload is plain text.** The explanation, the clarifying question, the
  employee's justification, item descriptions and next steps go through ``st.text``, which
  parses no Markdown or HTML, so nothing in them renders as a link, a heading or markup.
  Headers, status labels, captions and button labels are this module's own constants.
- **Citation chips are built from section IDs.** A chip links to the Policy page
  (``?section=EQ-4.1``) only when the ID is a section of the current corpus, and its
  label is the corpus's title, never the payload's.
- **A private case shows its neutral text and nothing else**: no trace link, clauses,
  data or actions, even if a payload carried them.
- **A trace link must point at our Phoenix** (``<phoenix>/redirects/traces/<32 hex>``).
- **Status is a text label and an icon**, never colour alone.
- **A button hands its action to the page**, with a Multi-item row's index for that row's
  own action; the page sends request actions to the API, which checks them.
- **The schema version is checked first.** A card from another ``card_schema_version``
  is shown as plain text with a note, and offers no actions.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import streamlit as st
from pydantic import ValidationError

from kestrel.api.cards import CARD_SCHEMA_VERSION, Card
from kestrel.domain.models import CardType

OnAction = Callable[[str, dict[str, Any]], None]
NEXT_SLICE = "Coming in the next slice."
STALE_TEXT = "This card is out of date. The newest card below shows the current state."
NEWER_SCHEMA = "This card needs a newer version of the app. Here is its text."
_TRACE = re.compile(r"/redirects/traces/[0-9a-f]{32}$")

TITLES: Mapping[CardType, str] = {
    CardType.POLICY_ANSWER: "Policy answer",
    CardType.MY_ENTITLEMENT: "My entitlement",
    CardType.MY_EQUIPMENT: "My equipment",
    CardType.CLARIFICATION: "Clarification",
    CardType.CONFIRM_REQUEST: "Confirm request",
    CardType.REQUEST_RECEIVED: "Request received",
    CardType.APPROVED: "Approved",
    CardType.DENIED: "Denied",
    CardType.AWAITING_SIGNOFF: "Awaiting sign-off",
    CardType.ESCALATED: "Escalated",
    CardType.MULTI_ITEM_OUTCOME: "Multi-item outcome",
    CardType.PRIVATE_HANDOFF: "Private hand-off",
    CardType.CANT_DO_THAT_HERE: "Can't do that here",
    CardType.REQUEST_STATUS: "Request status",
    CardType.DIAGNOSTIC_TICKET: "Diagnostic ticket",
    CardType.SOMETHING_WENT_WRONG: "Something went wrong",
}

Colour = Literal["red", "orange", "blue", "green", "violet", "gray"]
Badge = tuple[str, str, Colour]  # label, Material icon, colour (the label carries the meaning)
STATUS_BADGES: Mapping[str, Badge] = {
    "received": ("Received", ":material/inbox:", "gray"),
    "checking_policy": ("Checking policy", ":material/policy:", "blue"),
    "approved": ("Approved", ":material/check_circle:", "green"),
    "denied": ("Denied", ":material/cancel:", "red"),
    "awaiting_signoff": ("Awaiting sign-off", ":material/hourglass_top:", "orange"),
    "escalated": ("With a reviewer", ":material/support_agent:", "violet"),
}
KIND_BADGES: Mapping[CardType, Badge] = {
    CardType.POLICY_ANSWER: ("Answer", ":material/menu_book:", "blue"),
    CardType.MY_ENTITLEMENT: ("Entitlement", ":material/inventory_2:", "blue"),
    CardType.MY_EQUIPMENT: ("Equipment", ":material/devices:", "blue"),
    CardType.CLARIFICATION: ("Question", ":material/help:", "blue"),
    CardType.CONFIRM_REQUEST: ("Not submitted yet", ":material/edit_note:", "gray"),
    CardType.PRIVATE_HANDOFF: ("Private", ":material/lock:", "gray"),
    CardType.CANT_DO_THAT_HERE: ("With a reviewer", ":material/support_agent:", "violet"),
    CardType.REQUEST_STATUS: ("Status", ":material/list:", "blue"),
    CardType.DIAGNOSTIC_TICKET: ("Ticket", ":material/build:", "blue"),
    CardType.SOMETHING_WENT_WRONG: ("Not done", ":material/error:", "red"),
}
NO_ANSWER: Badge = ("No answer in policy", ":material/help:", "gray")
ROW_BADGES: Mapping[str, Badge] = {
    "approve": ("Approved", ":material/check_circle:", "green"),
    "deny": ("Denied", ":material/cancel:", "red"),
    "escalate": ("With a reviewer", ":material/support_agent:", "violet"),
}
PROPOSED_DENIAL: Badge = ("Proposed denial", ":material/hourglass_top:", "orange")
_BY_STATUS = {
    CardType.REQUEST_RECEIVED,
    CardType.APPROVED,
    CardType.DENIED,
    CardType.AWAITING_SIGNOFF,
    CardType.ESCALATED,
    CardType.MULTI_ITEM_OUTCOME,
}

# The action IDs the brief lists, with this UI's labels (a payload's labels aren't shown).
ACTION_LABELS: Mapping[str, str] = {
    "submit": "Submit",
    "edit": "Edit",
    "cancel": "Cancel",
    "view_request": "View request",
    "open_diagnostic_ticket": "Open a diagnostic ticket",
    "view_ticket": "View",
    "try_again": "Try again",
}
HANDLED = frozenset(ACTION_LABELS) | {"reply"}  # every action the API's cards offer
DELIVERY = {"office": "Office", "home": "Home"}
PROGRESS = (("received", "Received"), ("checking_policy", "Checking policy"), ("", "Decided"))


@dataclass(frozen=True)
class CardView:
    """How to render one card in this place.

    Attributes:
        key: Unique per card shown; widget keys derive from it.
        sections: Section ID to title for the current corpus (citation chips).
        phoenix_url: Our Phoenix; only trace links under it are shown.
        policy_page: The Policy page (a path or ``st.Page``) citation chips open.
        items: Catalogue item names by ID.
        current: False for a card a newer one replaced: it says so, and its buttons are off.
        used: True once the card's decisive action was taken (submitted, cancelled).
        pressed: Keys of the buttons already used on this card (each works once).
        on_action: Called with the action ID and any values the card collected.
        handles: The actions ``on_action`` can carry out; others are shown disabled.
    """

    key: str
    sections: Mapping[str, str]
    phoenix_url: str
    policy_page: Any
    items: Mapping[str, str] = field(default_factory=dict)
    current: bool = True
    used: bool = False
    pressed: frozenset[str] = frozenset()
    on_action: OnAction | None = None
    handles: frozenset[str] = HANDLED


def parse(payload: Mapping[str, Any]) -> Card | None:
    """The card, if it's of the schema version this UI renders; otherwise None."""
    if payload.get("card_schema_version") != CARD_SCHEMA_VERSION:
        return None
    try:
        return Card.model_validate(dict(payload))
    except ValidationError:
        return None


def render_card(payload: Mapping[str, Any], view: CardView) -> None:
    """Render one card in a bordered container."""
    card = parse(payload)
    with st.container(border=True):
        if card is None:
            st.warning(NEWER_SCHEMA)
            st.text(str(payload.get("text", "")))
            return
        st.subheader(TITLES[card.type])
        _badge(_card_badge(card))
        if not view.current:
            st.caption(STALE_TEXT)
        if card.type is CardType.PRIVATE_HANDOFF:
            st.text(card.text)
            return
        _BODIES.get(card.type, _plain)(card, view)
        _citations(card.clauses, view)
        for step in card.next_steps:
            st.text(f"Next step: {step}")
        _trace_link(card, view)
        _actions(card, view)


# --- the parts ---------------------------------------------------------------------------


def _badge(badge: Badge) -> None:
    label, icon, color = badge
    st.badge(label, icon=icon, color=color)


def _card_badge(card: Card) -> Badge:
    if card.type is CardType.POLICY_ANSWER and card.data.get("answered") is False:
        return NO_ANSWER
    if card.type in _BY_STATUS:
        by_status = STATUS_BADGES.get(card.status or "") or STATUS_BADGES.get(card.type.value)
        return by_status or STATUS_BADGES["received"]
    return KIND_BADGES[card.type]


def _citations(codes: Sequence[str], view: CardView) -> None:
    """Chips for the cited sections: links for sections that exist, plain text otherwise."""
    for code in dict.fromkeys(codes):
        title = view.sections.get(code)
        if title is None:
            st.text(f"Cited: {code}")
            continue
        st.page_link(
            view.policy_page,
            label=f"{code} {title}",
            icon=":material/menu_book:",
            query_params={"section": code},
        )


def _trace_link(card: Card, view: CardView) -> None:
    url = card.trace_url
    base = view.phoenix_url.rstrip("/")
    if not url or not url.startswith(base) or not _TRACE.fullmatch(url[len(base) :]):
        return
    st.link_button("Open the trace in Phoenix", url, icon=":material/timeline:")


def _actions(card: Card, view: CardView) -> None:
    known = [a.id for a in card.actions if a.id in ACTION_LABELS]
    if not known:
        return
    for column, action in zip(st.columns(len(known)), known, strict=True):
        with column:
            read = ("delivery",) if action == "submit" else ()
            _button(view, action, ACTION_LABELS[action], key=f"{view.key}:{action}", read=read)


def _button(
    view: CardView,
    action: str,
    label: str,
    *,
    key: str,
    values: Mapping[str, Any] | None = None,
    read: Sequence[str] = (),
) -> None:
    supported = view.on_action is not None and action in view.handles
    st.button(
        label,
        key=key,
        disabled=_off(view, key) or not supported,
        help=None if supported else NEXT_SLICE,
        on_click=_press,
        args=(view, action, key, dict(values or {}), tuple(read)),
    )


def _off(view: CardView, key: str) -> bool:
    return not view.current or view.used or key in view.pressed


def _press(
    view: CardView, action: str, key: str, values: dict[str, Any], read: tuple[str, ...]
) -> None:
    """A button's callback: collect the card's inputs and hand the action to the page."""
    if view.on_action is None or _off(view, key):
        return  # a replayed or stale press does nothing
    collected = {name: st.session_state.get(f"{view.key}:{name}") for name in read}
    view.on_action(action, {**values, **collected, "button": key})


# --- bodies by card type -----------------------------------------------------------------


def _plain(card: Card, view: CardView) -> None:
    st.text(card.text)
    if card.request_number:
        st.text(f"Request number: {card.request_number}")


def _policy_answer(card: Card, view: CardView) -> None:
    st.text(card.text)
    if card.data.get("answered") is False:
        st.caption("The policy doesn't answer this. IT can help, or try asking another way.")


def _entitlement(card: Card, view: CardView) -> None:
    st.text(card.text)
    for row in _rows(card.data.get("lines")):
        category = str(row.get("category", "")).replace("_", " ")
        held, maximum = row.get("held", 0), row.get("maximum", 0)
        line = f"{category}: up to {maximum}, you hold {held}"
        if "remaining" in row:
            line += f", {row['remaining']} left"
        st.text(line)


def _equipment(card: Card, view: CardView) -> None:
    st.text(card.text)
    for asset in _rows(card.data.get("assets")):
        st.text(f"{asset.get('model', 'Item')} ({asset.get('asset_tag', '')})")
    st.caption("Consumables such as mice, keyboards and headsets aren't tracked.")


def _clarification(card: Card, view: CardView) -> None:
    st.text(card.text)
    chips = [str(c) for c in card.data.get("chips") or []]
    if chips:
        for column, (i, chip) in zip(st.columns(len(chips)), enumerate(chips), strict=True):
            with column:
                key = f"{view.key}:chip:{i}"
                _button(view, "reply", _label(chip), key=key, values={"text": chip})
    items = {str(r.get("item_id")): str(r.get("name")) for r in _rows(card.data.get("items"))}
    if items:
        st.selectbox(
            "Or pick an item",
            options=list(items),
            format_func=lambda item_id: items.get(item_id, item_id),
            index=None,
            key=f"{view.key}:item",
            disabled=_off(view, f"{view.key}:pick"),
        )
        _button(
            view,
            "reply",
            "Send",
            key=f"{view.key}:pick",
            values={"items": items},
            read=("item",),
        )
    st.caption("You can also type your answer below.")


def _confirm(card: Card, view: CardView) -> None:
    st.text(card.text)
    for line in _rows(card.data.get("lines")):
        item_id = line.get("item_id")
        description = str(line.get("description") or "")
        name = view.items.get(item_id or "") or description or "Item"
        shown = f"{line.get('quantity', 1)} x {name}" + (f" ({item_id})" if item_id else "")
        if line.get("replacement"):
            shown += ", replacing one you have"
        st.text(shown)
        if description and description != name:
            st.text(f"Details: {description}")
    justification = card.data.get("justification")
    st.text(f"Justification: {justification}" if justification else "Justification: none given")
    delivery = card.data.get("delivery")
    if delivery in DELIVERY:
        st.text(f"Delivery: {DELIVERY[delivery]}")
    else:
        st.radio(
            "Delivery location",
            options=list(DELIVERY),
            format_func=lambda value: DELIVERY[value],
            index=None,
            horizontal=True,
            key=f"{view.key}:delivery",
            disabled=not view.current or view.used,
        )
    missing = [m for m in card.data.get("missing_fields") or [] if m != "delivery"]
    if missing:
        st.text("Still missing: " + ", ".join(str(m) for m in missing))
    st.caption("Nothing is created until you press Submit.")


def _received(card: Card, view: CardView) -> None:
    st.text(card.text)
    if card.request_number:
        st.text(f"Request number: {card.request_number}")
    status = card.status or "received"
    reached = [code for code, _ in PROGRESS].index(status) if status in dict(PROGRESS) else 0
    steps = [
        f"{label} {'✓' if i < reached else '…' if i == reached else '○'}"
        for i, (_, label) in enumerate(PROGRESS)
    ]
    st.text("Progress: " + " → ".join(steps))
    st.caption("Most decisions take under a minute. This page checks for it.")


def _decision(card: Card, view: CardView) -> None:
    _plain(card, view)
    summary = card.data.get("summary")
    if summary:
        st.text(f"Request: {summary}")
    within = card.data.get("review_within")
    if card.type is CardType.AWAITING_SIGNOFF or card.status == "awaiting_signoff":
        st.caption("This isn't final: a reviewer will confirm it first.")
    if within:
        st.text(f"A reviewer will look at it within {within}.")


def _multi_item(card: Card, view: CardView) -> None:
    _decision(card, view)
    proposed = card.status == "awaiting_signoff"
    for i, row in enumerate(_rows(card.data.get("rows"))):
        with st.container(border=True):
            st.text(f"{row.get('quantity', 1)} x {row.get('name') or 'Item'}")
            outcome = str(row.get("outcome", ""))
            badge = PROPOSED_DENIAL if proposed and outcome == "deny" else ROW_BADGES.get(outcome)
            _badge(badge or ("Pending", ":material/schedule:", "gray"))
            _citations([str(c) for c in row.get("clauses") or []], view)
            for action in row.get("actions") or []:
                if action in ACTION_LABELS:
                    key = f"{view.key}:row:{i}:{action}"
                    _button(view, str(action), ACTION_LABELS[action], key=key, values={"row": i})


def _ticket(card: Card, view: CardView) -> None:
    st.text(card.text)
    if card.request_number:
        st.text(f"Ticket number: {card.request_number}")
    asset = card.data.get("asset_tag")
    if asset:
        st.text(f"Device: {asset}")


def _status(card: Card, view: CardView) -> None:
    st.text(card.text)
    for request in _rows(card.data.get("requests")):
        status = str(request.get("status", ""))
        label = STATUS_BADGES.get(status, (status.replace("_", " "), "", ""))[0]
        st.text(f"{request.get('request_number', '')}: {request.get('summary', '')} ({label})")


def _rows(value: Any) -> list[Mapping[str, Any]]:
    return [row for row in value or [] if isinstance(row, Mapping)]


def _label(text: str) -> str:
    """A button label from data: Streamlit parses labels as Markdown, so escape it."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>~$:])", r"\\\1", text)


_BODIES: Mapping[CardType, Callable[[Card, CardView], None]] = {
    CardType.POLICY_ANSWER: _policy_answer,
    CardType.MY_ENTITLEMENT: _entitlement,
    CardType.MY_EQUIPMENT: _equipment,
    CardType.CLARIFICATION: _clarification,
    CardType.CONFIRM_REQUEST: _confirm,
    CardType.REQUEST_RECEIVED: _received,
    CardType.APPROVED: _decision,
    CardType.DENIED: _decision,
    CardType.AWAITING_SIGNOFF: _decision,
    CardType.ESCALATED: _decision,
    CardType.CANT_DO_THAT_HERE: _decision,
    CardType.MULTI_ITEM_OUTCOME: _multi_item,
    CardType.REQUEST_STATUS: _status,
    CardType.DIAGNOSTIC_TICKET: _ticket,
}
