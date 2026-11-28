"""The request form: the form's own Submit is the confirmation (brief, Cards).

The item picker lists the catalogue items the employee's role bundle includes. The
Conversation API has no route for a form submission yet (``POST /v1/conversations/{id}/
requests``, proposed for the next slice), so Submit is disabled and says why. The form
never sends its fields as a chat turn: structured data shouldn't go through the router
and extractor.
"""

from __future__ import annotations

import streamlit as st

from app import session

DELIVERY = {"office": "Office", "home": "Home"}
WAITING = (
    "Sending the form needs its own API route, coming in the next slice. "
    "Meanwhile, ask for the item on the Assistant page."
)

st.title("Request form")
employee, _ = session.require_signed_in()
items = dict(session.role_items(employee))
if not items:
    st.warning("Your HR record has no role bundle yet, so IT will confirm what you can have.")
    st.stop()

with st.form("request_form"):
    st.selectbox(
        "Item",
        options=list(items),
        format_func=lambda item_id: f"{items[item_id]} ({item_id})",
        key="form.item",
    )
    st.number_input("Quantity", min_value=1, max_value=10, value=1, step=1, key="form.quantity")
    st.checkbox("This replaces an item I have", key="form.replacement")
    st.text_area("Justification", max_chars=500, key="form.justification")
    st.radio(
        "Delivery location",
        options=list(DELIVERY),
        format_func=lambda value: DELIVERY[value],
        horizontal=True,
        key="form.delivery",
    )
    st.form_submit_button("Submit", type="primary", disabled=True)
st.caption(WAITING)
