"""The Request page: a text box, the fields to confirm, then the reply with its steps."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from kestrel.service import Service
from tests.ui.conftest import AISHA, MARCUS, PRIYA, request, sign_in, submit, texts

PAGE = "views/request.py"


def open_request(ui: AppTest, employee: str) -> AppTest:
    sign_in(ui, employee)
    return ui.switch_page(PAGE).run()


def test_priya_confirms_the_fields_and_is_approved_with_steps(ui: AppTest) -> None:
    open_request(ui, PRIYA)
    request(ui, "Could I get a 27-inch monitor at home, for the migration?")

    assert ui.selectbox(key="request.item").value == "MON-27"
    assert ui.radio(key="request.delivery").value == "home"
    submit(ui)

    shown = texts(ui)
    assert "Approved" in [s.value for s in ui.subheader]
    assert any(t.startswith("Policy: EQ-") for t in shown)
    assert any(t.startswith("Thought: ") for t in shown)
    assert any(t.startswith("Action: check_request_eligibility") for t in shown)
    assert any(t.startswith("Observation: ") for t in shown)
    assert ui.expander[0].label == "Show steps"


def test_a_denial_is_shown_as_waiting_for_sign_off(ui: AppTest) -> None:
    open_request(ui, MARCUS)
    request(ui, "Please replace my standard laptop, it is slow.")
    submit(ui)

    assert "Waiting for a reviewer's sign-off" in [s.value for s in ui.subheader]


def test_an_escalation_shows_the_flag_step(ui: AppTest) -> None:
    open_request(ui, AISHA)
    request(ui, "I need a GPU workstation because I train ML models.")
    submit(ui)

    assert "With a reviewer" in [s.value for s in ui.subheader]
    assert any(t.startswith("Action: flag_for_human_review") for t in texts(ui))


def test_a_sensitive_request_goes_privately_with_no_form_and_no_steps(
    ui: AppTest, service: Service
) -> None:
    open_request(ui, PRIYA)
    request(ui, "After my back injury I need a standing desk, my doctor says so.")

    assert not ui.expander
    assert any("privately" in t for t in texts(ui))
    (mine,) = service.my_requests(PRIYA)
    assert mine.private and mine.steps == ()


def test_an_empty_request_is_refused_with_a_safe_message(ui: AppTest) -> None:
    open_request(ui, PRIYA)
    ui.button(key="request.continue").click().run()

    assert ui.error and "characters" in ui.error[0].value


def test_model_text_is_shown_as_plain_text_never_markdown(ui: AppTest) -> None:
    open_request(ui, PRIYA)
    request(ui, "Could I get a 27-inch monitor at home, for **the migration**?")
    submit(ui)

    assert not any("migration" in m.value for m in ui.markdown)
