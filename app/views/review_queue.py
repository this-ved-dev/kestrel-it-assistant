"""The Review queue: reviewer cards and their actions (brief, Reviewer cards; M6).

- **Reviewers only.** :func:`app.session.require_reviewer` checks first, and the API
  decides: a 403 on the reviewer session or the queue stops the page the same way.
- The page opens one reviewer session per signed-in reviewer (the only call that sends
  their employee ID) and lists ``GET /v1/reviewer-sessions/{id}/queue``, fetched on every
  run, so the queue refreshes after each action.
- **Model-written text is plain text.** Work notes, the summary and the employee's details
  go through ``st.text``; headings, labels and captions are this module's own constants.
- **A private case shows only how to contact the employee**: name, office and ID, and the
  neutral private hand-off card. Its summary, notes, equipment and steps are never shown,
  even if a payload carried them.
- **Show steps** opens a case's Activity (``GET .../reviewer-sessions/{id}/requests/
  {number}/activity``, ADR 0037): the decision run that sent it here.
- **The buttons are exactly the item's ``actions``** (what ``POST .../review`` accepts
  now), with this page's labels. The reviewer's own request has none. Every action needs
  a reason, which goes with it to the work notes and the decision ledger.
- **Each button works once.** A pressed item's buttons are disabled and a replayed press
  does nothing. A 409 means the case changed since the queue was shown (another reviewer
  acted): nothing is done, and the page says so.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn

import streamlit as st

from app import session
from app.api_client import ApiError, ApiUnavailableError
from app.components.activity import UNAVAILABLE, render_activity
from app.components.cards import CardView, render_card

SESSION_KEY = "review_queue.session"  # (reviewer's employee ID, reviewer session ID)
USED_KEY = "review_queue.used"  # used_key() of each item already acted on
FLASH_KEY = "review_queue.flash"
NOT_A_REVIEWER = "Only an active reviewer can open this page."
UNREACHABLE = "The review queue can't be reached right now. Please try again in a moment."
STALE = (
    "That case is out of date: it changed since the queue was shown (another reviewer may "
    "have acted), so nothing was done. The queue below is current."
)
REASON_FIRST = "Give a reason first: it's written to the work notes and the decision ledger."
NOTE_MAX = 500  # the API's limit on a review note

KIND_TITLES: Mapping[str, str] = {
    "case_summary": "Case summary",
    "denial_signoff": "Denial sign-off",
    "private_case": "Private case",
}
ACTION_LABELS: Mapping[str, str] = {
    "approve": "Approve",
    "deny": "Deny",
    "sign_off": "Confirm denial",
}
SIGNOFF_LABELS: Mapping[str, str] = {"sign_off": "Confirm denial", "approve": "Overturn"}
OUTCOMES: Mapping[str, str] = {
    "approve": "Approve",
    "deny": "Deny",
    "escalate": "Escalate to a reviewer",
}
STATUS_LABELS: Mapping[str, str] = {
    "approved": "Approved",
    "denied": "Denied",
    "escalated": "With a reviewer",
    "awaiting_signoff": "Awaiting sign-off",
}

reviewer = session.require_reviewer()


# --- the reviewer session -----------------------------------------------------------------


def stop_with(text: str) -> NoReturn:
    """Show the error and stop the page."""
    st.error(text)
    st.stop()


def reviewer_session(*, fresh: bool = False) -> str:
    """This reviewer's session ID, opening one if needed (it sends the employee ID once)."""
    held = st.session_state.get(SESSION_KEY)
    if not fresh and isinstance(held, tuple) and held[0] == reviewer.employee_id:
        return str(held[1])
    st.session_state.pop(SESSION_KEY, None)
    try:
        opened = session.api().start_reviewer_session(reviewer.employee_id)
    except ApiUnavailableError:
        stop_with(UNREACHABLE)
    except ApiError as exc:
        stop_with(NOT_A_REVIEWER if exc.status == 403 else f"No reviewer session ({exc.status}).")
    st.session_state[SESSION_KEY] = (reviewer.employee_id, opened)
    return opened


def load_queue() -> list[dict[str, Any]]:
    """The queue; a lost session (404, the API restarted) is reopened once."""
    for fresh in (False, True):
        try:
            return session.api().review_queue(reviewer_session(fresh=fresh))
        except ApiUnavailableError:
            stop_with(UNREACHABLE)
        except ApiError as exc:
            if exc.status == 403:
                stop_with(NOT_A_REVIEWER)
            if exc.status != 404 or fresh:
                stop_with(f"The review queue couldn't be loaded ({exc.status}).")
    raise AssertionError("unreachable")


# --- actions ------------------------------------------------------------------------------


def used_key(number: str, status: str) -> str:
    """An item as this reviewer saw it: a new status is a new card, with new buttons."""
    return f"{reviewer.employee_id}:{number}:{status}"


def used() -> set[str]:
    """The items this browser session already acted on (see :func:`used_key`)."""
    found = st.session_state.setdefault(USED_KEY, set())
    assert isinstance(found, set)
    return found


def flash(level: str, text: str) -> None:
    """A message shown once, on the next run."""
    st.session_state[FLASH_KEY] = (level, text)


