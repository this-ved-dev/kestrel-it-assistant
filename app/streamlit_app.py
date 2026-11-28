"""The Kestrel IT Equipment Assistant: navigation and the "sign in as" picker (ADR 0029).

Run it with ``uv run streamlit run app/streamlit_app.py --server.address 127.0.0.1``. It
talks to the Conversation API at ``KESTREL_API_URL`` (default ``http://127.0.0.1:8766``,
the port ``scripts/dev.py`` gives the API).
The Review queue is offered only to an active employee flagged as a reviewer.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # `streamlit run` puts app/ on the path, not the repository
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from app import session  # noqa: E402

FLASH_KEY = "sign_in.flash"


def _sign_in() -> None:
    error = session.sign_in(str(st.session_state["sign_in.employee"]))
    if error:
        st.session_state[FLASH_KEY] = error


def sidebar() -> None:
    """Who you are: the picker, or the signed-in employee and Sign out."""
    with st.sidebar:
        employee = session.signed_in()
        if employee is not None:
            st.text(f"Signed in as {employee.name} ({employee.employee_id})")
            st.text(employee.title)
            if session.is_reviewer(employee):
                st.badge("Reviewer", icon=":material/verified_user:", color="violet")
            st.button("Sign out", key="sign_in.out", on_click=session.sign_out)
            return
        people = session.employees()
        st.selectbox(
            "Sign in as",
            options=list(people),
            format_func=lambda i: f"{people[i].name} ({i}), {people[i].title}",
            key="sign_in.employee",
        )
        st.button("Sign in", key="sign_in.submit", on_click=_sign_in, type="primary")
        st.caption("Sign-in is simulated: pick an employee from the seeded HR data.")
        error = st.session_state.pop(FLASH_KEY, None)
        if error:
            st.error(str(error))


def pages() -> list[st.Page]:
    """The pages this person may open."""
    employee = session.signed_in()
    found = [
        st.Page("views/assistant.py", title="Assistant", icon=":material/chat:", default=True),
        st.Page("views/request_form.py", title="Request form", icon=":material/assignment:"),
        st.Page("views/my_requests.py", title="My requests", icon=":material/list_alt:"),
    ]
    if employee is not None and session.is_reviewer(employee):
        found.append(
            st.Page("views/review_queue.py", title="Review queue", icon=":material/fact_check:")
        )
    found.append(st.Page(session.POLICY_PAGE, title="Policy", icon=":material/menu_book:"))
    return found


st.set_page_config(page_title="Kestrel IT Equipment Assistant", page_icon=":material/devices:")
page = st.navigation(pages())
sidebar()
page.run()
