"""The request form (brief, Cards: the form's own Submit is the confirmation).

The Conversation API has no route for a form submission yet (reported for the next
slice), so the form can be filled in but its Submit is disabled and says why. It sends
nothing to the API.
"""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from tests.ui.conftest import Sent, sign_in

PRIYA = "KES-1001"
FORM = "views/request_form.py"


def test_the_form_offers_only_the_roles_catalogue(ui: AppTest) -> None:
    sign_in(ui, PRIYA)

    ui.switch_page(FORM).run()

    assert not ui.exception
    items = ui.selectbox(key="form.item").options
    assert any("MON-27" in item for item in items)
    assert not any("LAP-14-EXEC" in item for item in items)  # the executive bundle's
    assert ui.number_input(key="form.quantity").value == 1
    assert ui.text_area(key="form.justification")
    assert set(ui.radio(key="form.delivery").options) == {"Office", "Home"}


def test_the_forms_submit_waits_for_its_route_and_sends_nothing(ui: AppTest, sent: Sent) -> None:
    sign_in(ui, PRIYA)
    before = list(sent.paths())

    ui.switch_page(FORM).run()
    ui.text_area(key="form.justification").input("For the migration project").run()

    [submit] = [b for b in ui.main.button if b.label == "Submit"]
    assert submit.disabled
    assert any("next slice" in c.value for c in ui.caption)
    assert sent.paths() == before


def test_the_form_asks_who_you_are_first(ui: AppTest) -> None:
    ui.run()

    ui.switch_page(FORM).run()

    assert any("sign in" in i.value.lower() for i in ui.info)
    assert not [b for b in ui.main.button if b.label == "Submit"]
