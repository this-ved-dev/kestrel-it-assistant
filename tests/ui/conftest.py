"""The Streamlit app under ``AppTest``, over the real service.

Each test gets a seeded SQLite database, the four tools served over MCP on localhost and
the offline model, which follows the real tool results. The service goes into Session
State before the first run, so the app uses it instead of building its own. No network.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.session import SERVICE_KEY
from kestrel.config import Settings
from kestrel.factory import build_app_service, build_equipment_functions
from kestrel.service import Service
from tests.tools.serving import KEY, serving

ROOT = Path(__file__).resolve().parents[2]
MAIN = str(ROOT / "app" / "streamlit_app.py")
TIMEOUT = 60
PRIYA, MARCUS, AISHA, DANA, HANNAH = "KES-1001", "KES-1002", "KES-1003", "KES-1004", "KES-1013"
OFFLINE = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RETRIEVAL_MODELS": "fake",
    "KESTREL_RECORDS": "sqlite",
    "KESTREL_AS_OF": "2026-11-27",
}
ENVIRON = {"KESTREL_MCP_SIGNING_KEY": base64.urlsafe_b64encode(KEY).decode().rstrip("=")}


@pytest.fixture
def service(tmp_path: Path) -> Iterator[Service]:
    config = Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE}, ROOT)
    with serving(build_equipment_functions(config)) as base_url:
        yield build_app_service(config, environ=ENVIRON, mcp_url=f"{base_url}/mcp")


@pytest.fixture
def ui(service: Service) -> AppTest:
    """The app, not yet run, over the test's service."""
    app = AppTest.from_file(MAIN, default_timeout=TIMEOUT)
    app.session_state[SERVICE_KEY] = service
    return app


def ok(app: AppTest) -> AppTest:
    assert not app.exception, app.exception
    return app


def sign_in(app: AppTest, employee_id: str) -> AppTest:
    """Pick the employee in the sidebar and press Sign in."""
    app.run()
    app.sidebar.selectbox(key="sign_in.employee").select(employee_id).run()
    app.sidebar.button(key="sign_in.submit").click().run()
    return ok(app)


def texts(app: AppTest) -> list[str]:
    """Every st.text value on the page, sidebar included."""
    return [t.value for t in app.text]


def request(app: AppTest, text: str) -> AppTest:
    """Write a request and press Continue, on the Request page."""
    app.text_area(key="request.text").input(text).run()
    app.button(key="request.continue").click().run()
    return ok(app)


def submit(app: AppTest) -> AppTest:
    app.button(key="request.submit").click().run()
    return ok(app)
