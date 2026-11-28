"""The Streamlit app under ``AppTest``, against the real Conversation API in process.

The API is the one ``tests/api`` builds (a live MCP server on localhost, the offline fake
model, memory records). The app's :class:`~app.api_client.ApiClient` is put in Session
State before the first run, wrapping FastAPI's ``TestClient``, so every request the app
sends goes through the real routes, auth and card builders. No network.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from app.api_client import ApiClient
from app.session import API_KEY
from tests.api.conftest import Api, api

__all__ = ["api"]

ROOT = Path(__file__).resolve().parents[2]
MAIN = str(ROOT / "app" / "streamlit_app.py")
TIMEOUT = 60


@dataclass
class Sent:
    """Every request the app sent: method, path and JSON body."""

    requests: list[tuple[str, str, Any]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> None:
        body = request.content.decode() if request.content else ""
        self.requests.append((request.method, request.url.path, body))

    def paths(self) -> list[str]:
        """Every path but the Activity reads, which each run of a page makes (ADR 0037)."""
        return [path for _, path, _ in self.requests if not path.endswith("/activity")]

    def activity_reads(self) -> list[str]:
        return [path for _, path, _ in self.requests if path.endswith("/activity")]


@pytest.fixture
def sent(api: Api) -> Iterator[Sent]:
    recorder = Sent()
    hooks = api.client.event_hooks
    api.client.event_hooks = {"request": [recorder], "response": []}
    try:
        yield recorder
    finally:
        api.client.event_hooks = hooks


@pytest.fixture
def ui(api: Api, sent: Sent) -> AppTest:
    """The app, not yet run, talking to the in-process API with the UI's client token."""
    del sent  # recording starts before the app's first request
    app = AppTest.from_file(MAIN, default_timeout=TIMEOUT)
    app.session_state[API_KEY] = ApiClient(api.client, token=lambda: api.token)
    return app


def sign_in(app: AppTest, employee_id: str) -> AppTest:
    """Pick the employee in the sidebar and press Sign in."""
    app.run()
    app.sidebar.selectbox(key="sign_in.employee").select(employee_id).run()
    app.sidebar.button(key="sign_in.submit").click().run()
    assert not app.exception, app.exception
    return app


def say(app: AppTest, text: str) -> AppTest:
    app.chat_input[0].set_value(text).run()
    assert not app.exception, app.exception
    return app


def texts(app: AppTest) -> list[str]:
    return [t.value for t in app.text]


def button(app: AppTest, label: str) -> Any:
    """The last enabled button with this label (the newest card's)."""
    found = [b for b in app.main.button if b.label == label and not b.disabled]
    assert found, f"no enabled {label!r} button in {[b.label for b in app.main.button]}"
    return found[-1]
