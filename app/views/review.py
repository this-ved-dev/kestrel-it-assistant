"""Review: pending cases with reason and steps; approve, deny or close, with a reason."""

from __future__ import annotations

from typing import cast

import streamlit as st

from app import session
from app.components.steps import show_steps
from kestrel.service import Action, QueueItem

ACTIONS = {"approve": "Approve", "deny": "Deny", "close": "Close"}
DONE = {"approve": "approved", "deny": "denied", "close": "closed"}
DONE_KEY = "review.done"

reviewer = session.require_reviewer()
service = session.service()
st.title("Review", anchor=False)


def _act(case: QueueItem) -> None:
    prefix = f"review.{case.request_number}"
    action = str(st.session_state.get(f"{prefix}.action", ""))
    note = str(st.session_state.get(f"{prefix}.note", ""))
    try:
        service.review(reviewer.employee_id, case.request_number, cast(Action, action), note)
    except Exception as exc:  # noqa: BLE001 - every failure gets a safe message
        session.show_error(exc)
        return
    st.session_state[DONE_KEY] = f"{case.request_number} {DONE.get(action, action)}."


def _case(case: QueueItem) -> None:
    prefix = f"review.{case.request_number}"
    with st.expander(f"{case.request_number}  {case.name}  ({case.label})", expanded=True):
        st.text(f"{case.name} ({case.employee_id}), {case.office}")
        st.text(case.summary)
        st.text(f"Why: {case.why}")
        if case.clauses:
            st.text(f"Policy: {', '.join(case.clauses)}")
        st.radio(
            "Decision",
            list(ACTIONS),
            format_func=ACTIONS.__getitem__,
            key=f"{prefix}.action",
            horizontal=True,
        )
        st.text_input("Reason (required)", max_chars=500, key=f"{prefix}.note")
        if st.button("Record decision", key=f"{prefix}.go", type="primary"):
            _act(case)
            if DONE_KEY in st.session_state:
                st.rerun()
    show_steps(case.steps)


try:
    queue = service.review_queue(reviewer.employee_id)
except Exception as exc:  # noqa: BLE001
    session.show_error(exc)
    st.stop()

done = st.session_state.pop(DONE_KEY, None)
if done:
    st.success(str(done))
if not queue:
    st.text("Nothing to review.")
for item in queue:
    _case(item)
