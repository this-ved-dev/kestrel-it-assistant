"""``python -m kestrel.api``: the Conversation API as its own process, on 127.0.0.1 only.

This is how ``make up`` runs it (``scripts/dev.py``). The smoke test starts it with the
fake model and memory records on a free port, calls a route with a client token, and
stops it with SIGTERM, which must still flush spans and exit 0.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from kestrel.factory import build_client_token_issuer
from tests.live_mcp import ENVIRON, OFFLINE, free_port

ROOT = Path(__file__).resolve().parents[2]


def env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "KESTREL_DOTENV": "/nonexistent",  # never the real .env or its keys
        "KESTREL_DATA_DIR": str(tmp_path),
        **ENVIRON,
        **OFFLINE,
        **extra,
    }


def start(tmp_path: Path, *args: str, **extra: str) -> tuple[subprocess.Popen[bytes], Path]:
    log = tmp_path / "api.log"
    with log.open("wb") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "kestrel.api", *args],
            cwd=ROOT,
            env=env(tmp_path, **extra),
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    return process, log


def finish(process: subprocess.Popen[bytes], log: Path, timeout: float = 60) -> str:
    process.wait(timeout=timeout)
    return log.read_text(encoding="utf-8")


def call(port: int, path: str, body: dict[str, Any] | None, token: str | None) -> tuple[int, Any]:
    """POST ``body`` as JSON, or GET when it is None."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
        method="GET" if body is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (localhost)
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw  # e.g. uvicorn's plain "Internal Server Error"


def wait_for(port: int, process: subprocess.Popen[bytes], log: Path, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(log.read_text(encoding="utf-8"))
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/x", timeout=1)  # noqa: S310
        except urllib.error.HTTPError:
            return  # it answered (401 without a token)
        except OSError:
            time.sleep(0.2)
    raise AssertionError("the API did not start")


@pytest.mark.parametrize("records", ["memory", "sqlite"])
def test_serves_routes_with_a_client_token_and_stops_on_sigterm(
    tmp_path: Path, records: str
) -> None:
    """Routes run in FastAPI's threadpool, so SQLite records must not share one connection."""
    port = free_port()
    process, log = start(
        tmp_path, "--host", "127.0.0.1", "--port", str(port), KESTREL_RECORDS=records
    )
    try:
        wait_for(port, process, log)
        token = build_client_token_issuer(ENVIRON)(client_id="kestrel-ui")

        refused, _ = call(port, "/v1/conversations", {"employee_id": "KES-1001"}, None)
        status, body = call(port, "/v1/conversations", {"employee_id": "KES-1001"}, token)
        conversation = body.get("conversation_id") if isinstance(body, dict) else None
        policy = call(port, f"/v1/conversations/{conversation}/policy", None, token)
    finally:
        process.send_signal(signal.SIGTERM)
        output = finish(process, log, timeout=30)

    assert refused == 401
    assert status == 201, output
    assert policy[0] == 200, output
    assert policy[1]["sections"]
    assert process.returncode == 0, output
    assert f"http://127.0.0.1:{port}" in output
    assert "Phoenix" not in output  # ADR 0037: spans go to the trace store
    assert (tmp_path / "traces.db").exists() == (records == "sqlite")
    assert "Kestrel Conversation API stopped" in output


def test_refuses_a_host_other_than_loopback(tmp_path: Path) -> None:
    for host in ("0.0.0.0", "::", "192.168.1.10", "localhost.example.com"):
        process, log = start(tmp_path, "--host", host, "--port", str(free_port()))
        output = finish(process, log)

        assert process.returncode == 2, output
        assert "127.0.0.1" in output


def test_refuses_an_mcp_server_beyond_loopback(tmp_path: Path) -> None:
    """The API signs agent tokens for every tool call; they never leave this machine."""
    process, log = start(tmp_path, "--mcp-url", "http://mcp.example.com:8765/mcp")
    output = finish(process, log)

    assert process.returncode == 2, output
    assert "--mcp-url" in output


def test_the_foundry_provider_without_a_key_stops_it_before_it_listens(tmp_path: Path) -> None:
    process, log = start(
        tmp_path,
        "--port",
        str(free_port()),
        KESTREL_LLM_PROVIDER="foundry",
        ANTHROPIC_FOUNDRY_API_KEY="",
        ANTHROPIC_FOUNDRY_RESOURCE="",
    )
    output = finish(process, log)

    assert process.returncode == 1, output
    assert "ANTHROPIC_FOUNDRY_API_KEY" in output and "not set" in output
