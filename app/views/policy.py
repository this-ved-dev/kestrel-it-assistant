"""Policy: a stub until the API's read routes land (the next M6 slice fills it in).

Citation chips open this page with ``?section=<section ID>``.
"""

from __future__ import annotations

import streamlit as st

from app import session

st.title("Policy")
section = st.query_params.get("section")
title = session.policy_sections().get(section or "")
if title:
    st.text(f"Section {section}: {title}")
st.info("The equipment policy, section by section: coming in the next slice.")
