"""The form and card actions with SQLite records, as ``make up`` runs them.

FastAPI runs sync routes in its threadpool, and SQLite objects can't cross threads, so
nothing the new routes use may hold the container's main-thread connection (PR #46). The
MCP server, the API's routes and the worker each reach the database on their own threads.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.config import Settings
from kestrel.domain.requests import RequestKind
from kestrel.factory import (
    build_client_token_issuer,
    build_container,
    build_service,
    build_tool_deps,
    open_checkpointer,
)
from kestrel.mcp_server.demo import seed_demo
from kestrel.worker.worker import Worker
from tests.live_mcp import ENVIRON, OFFLINE, ROOT, serving

MARCUS = "KES-1002"


@pytest.fixture(scope="module")
def stack(
    tmp_path_factory: pytest.TempPathFactory, spans: InMemorySpanExporter
) -> Iterator[tuple[TestClient, Any, Any]]:
    del spans  # the global tracer provider is set up first
    data_dir: Path = tmp_path_factory.mktemp("sqlite-api")
    environ = {"KESTREL_DATA_DIR": str(data_dir), **OFFLINE, "KESTREL_RECORDS": "sqlite"}
    settings = Settings.from_env(environ, ROOT)
    with build_container(settings, environ={}) as container:
        demo = seed_demo(container.conversations, container.ticketing)
        with (
            serving(container, build_tool_deps(container), demo) as running,
            open_checkpointer(settings) as checkpointer,
        ):
            service = build_service(
                container, mcp_url=running.url, environ=ENVIRON, checkpointer=checkpointer
            )
            with TestClient(service.app) as client:
                yield client, container, service


def test_a_form_then_a_ticket_from_its_card(stack: tuple[TestClient, Any, Any]) -> None:
    client, container, service = stack
    token = build_client_token_issuer(ENVIRON)(client_id="kestrel-ui")
    headers = {"Authorization": f"Bearer {token}"}
    started = client.post("/v1/conversations", json={"employee_id": MARCUS}, headers=headers)
    conversation = started.json()["conversation_id"]
    line = {"item_id": "LAP-14-STD", "quantity": 1, "replacement": True}

    received = client.post(
        f"/v1/conversations/{conversation}/requests",
        json={"idempotency_key": "sqlite-form", "lines": [line], "delivery": "office"},
        headers=headers,
    )
    assert received.status_code == 200, received.text
    number = received.json()["request_number"]
    worker = Worker(
        queue=container.queue,
        handlers=service.handlers,
        owner="test-worker",
        lease_for=timedelta(seconds=60),
        concurrency=1,
    )
    while worker.run_once() is not None:
        pass
    card = client.get(f"/v1/conversations/{conversation}/requests/{number}", headers=headers)
    assert card.json()["type"] == "awaiting_signoff", card.text
    ticket = client.post(
        f"/v1/conversations/{conversation}/actions",
        json={
            "card_id": card.json()["card_id"],
            "action_id": "open_diagnostic_ticket",
            "request_number": number,
            "idempotency_key": "sqlite-ticket",
        },
        headers=headers,
    )

    assert ticket.status_code == 200, ticket.text
    with container.records.reading() as records:
        opened = records.requests.get(ticket.json()["request_number"])
    assert opened is not None and opened.kind is RequestKind.DIAGNOSTIC
    assert opened.asset_tag == "KA-0003"
