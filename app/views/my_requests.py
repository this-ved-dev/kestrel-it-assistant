"""My requests: the signed-in employee's requests, newest first, each with its card (M6).

- The list comes from ``GET /v1/conversations/{id}/requests``: the API resolves whose
  requests they are from the conversation, so the page never sends an employee ID.
- Each request is shown with its current card (:func:`app.components.cards.render_card`),
  so a private one shows only neutral text.
- **Show steps** opens the request's Activity (``GET .../requests/{number}/activity``,
  ADR 0037): its decision run and any review. A private request shows only "Handed off
  privately".
- View request fetches that request's card again. The list is fetched on every run, so a
  decision that landed meanwhile shows up too.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Any

import streamlit as st

from app import session
from app.api_client import ApiError, ApiUnavailableError
from app.components.activity import UNAVAILABLE, render_activity
from app.components.cards import CardView, render_card

FLASH_KEY = "my_requests.flash"
UNREACHABLE = "The assistant can't be reached right now. Please try again in a moment."
EXPIRED = "This session has ended. Sign out and sign in again to see your requests."
EMPTY = (
    "You have no requests yet. Ask for equipment on the Assistant page, or use the Request form."
)
KINDS = {"equipment": "Equipment request", "diagnostic": "Diagnostic ticket"}

employee, conversation = session.require_signed_in()


def flash(level: str, text: str) -> None:
    """A message shown once, on the next run."""
    st.session_state[FLASH_KEY] = (level, text)


def on_action(number: str, shown: Mapping[str, Any], action: str, values: dict[str, Any]) -> None:
    """View request: fetch the request's card now (always allowed, never used up)."""
    if action != "view_request":
        return
    try:
        card = session.api().request(conversation, number)
    except ApiUnavailableError:
        flash("error", UNREACHABLE)
        return
    except ApiError as exc:
        flash("error", f"That request couldn't be fetched ({exc.status}).")
        return
    flash("info", "Updated." if card != shown else "No change yet.")


st.title("My requests")
try:
    requests = session.api().my_requests(conversation)
except ApiUnavailableError:
    st.error(UNREACHABLE)
    st.stop()
except ApiError as exc:
    st.error(EXPIRED if exc.status == 404 else f"Your requests couldn't be loaded ({exc.status}).")
    st.stop()

st.button("Refresh", key="my_requests.refresh", icon=":material/refresh:")
message = st.session_state.pop(FLASH_KEY, None)
if message:
    level, text = message
    {"error": st.error, "warning": st.warning}.get(level, st.info)(text)

if not requests:
    st.info(EMPTY)
    st.stop()


def steps(number: str) -> None:
    """The request's Activity, under its card."""
    try:
        runs = session.api().request_activity(conversation, number)
    except (ApiError, ApiUnavailableError):
        st.caption(UNAVAILABLE)
        return
    render_activity(runs)


sections, items = session.policy_sections(), session.item_names()
for row in requests:
    number = str(row.get("request_number", ""))
    kind = KINDS.get(str(row.get("kind", "")), "Request")
    submitted = str(row.get("created_at") or "")[:10]
    st.text(f"{number}: {kind}, submitted {submitted}" if submitted else f"{number}: {kind}")
    card = row.get("card") or {}
    render_card(
        card,
        CardView(
            key=f"my_requests:{number}",
            sections=sections,
            policy_page=session.POLICY_PAGE,
            items=items,
            on_action=partial(on_action, number, card),
            handles=frozenset({"view_request"}),
        ),
    )
    if number and st.toggle("Show steps", key=f"steps:my_requests:{number}"):
        steps(number)
