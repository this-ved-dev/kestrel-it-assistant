"""The Conversation API against a live MCP server, the offline fake model and memory records."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kestrel.adapters.fake.model import FakeModel
from kestrel.factory import Service, build_client_token_issuer, build_service, open_checkpointer
from kestrel.worker.worker import Worker
from tests.live_mcp import ENVIRON, Running, store_spans_in


@dataclass
class Api:
    """A client with a valid UI token, plus what tests reach behind the API."""

    client: TestClient
    mcp: Running
    model: FakeModel
    service: Service
    token: str
    checkpointer: Any = None

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def start(self, employee_id: str) -> str:
        response = self.client.post(
            "/v1/conversations", json={"employee_id": employee_id}, headers=self.headers
        )
        assert response.status_code == 201, response.text
        return str(response.json()["conversation_id"])

    def turn(self, conversation: str, text: str, turn_id: str | None = None) -> dict[str, Any]:
        response = self.client.post(
            f"/v1/conversations/{conversation}/turns",
            json={"turn_id": turn_id or f"t-{len(text)}-{hash(text) & 0xFFFF}", "text": text},
            headers=self.headers,
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def submit(self, conversation: str, **body: Any) -> dict[str, Any]:
        response = self.client.post(
            f"/v1/conversations/{conversation}/submit", json=body, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def request(self, conversation: str, number: str) -> dict[str, Any]:
        response = self.client.get(
            f"/v1/conversations/{conversation}/requests/{number}", headers=self.headers
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def form(self, conversation: str, **body: Any) -> Any:
        """Send the request form (``POST .../requests``); the raw response."""
        return self.client.post(
            f"/v1/conversations/{conversation}/requests", json=body, headers=self.headers
        )

    def act(self, conversation: str, **body: Any) -> Any:
        """Press a card's button (``POST .../actions``); the raw response."""
        return self.client.post(
            f"/v1/conversations/{conversation}/actions", json=body, headers=self.headers
        )

    def reviewer(self, employee_id: str) -> str:
        response = self.client.post(
            "/v1/reviewer-sessions", json={"employee_id": employee_id}, headers=self.headers
        )
        assert response.status_code == 201, response.text
        return str(response.json()["session_id"])

    def review(self, session: str, number: str, action: str, note: str) -> Any:
        return self.client.post(
            f"/v1/reviewer-sessions/{session}/requests/{number}/review",
            json={"action": action, "note": note},
            headers=self.headers,
        )

    def activity(self, conversation: str, number: str | None = None) -> Any:
        """The conversation's Activity, or one request's (the raw response)."""
        path = f"/v1/conversations/{conversation}"
        path += f"/requests/{number}/activity" if number else "/activity"
        return self.client.get(path, headers=self.headers)

    def review_activity(self, session: str, number: str) -> Any:
        """A queued request's Activity, for a reviewer (the raw response)."""
        return self.client.get(
            f"/v1/reviewer-sessions/{session}/requests/{number}/activity", headers=self.headers
        )

    def work(self) -> None:
        """Run the queued decision runs, as the worker process would."""
        worker = Worker(
            queue=self.mcp.container.queue,
            handlers=self.service.handlers,
            owner="test-worker",
            lease_for=timedelta(seconds=60),
            concurrency=5,
        )
        while worker.run_once() is not None:
            pass


@pytest.fixture
def api(mcp: Running) -> Iterator[Api]:
    model = mcp.container.model_provider
    assert isinstance(model, FakeModel)
    model.calls.clear()
    store_spans_in(mcp.container.traces)
    with open_checkpointer(mcp.container.settings) as checkpointer:
        service = build_service(
            mcp.container, mcp_url=mcp.url, environ=ENVIRON, checkpointer=checkpointer
        )
        token = build_client_token_issuer(ENVIRON)(client_id="kestrel-ui")
        with TestClient(service.app) as client:
            yield Api(client, mcp, model, service, token, checkpointer)
