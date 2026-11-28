"""The "sign in as" picker and navigation (brief section 4.6, layer 1).

- The employee is sent once, when the conversation starts; turns never carry one.
- Signing in as someone else starts a new conversation, bound to them.
- The Review queue needs an active employee flagged as a reviewer.
- My requests, Review queue and Policy are real pages now (their own tests cover them).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.session import CONVERSATION_KEY
from tests.api.conftest import Api
from tests.orchestration.test_conversation_graph import extracted, routed
from tests.ui.conftest import MAIN, Sent, say, sign_in, texts

PRIYA, MARCUS, DANA = "KES-1001", "KES-1002", "KES-1004"
LEAVER = "KES-1016"  # inactive in the seed
RAJ = "KES-1007"  # seeded, but not a demo persona
NEXT_SLICE = "coming in the next slice"
PERSONAS = ["Priya Raman", "Marcus Bell", "Aisha Karim", "Lena Fischer", "Dana Whitfield"]


def test_the_picker_offers_the_five_demo_personas_and_nobody_is_signed_in(
    ui: AppTest, sent: Sent
) -> None:
    ui.run()

    picker = ui.sidebar.selectbox(key="sign_in.employee")
    assert [option.split(" (")[0] for option in picker.options] == PERSONAS
    assert any("sign in" in i.value.lower() for i in ui.info)
    assert not ui.chat_input
    assert sent.requests == []


def test_the_picker_never_offers_a_leaver_or_anyone_outside_the_personas(ui: AppTest) -> None:
    """A leaver can't sign in through the UI at all; the page check below still refuses one."""
    ui.run()

    options = ui.sidebar.selectbox(key="sign_in.employee").options
    assert not any(f"({LEAVER})" in o or f"({RAJ})" in o for o in options)


def test_signing_in_binds_one_conversation_to_that_employee(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v3", extracted())

    sign_in(ui, PRIYA)
    conversation = ui.session_state[CONVERSATION_KEY]
    say(ui, "I need a second monitor for the migration project.")

    assert api.mcp.container.conversations.employee_of(conversation) == PRIYA
    starts = [json.loads(b) for _, p, b in sent.requests if p == "/v1/conversations"]
    assert starts == [{"employee_id": PRIYA}]
    later = [b for _, p, b in sent.requests if p != "/v1/conversations"]
    assert later and all("employee" not in body for body in later)
    assert any("Priya Raman" in t for t in texts(ui) + [m.value for m in ui.sidebar.markdown])


def test_signing_in_as_someone_else_starts_a_new_conversation(ui: AppTest, api: Api) -> None:
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v3", extracted())
    sign_in(ui, PRIYA)
    first = ui.session_state[CONVERSATION_KEY]
    say(ui, "I need a second monitor for the migration project.")
    assert ui.chat_message

    ui.sidebar.button(key="sign_in.out").click().run()
    sign_in(ui, MARCUS)

    second = ui.session_state[CONVERSATION_KEY]
    assert second != first
    assert api.mcp.container.conversations.employee_of(second) == MARCUS
    assert api.mcp.container.conversations.employee_of(first) == PRIYA
    assert not ui.chat_message


def test_the_review_queue_is_not_offered_to_an_employee_who_is_not_a_reviewer(
    ui: AppTest,
) -> None:
    sign_in(ui, PRIYA)

    with pytest.raises(ValueError, match="navigation page"):
        ui.switch_page("views/review_queue.py")


def test_the_review_queue_is_offered_to_a_reviewer(ui: AppTest) -> None:
    sign_in(ui, DANA)

    ui.switch_page("views/review_queue.py").run()

    assert not ui.exception
    assert [t.value for t in ui.title] == ["Review queue"]
    assert not any(NEXT_SLICE in i.value for i in ui.info)


def guarded(employee_id):  # an AppTest script: no annotations
    """The AppTest script: a reviewer-only page body, with someone signed in."""
    import streamlit as st

    from app.session import EMPLOYEE_KEY, require_reviewer

    st.session_state[EMPLOYEE_KEY] = employee_id
    require_reviewer()
    st.text("reviewer content")


@pytest.mark.parametrize(
    ("employee_id", "allowed"), [(DANA, True), (PRIYA, False), (LEAVER, False)]
)
def test_a_reviewer_page_checks_the_reviewer_itself(employee_id: str, allowed: bool) -> None:
    """Defence in depth: the page refuses even if navigation offered it."""
    app = AppTest.from_function(guarded, args=(employee_id,), default_timeout=30).run()

    assert not app.exception
    assert ("reviewer content" in texts(app)) is allowed
    assert bool(app.error) is not allowed


@pytest.mark.parametrize("page", ["views/my_requests.py", "views/policy.py"])
def test_my_requests_and_policy_are_no_longer_stubs(ui: AppTest, page: str) -> None:
    sign_in(ui, PRIYA)

    ui.switch_page(page).run()

    assert not ui.exception
    assert not any(NEXT_SLICE in i.value for i in ui.info)


def test_without_a_signing_key_sign_in_says_how_to_set_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The app's own client (no test client injected), with no .env and no key."""
    monkeypatch.setenv("KESTREL_DOTENV", str(tmp_path / "missing.env"))
    monkeypatch.delenv("KESTREL_MCP_SIGNING_KEY", raising=False)
    monkeypatch.setenv("KESTREL_PHOENIX_URL", "http://127.0.0.1:9")  # nothing listens
    app = AppTest.from_file(MAIN, default_timeout=30)

    app.run()
    app.sidebar.selectbox(key="sign_in.employee").select(PRIYA).run()
    app.sidebar.button(key="sign_in.submit").click().run()

    assert not app.exception
    assert any("scripts/keys.py" in e.value for e in app.sidebar.error)
    assert CONVERSATION_KEY not in app.session_state
