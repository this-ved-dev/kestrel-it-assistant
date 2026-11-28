"""``python -m kestrel.mcp_server``: the four tools as their own process."""

import asyncio
import base64
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from kestrel.mcp_server.auth import KEY_VARIABLE, READ_ROLE, issue_token

KEY = bytes(range(32))  # a throwaway test key


@pytest.fixture
def lab_server(tmp_path: Path) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    env = {
        "PATH": os.environ["PATH"],
        "KESTREL_DATA_DIR": str(tmp_path),
        "KESTREL_DOTENV": str(tmp_path / "no.env"),  # never the developer's .env
        "KESTREL_AS_OF": "2026-11-27",
        KEY_VARIABLE: base64.urlsafe_b64encode(KEY).decode().rstrip("="),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "kestrel.mcp_server", "--port", str(port)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30
    try:
        while True:
            assert process.poll() is None, process.communicate()[0]
            assert time.monotonic() < deadline, "the lab server did not start"
            try:
                httpx2.get(f"{base_url}/healthz", timeout=1)
                break
            except httpx2.TransportError:
                time.sleep(0.1)
        yield base_url
    finally:
        process.send_signal(signal.SIGTERM)
        output, _ = process.communicate(timeout=15)
        assert process.returncode == 0, output


def test_serves_the_four_tools(lab_server: str) -> None:
    token = issue_token(
        KEY, subject="kestrel-agent", roles=(READ_ROLE,), employee="KES-1001", request="REQ-1"
    )

    async def names() -> list[str]:
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=10) as http,
            Client(streamable_http_client(f"{lab_server}/mcp", http_client=http)) as client,
        ):
            return sorted(t.name for t in (await client.list_tools()).tools)

    assert asyncio.run(names()) == [
        "check_request_eligibility",
        "flag_for_human_review",
        "get_employee_info",
        "get_policy_limits",
    ]
    assert httpx2.get(f"{lab_server}/healthz", timeout=5).json() == {"status": "ok"}


def test_refuses_memory_records(tmp_path: Path) -> None:
    run = subprocess.run(
        [sys.executable, "-m", "kestrel.mcp_server"],
        env={
            "PATH": os.environ["PATH"],
            "KESTREL_DATA_DIR": str(tmp_path),
            "KESTREL_DOTENV": str(tmp_path / "no.env"),
            "KESTREL_RECORDS": "memory",
            KEY_VARIABLE: base64.urlsafe_b64encode(KEY).decode().rstrip("="),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert run.returncode != 0
    assert "KESTREL_RECORDS=sqlite" in run.stderr


def test_a_missing_signing_key_stops_it_before_it_listens(tmp_path: Path) -> None:
    run = subprocess.run(
        [sys.executable, "-m", "kestrel.mcp_server"],
        env={
            "PATH": os.environ["PATH"],
            "KESTREL_DATA_DIR": str(tmp_path),
            "KESTREL_DOTENV": str(tmp_path / "no.env"),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert run.returncode == 1
    assert "KESTREL_MCP_SIGNING_KEY not set" in run.stderr
    assert "on http" not in run.stdout
