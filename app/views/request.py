"""Request: write it, confirm what was understood, submit, read the reply."""

from __future__ import annotations

import streamlit as st

from app import session
from app.components.steps import show_reply
from kestrel.domain.models import Delivery
from kestrel.service import Confirmed, Form, RequestView

FORM_KEY = "request.form"
REPLY_KEY = "request.reply"
ELSE = "__else__"
MAX_TEXT = 2000

employee = session.require_signed_in()
service = session.service()
st.title("Request equipment", anchor=False)


def _start_again() -> None:
    for key in (FORM_KEY, REPLY_KEY, "request.text"):
        st.session_state.pop(key, None)


def _read() -> None:
    text = str(st.session_state.get("request.text", ""))
    try:
        form = service.read_request(employee.employee_id, text)
        if form.private:  # nothing to confirm: it goes to a person straight away
            view = service.submit(employee.employee_id, form.draft_id, Confirmed(None))
            st.session_state[REPLY_KEY] = view
        else:
            st.session_state[FORM_KEY] = form
    except Exception as exc:  # noqa: BLE001 - every failure gets a safe message
        session.show_error(exc)


def _confirmed() -> Confirmed:
    item = st.session_state["request.item"]
    return Confirmed(
        item_id=None if item == ELSE else str(item),
        description=str(st.session_state.get("request.description", "")),
        quantity=int(st.session_state["request.quantity"]),
        replacement=bool(st.session_state["request.replacement"]),
        delivery=Delivery(st.session_state["request.delivery"]),
        reason=str(st.session_state.get("request.reason", "")) or None,
    )


def _submit(form: Form) -> None:
    try:
        view = service.submit(employee.employee_id, form.draft_id, _confirmed())
    except Exception as exc:  # noqa: BLE001
        session.show_error(exc)
        return
    st.session_state.pop(FORM_KEY, None)
    st.session_state[REPLY_KEY] = view


def _write() -> None:
    st.text("Describe what you need and why, in your own words. One item per request.")
    st.text_area("Your request", key="request.text", max_chars=MAX_TEXT, height=120)
    if st.button("Continue", key="request.continue", type="primary"):
        _read()
        if FORM_KEY in st.session_state or REPLY_KEY in st.session_state:
            st.rerun()


def _confirm(form: Form) -> None:
    if form.manipulation or not form.screened:
        st.warning("A person will check this request. Fill in the fields below.")
    st.text("Check what we understood, correct anything, then submit.")
    catalogue = {i.item_id: i.name for i in service.catalogue(employee.employee_id)}
    options = [*catalogue, ELSE]
    chosen = form.item_id if form.item_id in catalogue else ELSE
    item = st.selectbox(
        "Item",
        options,
        index=options.index(chosen),
        format_func=lambda i: "Something else" if i == ELSE else f"{catalogue[i]} ({i})",
        key="request.item",
    )
    if item == ELSE:
        st.text_input(
            "Describe the item", value=form.description, max_chars=200, key="request.description"
        )
    st.number_input(
        "Quantity", min_value=1, max_value=10, value=form.quantity, key="request.quantity"
    )
    st.checkbox("It replaces an item I have", value=form.replacement, key="request.replacement")
    deliveries = [d.value for d in Delivery]
    st.radio(
        "Delivery",
        deliveries,
        index=deliveries.index((form.delivery or Delivery.OFFICE).value),
        format_func=str.capitalize,
        key="request.delivery",
        horizontal=True,
    )
    st.text_area("Reason (optional)", value=form.reason or "", max_chars=300, key="request.reason")
    left, right = st.columns(2)
    if left.button("Submit", key="request.submit", type="primary"):
        _submit(form)
        if REPLY_KEY in st.session_state:
            st.rerun()
    right.button("Start again", key="request.again", on_click=_start_again)


def _reply(view: RequestView) -> None:
    st.text(f"{view.request_number}: {view.summary}")
    show_reply(view)
    st.button("New request", key="request.new", on_click=_start_again)


reply = st.session_state.get(REPLY_KEY)
form = st.session_state.get(FORM_KEY)
if isinstance(reply, RequestView):
    _reply(reply)
elif isinstance(form, Form):
    _confirm(form)
else:
    _write()
