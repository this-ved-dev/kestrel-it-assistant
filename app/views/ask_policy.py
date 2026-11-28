"""Ask policy: a question, an answer checked against the policy text, and its sections."""

from __future__ import annotations

import streamlit as st

from app import session

employee = session.require_signed_in()
st.title("Ask policy", anchor=False)
st.text("Answers quote only policy sections you may read. If the policy doesn't say, we say so.")

question = st.text_input("Your question", max_chars=500, key="policy.question")
if st.button("Ask", key="policy.ask", type="primary"):
    try:
        answer = session.service().ask_policy(employee.employee_id, question)
    except Exception as exc:  # noqa: BLE001 - every failure gets a safe message
        session.show_error(exc)
        st.stop()
    st.text(answer.text)
    for section in answer.sections:
        with st.expander(f"{section.code} {section.title}"):
            st.text(section.document)
            st.text(section.text)
