"""Kestrel IT Equipment Assistant: navigation and the simulated sign-in.

Run it with ``uv run streamlit run app/streamlit_app.py --server.address 127.0.0.1``, with
the MCP server running (``make up`` starts both).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # `streamlit run` puts app/ on the path, not the repository
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from app import session  # noqa: E402


def _sign_in() -> None:
    session.sign_in(str(st.session_state["sign_in.employee"]))


def sidebar() -> None:
    """The picker, or who is signed in and Sign out."""
    with st.sidebar:
        employee = session.signed_in()
        if employee is not None:
            st.text(f"Signed in as {employee.name} ({employee.employee_id})")
            st.text(employee.title)
            if session.is_reviewer(employee):
                st.text("Reviewer")
            st.button("Sign out", key="sign_in.out", on_click=session.sign_out)
            return
        people = session.personas()
        st.selectbox(
            "Sign in as",
            options=list(people),
            format_func=lambda i: f"{people[i].name} ({i}), {people[i].title}",
            key="sign_in.employee",
        )
        st.button("Sign in", key="sign_in.submit", on_click=_sign_in, type="primary")
        st.caption("Sign-in is simulated: pick a demo persona.")


def pages() -> list[st.Page]:
    """The pages this person may open."""
    employee = session.signed_in()
    found = [
        st.Page("views/request.py", title="Request", icon=":material/add_box:", default=True),
        st.Page("views/my_requests.py", title="My requests", icon=":material/list_alt:"),
    ]
    if employee is not None and session.is_reviewer(employee):
        found.append(st.Page("views/review.py", title="Review", icon=":material/fact_check:"))
    found.append(st.Page("views/ask_policy.py", title="Ask policy", icon=":material/menu_book:"))
    return found


st.set_page_config(page_title="Kestrel IT Equipment Assistant", page_icon=":material/devices:")
if not session.ready():
    st.stop()
page = st.navigation(pages())
sidebar()
page.run()
