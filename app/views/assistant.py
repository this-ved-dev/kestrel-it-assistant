"""The Assistant page: the chat, its cards and their actions (brief 4.1.1; ADR 0029).

- A turn goes to the API with a fresh ``turn_id``. Try again resends the same ID, which
  the API makes safe.
- Confirm, then Submit: nothing is created until Submit, and the Request received card
  shows the request number straight away.
- **Each button works once.** A used card's buttons are disabled, and a replayed press
  does nothing. A card a newer one replaced says "This card is out of date". A 409 from
  the API (nothing left to submit) is treated the same way.
- **Request actions are checked by the API** (``ApiClient.act``): View request, Open a
  diagnostic ticket (a Multi-item row sends its row) and View on a ticket send the
  card's ``card_id``. If the API says the card is out of date, its current card is
  added instead and nothing is done. A ticket press keeps its idempotency key, so a
  retry after a failure can't open a second ticket.
- **The decision arrives by polling** (ADR 0029): while a request is received, being
  checked or awaiting sign-off, a fragment fetches its card every 3 seconds for two
  minutes, then every 30 seconds, and a new card type is added to the chat. Polling stops
  after 15 minutes; View request still fetches on demand.
- Each card shown and each action pressed is a span (``ui.card``, ``ui.action``) with
  the card type, action and request number, and never the card's text.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from functools import partial
from typing import Any
from uuid import uuid4

import streamlit as st
from opentelemetry import trace

from app import session
from app.api_client import ApiError, ApiUnavailableError, CardPayload
from app.components.cards import CardView, parse, render_card
from kestrel.telemetry.setup import correlate

POLL_FAST_S, FAST_FOR_S = 3, 120  # most decisions land within seconds
POLL_SLOW_S, POLL_FOR_S = 30, 15 * 60  # then back off, and stop after 15 minutes
PENDING = frozenset({"received", "checking_policy", "awaiting_signoff"})
FLASH_KEY = "assistant.flash"
UNREACHABLE = "The assistant can't be reached right now, so nothing was sent. Please try again."
_tracer = trace.get_tracer("kestrel.ui")

employee, conversation = session.require_signed_in()
history = session.chat()


# --- the chat history ----------------------------------------------------------------------


def flash(level: str, text: str) -> None:
    """A message shown once, under the chat, on the next run."""
    st.session_state[FLASH_KEY] = (level, text)


def entry(entry_id: str) -> dict[str, Any] | None:
    """The chat entry with this ID."""
    return next((e for e in history if e["id"] == entry_id), None)


def add_note(text: str) -> None:
    """A short plain-text reply this page writes itself (no card)."""
    history.append({"id": uuid4().hex, "role": "assistant", "note": text})


def add_card(payload: CardPayload, *, retry: Mapping[str, str] | None = None) -> None:
    """Add a card to the chat, and trace that it was shown (type and number only)."""
    added = {
        "id": uuid4().hex,
        "role": "assistant",
        "card": payload,
        "pressed": [],
        "shown_at": time.monotonic(),
    }
    if retry:
        added["retry"] = dict(retry)
    history.append(added)
    with (
        correlate(conversation_id=conversation),
        _tracer.start_as_current_span("ui.card", attributes=_attributes(payload)),
    ):
        pass


def _attributes(payload: Mapping[str, Any], action: str | None = None) -> dict[str, str]:
    found = {
        "openinference.span.kind": "CHAIN",
        "card.type": str(payload.get("type", "")),
        "card.schema_version": str(payload.get("card_schema_version", "")),
        "request.number": str(payload.get("request_number") or ""),
    }
    if action:
        found["card.action"] = action
    return found


def local_card(text: str, *, actions: tuple[str, ...] = ("try_again",)) -> CardPayload:
    """A Something went wrong card built here, when the API couldn't be reached."""
    labels = {"try_again": "Try again"}
    return {
        "card_schema_version": "1",
        "type": "something_went_wrong",
        "text": text,
        "actions": [{"id": a, "label": labels[a]} for a in actions],
    }


