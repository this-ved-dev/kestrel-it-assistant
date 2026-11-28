"""``python -m kestrel.mcp_server`` as its own process: localhost only, memory demo data for CI.

This is how the Inspector checks and ``make up`` run it. Demo data (two bound conversations
and one request each) is only allowed with memory records, so it never touches the real
database.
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

from kestrel.mcp_server.auth import READ_ROLE

from .conftest import ENVIRON, OFFLINE, free_port

ROOT = Path(__file__).resolve().parents[2]
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


def env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "KESTREL_DOTENV": "/nonexistent",
        "KESTREL_DATA_DIR": str(tmp_path),
        **ENVIRON,
        **OFFLINE,
        **extra,
    }


def start(tmp_path: Path, *args: str, **extra: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "kestrel.mcp_server", *args],
        cwd=ROOT,
        env=env(tmp_path, **extra),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def tools_list(port: int, token: str) -> list[str]:
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": ENVELOPE}}
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/list",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (localhost)
        raw = response.read().decode()
    payload = raw.split("data:", 1)[1] if raw.lstrip().startswith("event:") else raw
    return [t["name"] for t in json.loads(payload)["result"]["tools"]]


def wait_for(port: int, process: subprocess.Popen[str], timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(process.stdout.read() if process.stdout else "exited")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/mcp", timeout=1)  # noqa: S310
        except urllib.error.HTTPError:
            return  # it answered (401 without a token)
        except OSError:
            time.sleep(0.2)
    raise AssertionError("the server did not start")


def test_serves_demo_data_on_localhost_with_memory_records(tmp_path: Path) -> None:
    from kestrel.factory import build_token_issuer
    from kestrel.mcp_server.tools import TOOL_NAMES

    port = free_port()
    process = start(tmp_path, "--port", str(port), "--demo-data")
    try:
        wait_for(port, process)
        token = build_token_issuer(ENVIRON)(subject="ci", roles=[READ_ROLE])
        assert set(tools_list(port, token)) == set(TOOL_NAMES)
    finally:
        process.terminate()
        output = process.communicate(timeout=20)[0]

    assert f"127.0.0.1:{port}" in output
    assert "Phoenix" not in output  # ADR 0037: the server stores no spans
    assert "KESTREL_MCP_SIGNING_KEY" not in output.replace("KESTREL_MCP_SIGNING_KEY not", "")


def test_demo_data_is_refused_with_sqlite_records(tmp_path: Path) -> None:
    process = start(tmp_path, "--demo-data", KESTREL_RECORDS="sqlite")
    output = process.communicate(timeout=60)[0]

    assert process.returncode == 2
    assert "--demo-data needs KESTREL_RECORDS=memory" in output


def test_there_is_no_option_to_listen_beyond_localhost(tmp_path: Path) -> None:
    process = start(tmp_path, "--host", "0.0.0.0")
    output = process.communicate(timeout=60)[0]

    assert process.returncode == 2
    assert "unrecognized arguments: --host" in output


def test_a_missing_signing_key_stops_it_before_it_listens(tmp_path: Path) -> None:
    process = start(tmp_path, "--port", str(free_port()), KESTREL_MCP_SIGNING_KEY="")
    output = process.communicate(timeout=60)[0]

    assert process.returncode == 1
    assert "KESTREL_MCP_SIGNING_KEY not set" in output


def test_a_sigterm_still_flushes_spans_before_exiting(tmp_path: Path) -> None:
    """Uvicorn re-raises SIGTERM after its graceful shutdown; we must flush before dying."""
    port = free_port()
    process = start(tmp_path, "--port", str(port), "--demo-data")
    wait_for(port, process)

    process.send_signal(signal.SIGTERM)
    output = process.communicate(timeout=30)[0]

    assert process.returncode == 0, output
    assert "Kestrel MCP server stopped" in output


def test_the_server_starts_no_tracing() -> None:
    """ADR 0037: its spans would all be dropped; the clients' ``mcp.call`` spans are kept."""
    source = (ROOT / "src" / "kestrel" / "mcp_server" / "server.py").read_text(encoding="utf-8")

    assert "start_tracing" not in source and "project_for" not in source
