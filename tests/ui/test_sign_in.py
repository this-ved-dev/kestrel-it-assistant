"""Sign-in is simulated: a picker over the demo personas. Reviewers get the Review page."""

from __future__ import annotations

import json
import logging
import tomllib
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.session import EMPLOYEE_KEY, SERVICE_KEY
from kestrel.service import Service
from tests.ui.conftest import DANA, PRIYA, ROOT, TIMEOUT, ok, sign_in, texts

REVIEW = "views/review.py"

PERSONAS = [
    "Priya Raman",
    "Marcus Bell",
    "Aisha Karim",
    "Hannah Brooks",
    "Lena Fischer",
    "Dana Whitfield",
]


def test_the_picker_offers_the_demo_personas_and_nobody_is_signed_in(ui: AppTest) -> None:
    ok(ui.run())

    picker = ui.sidebar.selectbox(key="sign_in.employee")
    assert [option.split(" (")[0] for option in picker.options] == PERSONAS
    assert any("sign in" in i.value.lower() for i in ui.info)
    assert EMPLOYEE_KEY not in ui.session_state


def test_signing_in_shows_who_you_are_and_signing_out_forgets_it(ui: AppTest) -> None:
    sign_in(ui, PRIYA)
    assert ui.session_state[EMPLOYEE_KEY] == PRIYA
    assert any("Priya Raman" in t for t in texts(ui))

    ui.sidebar.button(key="sign_in.out").click().run()

    assert EMPLOYEE_KEY not in ui.session_state


def test_only_a_reviewer_is_offered_the_review_page(ui: AppTest) -> None:
    sign_in(ui, PRIYA)
    with pytest.raises(ValueError, match="Could not find a navigation page"):
        ui.switch_page(REVIEW)

    ui.sidebar.button(key="sign_in.out").click().run()
    sign_in(ui, DANA)
    ok(ui.switch_page(REVIEW).run())
    assert not ui.error


def test_the_review_page_itself_refuses_a_non_reviewer(service: Service) -> None:
    """Navigation hides the page; the page checks again in case it is run anyway."""
    page = AppTest.from_file(str(ROOT / "app" / REVIEW), default_timeout=TIMEOUT)
    page.session_state[SERVICE_KEY] = service
    page.session_state[EMPLOYEE_KEY] = PRIYA

    ok(page.run())

    assert any("reviewer" in e.value.lower() for e in page.error)
    assert not page.radio


def test_a_broken_configuration_shows_a_safe_message_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The employee sees one safe line; the operator gets the reason in the JSON log."""
    root = logging.getLogger("kestrel")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "propagate", True)
    monkeypatch.setenv("KESTREL_DOTENV", str(tmp_path / "no.env"))
    monkeypatch.setenv("KESTREL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("KESTREL_LLM_PROVIDER", "nonsense")

    app = AppTest.from_file(str(ROOT / "app" / "streamlit_app.py"), default_timeout=TIMEOUT)
    app.run()

    assert not app.exception
    assert [e.value for e in app.error] == ["Kestrel isn't set up correctly. Please contact IT."]
    logged = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line[:1] == "{"]
    assert [(e["logger"], e["message"]) for e in logged] == [("kestrel.app", "not configured")]
    assert "KESTREL_LLM_PROVIDER" in str(logged[0]["error"])


def test_streamlit_hides_error_details_and_the_toolbar_and_makes_no_outside_calls() -> None:
    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text())

    assert config["client"]["showErrorDetails"] == "none"
    assert config["client"]["toolbarMode"] == "viewer"
    assert config["browser"]["gatherUsageStats"] is False
    assert config["browser"]["serverAddress"] == "127.0.0.1"  # no public-IP lookup at start
