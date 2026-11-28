"""Ask policy: a question, a cited answer, and the cited sections' text."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest

from tests.ui.conftest import PRIYA, ok, sign_in, texts


def ask(ui: AppTest, question: str) -> AppTest:
    sign_in(ui, PRIYA)
    ok(ui.switch_page("views/ask_policy.py").run())
    ui.text_input(key="policy.question").input(question).run()
    return ok(ui.button(key="policy.ask").click().run())


def test_a_question_gets_a_plain_text_answer_with_its_sections(ui: AppTest) -> None:
    ask(ui, "How many monitors can an engineer have?")

    assert texts(ui)
    assert all(e.label.startswith(("EQ-", "EX-")) for e in ui.expander)


def test_a_personal_question_is_pointed_to_a_person(ui: AppTest) -> None:
    ask(ui, "I have a back injury, what chair can I get?")

    assert any("person" in t for t in texts(ui))
    assert not ui.expander
