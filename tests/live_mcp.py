"""A real MCP server on localhost for each test module that asks for ``mcp``.

Memory records, fake models, local tokens.

The server runs under uvicorn on a free port in a background thread, and tests talk to it
over streamable HTTP with the official client, so auth, schemas and trace propagation are
exercised exactly as the agent will use them. Spans go to one in-memory exporter on the
global tracer provider, which the MCP SDK's own spans use.
"""

from __future__ import annotations

import asyncio
import base64
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp_types import CallToolResult, Tool
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.memory.traces import InMemoryTraceStore
from kestrel.config import Settings
from kestrel.factory import (
    Container,
    build_container,
    build_token_issuer,
    build_token_verifier,
    build_tool_deps,
)
from kestrel.mcp_server.auth import READ_ROLE
from kestrel.mcp_server.demo import DemoIds, seed_demo
from kestrel.mcp_server.server import build_server
from kestrel.ports.traces import TraceStore
from kestrel.telemetry.redaction import RedactingSpanExporter
from kestrel.telemetry.setup import CorrelationSpanProcessor
from kestrel.telemetry.store import StoringSpanExporter

ROOT = Path(__file__).resolve().parents[1]
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()  # a throwaway test key
ENVIRON = {"KESTREL_MCP_SIGNING_KEY": KEY}
OFFLINE = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RECORDS": "memory",
    "KESTREL_VECTOR_STORE": "memory",
    "KESTREL_RETRIEVAL_MODELS": "fake",
    "KESTREL_AS_OF": "2026-11-27",
}


def _global_provider() -> TracerProvider:
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        provider.add_span_processor(CorrelationSpanProcessor("test"))
        trace.set_tracer_provider(provider)
    return provider


@pytest.fixture(scope="session")
def spans() -> InMemorySpanExporter:
    """One exporter on the global provider (the MCP SDK traces through the global one)."""
    exporter = InMemorySpanExporter()
    _global_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


# One storing exporter on the global provider, pointed at the store of the test using it,
# as each process's ``factory.start_tracing`` points it at its container's store.
_STORING = StoringSpanExporter(InMemoryTraceStore())
_storing_on: list[TracerProvider] = []


def store_spans_in(store: TraceStore) -> None:
    """Send the global provider's spans (redacted) to ``store`` from now on."""
    provider = _global_provider()
    if provider not in _storing_on:
        provider.add_span_processor(SimpleSpanProcessor(RedactingSpanExporter(_STORING)))
        _storing_on.append(provider)
    _STORING.store = store


@dataclass
class Running:
    """A started server and what tests need to reach it."""

    url: str
    demo: DemoIds
    container: Container

    def token(self, *roles: str, **kwargs: Any) -> str:
        issue = build_token_issuer(ENVIRON)
        return str(issue(subject=kwargs.pop("subject", "kestrel-agent"), roles=roles, **kwargs))

    def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        roles: tuple[str, ...] = (READ_ROLE,),
        meta: dict[str, Any] | None = None,
        subject: str = "kestrel-agent",
    ) -> CallToolResult:
        """Call a tool with the official client and return the raw result."""

        async def go() -> CallToolResult:
            headers = {"Authorization": f"Bearer {self.token(*roles, subject=subject)}"}
            async with (
                create_mcp_http_client(headers=headers) as http,
                Client(streamable_http_client(self.url, http_client=http)) as client,
            ):
                return await client.call_tool(tool, arguments, meta=meta)  # type: ignore[arg-type]

        return asyncio.run(go())

    def tools(self) -> list[Tool]:
        async def go() -> list[Tool]:
            headers = {"Authorization": f"Bearer {self.token(READ_ROLE)}"}
            async with (
                create_mcp_http_client(headers=headers) as http,
                Client(streamable_http_client(self.url, http_client=http)) as client,
            ):
                return list((await client.list_tools()).tools)

        return asyncio.run(go())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def serving(container: Container, deps: Any, demo: DemoIds) -> Iterator[Running]:
    """Run an MCP server for ``container`` with these tool deps on a free port."""
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    server = build_server(deps, build_token_verifier(ENVIRON), base_url=base_url)
    config = uvicorn.Config(
        server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning"
    )
    runner = uvicorn.Server(config)
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the MCP server did not start")
        time.sleep(0.02)
    try:
        yield Running(url=f"{base_url}/mcp", demo=demo, container=container)
    finally:
        runner.should_exit = True
        thread.join(10)


@pytest.fixture(scope="module")
def mcp(tmp_path_factory: pytest.TempPathFactory, spans: InMemorySpanExporter) -> Iterator[Running]:
    data_dir = tmp_path_factory.mktemp("mcp")
    settings = Settings.from_env({"KESTREL_DATA_DIR": str(data_dir), **OFFLINE}, ROOT)
    with build_container(settings, environ={}) as container:
        demo = seed_demo(container.conversations, container.ticketing)
        with serving(container, build_tool_deps(container), demo) as running:
            yield running


def text(result: CallToolResult) -> str:
    return " ".join(getattr(block, "text", "") for block in result.content)
