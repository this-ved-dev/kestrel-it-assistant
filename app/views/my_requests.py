"""My requests: a stub until the API's read routes land (the next M6 slice fills it in)."""

from __future__ import annotations

import streamlit as st

from app import session

st.title("My requests")
session.require_signed_in()
st.info("Your requests, their status and decisions: coming in the next slice.")