def send(text: str, *, turn_id: str | None = None, show: bool = True) -> None:
    """One turn to the API, and its card into the chat."""
    turn_id = turn_id or uuid4().hex
    if show:
        history.append({"id": uuid4().hex, "role": "user", "text": text})
    retry = {"text": text, "turn_id": turn_id}
    try:
        card = session.api().turn(conversation, text, turn_id=turn_id)
    except ApiUnavailableError:
        card = local_card(UNREACHABLE)
    except ApiError as exc:
        card = local_card(f"That message couldn't be handled ({exc.status}). Please try again.")
    add_card(card, retry=retry)


# --- which cards are current ---------------------------------------------------------------


def current_cards() -> dict[str, bool]:
    """For each card: False once a newer card replaced it."""
    cards = [e for e in history if "card" in e]
    last = cards[-1]["id"] if cards else None
    newest_confirm = next(
        (e["id"] for e in reversed(cards) if e["card"].get("type") == "confirm_request"), None
    )
    newest_for: dict[str, str] = {}
    for e in cards:
        number = e["card"].get("request_number")
        if number:
            newest_for[str(number)] = e["id"]
    current = {}
    for e in cards:
        kind, number = e["card"].get("type"), e["card"].get("request_number")
        if kind == "confirm_request":
            current[e["id"]] = e["id"] == newest_confirm
        elif kind in ("clarification", "something_went_wrong"):
            current[e["id"]] = e["id"] == last
        elif number:
            current[e["id"]] = newest_for[str(number)] == e["id"]
        else:
            current[e["id"]] = True
    return current


# --- actions -------------------------------------------------------------------------------


def on_action(entry_id: str, action: str, values: dict[str, Any]) -> None:
    """A card button. Each works once; a stale or used card's buttons do nothing."""
    pressed = entry(entry_id)
    if pressed is None or pressed.get("retired"):
        return
    card = pressed["card"]
    button = str(values.get("button", action))
    with (
        correlate(conversation_id=conversation),
        _tracer.start_as_current_span("ui.action", attributes=_attributes(card, action)),
    ):
        pressed["pressed"].append(button)
        if action == "submit":
            _submit(pressed, values)
        elif action == "cancel":
            pressed["retired"] = True
            add_note("Cancelled. Nothing was created.")
        elif action == "edit":
            add_note("Tell me what to change, and I'll draft the request again.")
        elif action in ("view_request", "view_ticket"):
            pressed["pressed"].remove(button)  # fetching again is always allowed
            fresh, _ = _act(pressed, action, values, key=uuid4().hex)
            if fresh is not None and not place(fresh):
                flash("info", "No change yet.")
        elif action == "open_diagnostic_ticket":
            _open_ticket(pressed, button, values)
        elif action == "try_again":
            pressed["retired"] = True
            retry = pressed.get("retry") or {}
            if retry:
                send(retry["text"], turn_id=retry["turn_id"], show=False)
        elif action == "reply":
            _reply(pressed, button, values)


def _submit(pressed: dict[str, Any], values: Mapping[str, Any]) -> None:
    card = pressed["card"]
    delivery = values.get("delivery") or (card.get("data") or {}).get("delivery")
    if delivery not in ("office", "home"):
        pressed["pressed"].remove(str(values["button"]))
        flash("error", "Choose a delivery location (office or home) first.")
        return
    try:
        received = session.api().submit(conversation, delivery=delivery)
    except ApiUnavailableError:
        pressed["pressed"].clear()
        flash("error", UNREACHABLE)
        return
    except ApiError as exc:
        pressed["retired"] = True
        if exc.stale:
            flash("warning", "This card is out of date, so nothing was submitted from it.")
        else:
            flash("error", f"The request couldn't be submitted ({exc.status}).")
        return
    pressed["retired"] = True
    add_card(received)


def _act(
    pressed: dict[str, Any], action: str, values: Mapping[str, Any], *, key: str
) -> tuple[CardPayload | None, bool]:
    """A card action, checked by the API: (its card, or None; whether to allow a retry).

    An out-of-date card brings the current one into the chat instead.
    """
    card = pressed["card"]
    row = values.get("row")
    try:
        result = session.api().act(
            conversation,
            card_id=str(card.get("card_id") or ""),
            action_id=action,
            request_number=str(card.get("request_number") or ""),
            idempotency_key=key,
            row=row if isinstance(row, int) else None,
        )
    except ApiUnavailableError:
        flash("error", UNREACHABLE)
        return None, True
    except ApiError as exc:
        if exc.stale and exc.card is not None:
            place(exc.card)
            flash("warning", "This card is out of date, so nothing was done from it.")
            return None, False
        flash("error", f"That couldn't be done ({exc.status}).")
        return None, exc.status >= 500
    return result, False


