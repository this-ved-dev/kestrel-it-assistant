"""Review queue: a stub for reviewers until the API's read routes land (the next M6 slice)."""

from __future__ import annotations

import streamlit as st

from app import session

st.title("Review queue")
session.require_reviewer()
st.info("Case summaries, denial sign-offs and private cases: coming in the next slice.")
