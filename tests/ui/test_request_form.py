"""The request form (brief, Cards: the form's own Submit is the confirmation).

Submit sends the form's fields to ``POST /v1/conversations/{id}/requests``, never as a
chat turn, and shows the card the API returns. The idempotency key is a fingerprint of
the form's contents in this conversation, so pressing Submit again for the same request
creates nothing new. The Request received card also goes into the chat, where the page
polls for the decision.
"""

from __future__ import annotations

import json

from streamlit.testing.v1 import AppTest

from app.session import CONVERSATION_KEY
from kestrel.orchestration.pipelines.guarded_handoff import SENSITIVE_TEXT
from tests.api.conftest import Api
from tests.orchestration.test_conversation_graph import INJURY
from tests.ui.conftest import Sent, sign_in, texts

PRIYA, AISHA = "KES-1001", "KES-1003"
FORM = "views/request_form.py"
ASSISTANT = "views/assistant.py"


def open_form(ui: AppTest, employee_id: str = PRIYA) -> AppTest:
    sign_in(ui, employee_id)
    ui.switch_page(FORM).run()
    assert not ui.exception, ui.exception
    return ui


def press_submit(ui: AppTest) -> AppTest:
    [submit] = [b for b in ui.main.button if b.label == "Submit"]
    submit.click().run()
    assert not ui.exception, ui.exception
    return ui


def form_posts(sent: Sent) -> list[dict[str, object]]:
    return [
        json.loads(body)
        for method, path, body in sent.requests
        if method == "POST" and path.endswith("/requests")
    ]


def test_the_form_offers_only_the_roles_catalogue(ui: AppTest) -> None:
    open_form(ui)

    items = ui.selectbox(key="form.item").options
    assert any("MON-27" in item for item in items)
    assert not any("LAP-14-EXEC" in item for item in items)  # the executive bundle's
    assert ui.number_input(key="form.quantity").value == 1
    assert ui.text_area(key="form.justification")
    assert ui.text_input(key="form.description")
    assert set(ui.radio(key="form.delivery").options) == {"Office", "Home"}


def test_submit_sends_the_form_and_shows_the_request_number(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    open_form(ui)
    ui.selectbox(key="form.item").select("MON-27")  # sent with the form on Submit
    ui.text_area(key="form.justification").input("For the migration project")

    press_submit(ui)

    [body] = form_posts(sent)
    assert set(body) == {"idempotency_key", "lines", "justification", "delivery"}
    assert body["lines"] == [
        {"item_id": "MON-27", "quantity": 1, "replacement": False, "description": None}
    ]
    assert not any(p.endswith("/turns") for p in sent.paths())  # never a chat turn
    assert "Request received" in [s.value for s in ui.subheader]
    [shown] = [t for t in texts(ui) if t.startswith("Request number: ")]
    record = api.mcp.container.ticketing.get(shown.removeprefix("Request number: "))
    assert record is not None and record.conversation_id == ui.session_state[CONVERSATION_KEY]
    assert record.request is not None and record.request.justification == (
        "For the migration project"
    )


def test_submitting_the_same_form_again_creates_nothing_new(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    open_form(ui)
    ui.text_area(key="form.justification").input("Another dock, please")
    before = len(api.mcp.container.ticketing.list_for_employee(PRIYA))

    press_submit(ui)
    press_submit(ui)

    first, second = form_posts(sent)
    assert first["idempotency_key"] == second["idempotency_key"]
    assert len(api.mcp.container.ticketing.list_for_employee(PRIYA)) == before + 1


def test_a_sensitive_justification_is_a_private_hand_off(ui: AppTest, api: Api) -> None:
    open_form(ui, AISHA)
    ui.text_area(key="form.justification").input(INJURY)

    press_submit(ui)

    assert "Private hand-off" in [s.value for s in ui.subheader]
    assert SENSITIVE_TEXT in texts(ui)
    assert INJURY not in texts(ui)  # the card never repeats it
    assert not ui.link_button


def test_the_decision_arrives_in_the_chat(ui: AppTest, api: Api) -> None:
    open_form(ui)
    ui.selectbox(key="form.item").select("MON-27")
    ui.text_area(key="form.justification").input("For the migration project")
    press_submit(ui)

    api.work()
    ui.switch_page(ASSISTANT).run()

    assert not ui.exception, ui.exception
    assert [s.value for s in ui.subheader][-1] == "Approved"


def test_the_form_asks_who_you_are_first(ui: AppTest) -> None:
    ui.run()

    ui.switch_page(FORM).run()

    assert any("sign in" in i.value.lower() for i in ui.info)
    assert not [b for b in ui.main.button if b.label == "Submit"]
