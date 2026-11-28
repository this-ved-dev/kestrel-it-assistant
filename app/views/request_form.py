"""The request form: the form's own Submit is the confirmation (brief, Cards).

- The item picker lists the catalogue items the employee's role bundle includes. The API
  checks every item again against the HR record, so the list here is only a convenience.
- Submit sends the fields to ``POST /v1/conversations/{id}/requests``
  (``ApiClient.submit_form``), never as a chat turn: structured data doesn't go through
  the router and extractor. The API runs the router's rules on the free text first, so a
  private need becomes a private case.
- **Pressing Submit again for the same request creates nothing new.** The idempotency key
  is a fingerprint of the conversation and the form's contents.
- The card the API returns is shown here and added to the chat, where the Assistant page
  polls for the decision. View request on it is checked by the API like any card action.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Literal
from uuid import uuid4

import streamlit as st
from opentelemetry import trace

from app import session
from app.api_client import ApiError, ApiUnavailableError, CardPayload, FormLine
from app.components.cards import CardView, render_card
from kestrel.telemetry.setup import correlate

DELIVERY = {"office": "Office", "home": "Home"}
RESULT_KEY = "form.result"
UNREACHABLE = "The assistant can't be reached right now, so nothing was sent. Please try again."
_tracer = trace.get_tracer("kestrel.ui")

st.title("Request form")
employee, conversation = session.require_signed_in()
items = dict(session.role_items(employee))
if not items:
    st.warning("Your HR record has no role bundle yet, so IT will confirm what you can have.")
    st.stop()


def _text(key: str) -> str | None:
    value = str(st.session_state.get(key) or "").strip()
    return value or None


def fingerprint(*parts: Any) -> str:
    """The form's idempotency key: the same request in this conversation, the same key."""
    raw = json.dumps([conversation, *parts], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def remember(card: CardPayload) -> None:
    """Show the card here, and put it in the chat so the Assistant page polls for it."""
    st.session_state[RESULT_KEY] = (conversation, card)
    history = session.chat()
    if any(e.get("card", {}).get("card_id") == card.get("card_id") for e in history):
        return  # the same request, resent
    history.append(
        {
            "id": uuid4().hex,
            "role": "assistant",
            "card": card,
            "pressed": [],
            "shown_at": time.monotonic(),
        }
    )


def send() -> None:
    """Send the form; show the API's card or say why it wasn't sent."""
    line: FormLine = {
        "item_id": str(st.session_state["form.item"]),
        "quantity": int(st.session_state["form.quantity"]),
        "replacement": bool(st.session_state["form.replacement"]),
        "description": _text("form.description"),
    }
    justification = _text("form.justification")
    delivery: Literal["office", "home"] = (
        "home" if st.session_state.get("form.delivery") == "home" else "office"
    )
    with (
        correlate(conversation_id=conversation),
        _tracer.start_as_current_span(
            "ui.action", attributes={"openinference.span.kind": "CHAIN", "card.action": "submit"}
        ) as span,
    ):
        try:
            card = session.api().submit_form(
                conversation,
                idempotency_key=fingerprint(line, justification, delivery),
                lines=[line],
                justification=justification,
                delivery=delivery,
            )
        except ApiUnavailableError:
            st.error(UNREACHABLE)
            return
        except ApiError as exc:
            st.error(f"The request couldn't be sent ({exc.status}). Check the item and try again.")
            return
        span.set_attribute("card.type", str(card.get("type", "")))
        span.set_attribute("request.number", str(card.get("request_number") or ""))
    remember(card)


def on_action(action: str, values: dict[str, Any]) -> None:
    """View request on the card shown here, checked by the API."""
    card = shown() or {}
    if action != "view_request" or not card.get("request_number"):
        return
    try:
        fresh = session.api().act(
            conversation,
            card_id=str(card.get("card_id", "")),
            action_id=action,
            request_number=str(card["request_number"]),
            idempotency_key=uuid4().hex,
        )
    except ApiError as exc:
        if exc.card is None:
            return
        fresh = exc.card  # out of date: show the current card
    except ApiUnavailableError:
        return
    st.session_state[RESULT_KEY] = (conversation, fresh)


def shown() -> CardPayload | None:
    """The card from this conversation's last submission (none after signing in again)."""
    found = st.session_state.get(RESULT_KEY)
    if isinstance(found, tuple) and found[0] == conversation:
        return dict(found[1])
    return None


with st.form("request_form"):
    st.selectbox(
        "Item",
        options=list(items),
        format_func=lambda item_id: f"{items[item_id]} ({item_id})",
        key="form.item",
    )
    st.number_input("Quantity", min_value=1, max_value=10, value=1, step=1, key="form.quantity")
    st.checkbox("This replaces an item I have", key="form.replacement")
    st.text_input("Details (optional)", max_chars=500, key="form.description")
    st.text_area("Justification", max_chars=500, key="form.justification")
    st.radio(
        "Delivery location",
        options=list(DELIVERY),
        format_func=lambda value: DELIVERY[value],
        horizontal=True,
        key="form.delivery",
    )
    submitted = st.form_submit_button("Submit", type="primary")
st.caption("Submitting the form is the confirmation: the request is created straight away.")
if submitted:
    send()

result = shown()
if result:
    render_card(
        result,
        CardView(
            key=f"form:{result.get('card_id', '')}",
            sections=session.policy_sections(),
            phoenix_url=session.settings().phoenix_url,
            policy_page=session.POLICY_PAGE,
            items=session.item_names(),
            on_action=on_action,
            handles=frozenset({"view_request"}),
        ),
    )
