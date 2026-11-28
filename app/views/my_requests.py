"""My requests: the employee's own requests, newest first, with status and steps."""

from __future__ import annotations

import streamlit as st

from app import session
from app.components.steps import show_steps

employee = session.require_signed_in()
st.title("My requests", anchor=False)

try:
    mine = session.service().my_requests(employee.employee_id)
except Exception as exc:  # noqa: BLE001 - every failure gets a safe message
    session.show_error(exc)
    st.stop()

if not mine:
    st.text("You have no requests yet.")
for view in mine:
    with st.expander(f"{view.request_number}  {view.summary}  ({view.label})"):
        st.text(f"Submitted {view.created_at:%Y-%m-%d %H:%M} UTC")
        st.text(view.text)
        if view.clauses:
            st.text(f"Policy: {', '.join(view.clauses)}")
        if view.private:
            st.text("Handed off privately: no steps are kept.")
    show_steps(view.steps)