def act(number: str, status: str, action: str) -> None:
    """A review button. Each item's buttons work once; a replayed press does nothing."""
    item_key = used_key(number, status)
    if item_key in used():
        return
    note = str(st.session_state.get(f"queue:{number}:note") or "").strip()
    if not note:
        flash("error", REASON_FIRST)
        return
    used().add(item_key)
    try:
        result = session.api().review(
            reviewer_session(), number, action=action, note=note[:NOTE_MAX]
        )
    except ApiUnavailableError:
        used().discard(item_key)  # nothing reached the API: the reviewer may try again
        flash("error", UNREACHABLE)
        return
    except ApiError as exc:
        if exc.stale:
            flash("warning", STALE)
        else:
            flash("error", f"{number}: the action wasn't accepted ({exc.status}).")
        return
    new_status = str(result.get("status") or "") if isinstance(result, dict) else ""
    label = STATUS_LABELS.get(new_status, new_status.replace("_", " ") or "updated")
    flash("success", f"{number}: done. It's now {label}.")


# --- the cards ----------------------------------------------------------------------------


def contact(person: Mapping[str, Any]) -> None:
    """Who the employee is: name, ID and office only (all a private case shows)."""
    st.text(
        f"Employee: {person.get('name', '')} ({person.get('employee_id', '')}), "
        f"office: {person.get('office', '')}"
    )


def case_details(item: Mapping[str, Any]) -> None:
    """Summary, proposed outcome, employee, equipment and work notes (never for a private case)."""
    person = item.get("employee") or {}
    if item.get("summary"):
        st.text(f"Summary: {item['summary']}")
    outcome = str(item.get("proposed_outcome") or "")
    if outcome:
        st.text(f"Proposed outcome: {OUTCOMES.get(outcome, outcome)}")
    contact(person)
    st.text(f"Role: {person.get('title', '')}, {person.get('department', '')}")
    if person.get("bundle_name") or person.get("bundle_id"):
        st.text(f"Role bundle: {person.get('bundle_name', '')} ({person.get('bundle_id', '')})")
    equipment = [a for a in item.get("equipment") or [] if isinstance(a, Mapping)]
    for asset in equipment:
        st.text(
            f"Equipment: {asset.get('model', '')} ({asset.get('asset_tag', '')}), "
            f"{str(asset.get('category', '')).replace('_', ' ')}, "
            f"{str(asset.get('state', '')).replace('_', ' ')}, at {asset.get('location', '')}"
        )
    if not equipment:
        st.text("Equipment: none on record")
    notes = [n for n in item.get("work_notes") or [] if isinstance(n, Mapping)]
    if notes:
        st.caption("Work notes (shown exactly as written)")
    for note in notes:
        st.text(f"{note.get('at', '')}, {note.get('author', '')}:")
        st.text(str(note.get("text", "")))


def review_buttons(item: Mapping[str, Any]) -> None:
    """The reason box and one button per action the item lists, or why there are none."""
    number, status = str(item["request_number"]), str(item.get("status", ""))
    if item.get("own_request"):
        st.caption("This is your own request, so another reviewer must act on it.")
        return
    labels = SIGNOFF_LABELS if item.get("review_kind") == "denial_signoff" else ACTION_LABELS
    offered = [
        str(a.get("id"))
        for a in item.get("actions") or []
        if isinstance(a, Mapping) and str(a.get("id")) in labels
    ]
    if not offered:
        st.caption("Not ready for review yet. Check again shortly.")
        return
    done = used_key(number, status) in used()
    st.text_area(
        "Reason (required)",
        key=f"queue:{number}:note",
        max_chars=NOTE_MAX,
        disabled=done,
        help="Written to the work notes and the decision ledger with your action.",
    )
    for column, action in zip(st.columns(len(offered)), offered, strict=True):
        with column:
            st.button(
                labels[action],
                key=f"queue:{number}:{status}:{action}",
                disabled=done,
                on_click=act,
                args=(number, status, action),
            )


def show(item: Mapping[str, Any], view: CardView) -> None:
    """One reviewer card: a private case shows only how to contact the employee."""
    kind = str(item.get("review_kind", ""))
    private = kind == "private_case"
    with st.container(border=True):
        st.subheader(KIND_TITLES.get(kind, "Case"))
        card = {**dict(item.get("card") or {}), "actions": []}  # a reviewer acts below
        if private:
            st.text(f"Request number: {item.get('request_number', '')}")
            contact(item.get("employee") or {})
            st.caption("Contact the employee privately. Nothing they wrote is shown here.")
            if card.get("type") == "private_handoff":  # only the neutral card, ever
                render_card(card, view)
        else:
            case_details(item)
            render_card(card, view)  # says the request number
            number = str(item.get("request_number", ""))
            if number and st.toggle("Show steps", key=f"steps:queue:{number}"):
                steps(number)
        review_buttons(item)


def steps(number: str) -> None:
    """The case's Activity: the decision run that sent it to the queue."""
    try:
        runs = session.api().review_activity(reviewer_session(fresh=False), number)
    except (ApiError, ApiUnavailableError):
        st.caption(UNAVAILABLE)
        return
    render_activity(runs)


# --- the page -----------------------------------------------------------------------------

st.title("Review queue")
items = load_queue()
st.button("Refresh", key="review_queue.refresh", icon=":material/refresh:")
message = st.session_state.pop(FLASH_KEY, None)
if message:
    level, text = message
    {"error": st.error, "warning": st.warning, "success": st.success}.get(level, st.info)(text)
if not items:
    st.info("There's nothing waiting for a reviewer.")
    st.stop()

sections, names = session.policy_sections(), session.item_names()
for item in items:
    render = CardView(
        key=f"queue:{item.get('request_number', '')}:card",
        sections=sections,
        policy_page=session.POLICY_PAGE,
        items=names,
    )
    show(item, render)