def _open_ticket(pressed: dict[str, Any], button: str, values: Mapping[str, Any]) -> None:
    """Open a diagnostic ticket. A retry after a failure resends the same key."""
    key = pressed.setdefault("keys", {}).setdefault(button, uuid4().hex)
    ticket, again = _act(pressed, "open_diagnostic_ticket", values, key=key)
    if ticket is None:
        if again:
            pressed["pressed"].remove(button)  # not done: the button works again
        return
    if not any(e.get("card", {}).get("card_id") == ticket.get("card_id") for e in history):
        add_card(ticket)


def _reply(pressed: dict[str, Any], button: str, values: Mapping[str, Any]) -> None:
    text = values.get("text")
    if not text and values.get("item"):
        items = values.get("items") or {}
        text = f"{items.get(values['item'], values['item'])} ({values['item']})"
    if not text:
        pressed["pressed"].remove(button)
        flash("error", "Pick an item first, or type your answer below.")
        return
    send(str(text))


def refresh(number: str) -> bool:
    """Fetch a request's current card. Add it if its type changed; update it otherwise."""
    if not number:
        return False
    try:
        card = session.api().request(conversation, number)
    except (ApiError, ApiUnavailableError):
        return False
    return place(card)


def place(card: CardPayload) -> bool:
    """Show a request's current card: added if its type changed, else updated in place."""
    number = card.get("request_number")
    newest = next(
        (e for e in reversed(history) if "card" in e and e["card"].get("request_number") == number),
        None,
    )
    if not number or newest is None or parse(card) is None:
        return False
    if card.get("type") != newest["card"].get("type"):
        add_card(card)
        return True
    changed = bool(card != newest["card"])
    newest["card"] = card
    return changed


def pending() -> dict[str, float]:
    """Requests whose newest card still waits on a decision, with how long it has (s)."""
    now = time.monotonic()
    newest: dict[str, dict[str, Any]] = {}
    for e in history:
        number = e.get("card", {}).get("request_number")
        if number:
            newest[str(number)] = e
    return {
        number: now - e["shown_at"]
        for number, e in newest.items()
        if e["card"].get("type") not in ("private_handoff", "diagnostic_ticket")
        and e["card"].get("status") in PENDING
        and now - e["shown_at"] < POLL_FOR_S
    }


def watch() -> None:
    """Poll the pending requests; rerun the page when a decision lands."""
    if any([refresh(number) for number in pending()]):
        st.rerun(scope="app")


# --- the page ------------------------------------------------------------------------------

st.title("Assistant")
prompt = st.chat_input("Ask about equipment or the policy, or ask for something")
if prompt:
    send(prompt)
waiting = pending()
if waiting:
    interval = POLL_FAST_S if min(waiting.values()) < FAST_FOR_S else POLL_SLOW_S
    st.fragment(run_every=interval)(watch)()

flags = current_cards()
sections, items, phoenix = session.policy_sections(), session.item_names(), session.settings()
for e in history:
    if e["role"] == "user":
        with st.chat_message("user"):
            st.text(e["text"])
        continue
    with st.chat_message("assistant"):
        if "note" in e:
            st.text(e["note"])
            continue
        render_card(
            e["card"],
            CardView(
                key=e["id"],
                sections=sections,
                phoenix_url=phoenix.phoenix_url,
                policy_page=session.POLICY_PAGE,
                items=items,
                current=flags.get(e["id"], True),
                used=bool(e.get("retired")),
                pressed=frozenset(e["pressed"]),
                on_action=partial(on_action, e["id"]),
            ),
        )

message = st.session_state.pop(FLASH_KEY, None)
if message:
    level, text = message
    {"error": st.error, "warning": st.warning}.get(level, st.info)(text)
