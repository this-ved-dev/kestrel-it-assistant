"""My requests: the signed-in employee's requests, newest first, each with its current card.

Requests are driven through the real API and worker (fake model, offline), as
``tests/api/test_read_routes.py`` does. The page asks the API with the conversation ID
only, so another employee's requests can never appear.
"""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from app.session import CONVERSATION_KEY
from tests.api.conftest import Api
from tests.api.test_read_routes import (
    AISHA,
    LENA,
    MARCUS,
    PRIYA,
    SENSITIVE_WORDS,
    monitor_request,
    private_request,
)
from tests.ui.conftest import Sent, sign_in, texts

PAGE = "views/my_requests.py"


def open_page(ui: AppTest, employee_id: str) -> AppTest:
    sign_in(ui, employee_id)
    ui.switch_page(PAGE).run()
    assert not ui.exception, ui.exception
    return ui


def assert_all_belong_to(api: Api, numbers: list[str], employee_id: str) -> None:
    for number in numbers:
        record = api.mcp.container.ticketing.get(number)
        assert record is not None and record.employee_id == employee_id, number


def numbers_shown(ui: AppTest) -> list[str]:
    return [
        t.removeprefix("Request number: ") for t in texts(ui) if t.startswith("Request number: ")
    ]


def test_the_employees_requests_newest_first_with_their_cards(ui: AppTest, api: Api) -> None:
    _, first = monitor_request(api, PRIYA)
    _, second = monitor_request(api, PRIYA)

    open_page(ui, PRIYA)

    shown = numbers_shown(ui)
    assert shown.index(second) < shown.index(first)
    assert_all_belong_to(api, shown, PRIYA)
    assert [s.value for s in ui.subheader].count("Approved") >= 2
    assert not ui.link_button  # ADR 0037: no trace links; Show steps instead
    assert len([t for t in ui.toggle if t.label == "Show steps"]) == len(shown)


def test_show_steps_opens_that_requests_decision_run(ui: AppTest, api: Api, sent: Sent) -> None:
    _, number = monitor_request(api, PRIYA)
    open_page(ui, PRIYA)
    assert not sent.activity_reads()[-1:] or number not in sent.activity_reads()[-1]

    ui.toggle(key=f"steps:my_requests:{number}").set_value(True).run()

    assert not ui.exception
    assert sent.activity_reads()[-1].endswith(f"/requests/{number}/activity")
    assert any(e.label.startswith(f"Decision run · {number}") for e in ui.expander)
    assert any(t.value.startswith("⚖ Policy gate: approve") for t in ui.text)


def test_another_employees_requests_never_appear(ui: AppTest, api: Api, sent: Sent) -> None:
    _, mine = monitor_request(api, PRIYA)
    _, theirs = monitor_request(api, MARCUS)

    open_page(ui, PRIYA)

    assert mine in numbers_shown(ui)
    assert_all_belong_to(api, numbers_shown(ui), PRIYA)
    assert theirs not in " ".join(texts(ui))
    assert not any(theirs in path for path in sent.paths())


def test_no_requests_shows_an_empty_state(ui: AppTest) -> None:
    open_page(ui, LENA)  # nobody in this module asks for anything as Lena

    assert not ui.subheader
    assert any("no requests yet" in i.value.lower() for i in ui.info)


def test_view_request_fetches_that_requests_card(ui: AppTest, api: Api, sent: Sent) -> None:
    _, number = monitor_request(api, PRIYA)
    open_page(ui, PRIYA)
    conversation = ui.session_state[CONVERSATION_KEY]
    before = len(sent.paths())

    view = ui.button(key=f"my_requests:{number}:view_request")
    assert view.label == "View request" and not view.disabled
    view.click().run()

    assert not ui.exception
    assert f"/v1/conversations/{conversation}/requests/{number}" in sent.paths()[before:]
    assert any("No change yet" in i.value for i in ui.info)
    assert number in numbers_shown(ui)


def test_a_private_request_shows_only_the_neutral_card(ui: AppTest, api: Api) -> None:
    _, number = private_request(api)

    open_page(ui, AISHA)

    assert [s.value for s in ui.subheader] == ["Private hand-off"]
    assert not ui.link_button
    assert not [b for b in ui.main.button if not b.disabled and b.key != "my_requests.refresh"]
    shown = " ".join(texts(ui) + [m.value for m in ui.markdown]).lower()
    assert not any(word in shown for word in SENSITIVE_WORDS)
    assert any(number in t for t in texts(ui))  # the row says which request it is


def test_the_page_asks_who_you_are_first(ui: AppTest, sent: Sent) -> None:
    ui.run()

    ui.switch_page(PAGE).run()

    assert any("sign in" in i.value.lower() for i in ui.info)
    assert sent.requests == []
