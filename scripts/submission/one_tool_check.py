"""The smallest MCP server and client that work: one tool, streamable HTTP, localhost.

Usage::

    uv run python scripts/submission/one_tool_check.py

It starts an MCP server with a single tool, ``get_role_bundle``, which reads one role
bundle from ``policy/entitlements.yaml``. It connects to the server with the official MCP
client over streamable HTTP, lists the tools, calls the tool once with a known bundle and
once with an unknown one, and prints what came back. It exits 0 only if the tool listing
and both calls behave as expected. It needs no keys and makes no model calls.

This is the "minimal one-tool server and client" check (submission step 3). It was written
after the full server (``kestrel.mcp_server``), so it shows that the transport and SDK work
end to end, not when that was first checked.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
import yaml
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[2]
ENTITLEMENTS = ROOT / "policy" / "entitlements.yaml"


def build_one_tool_server() -> MCPServer:
    """An MCP server with one read-only tool and no auth (localhost only)."""
    bundles: dict[str, Any] = yaml.safe_load(ENTITLEMENTS.read_text())["bundles"]
    server = MCPServer("kestrel-one-tool-check", version="0.0.1")

    @server.tool()
    def get_role_bundle(bundle_id: str) -> dict[str, Any]:
        """The equipment a role bundle allows, from the structured entitlements."""
        if bundle_id not in bundles:
            raise ToolError(f"[not_found] no bundle {bundle_id!r}")
        bundle = bundles[bundle_id]
        return {
            "bundle_id": bundle_id,
            "name": bundle["name"],
            "clause": bundle["clause"],
            "allowances": bundle["allowances"],
        }

    return server


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _exercise(url: str) -> list[tuple[str, bool, str]]:
    """List the tools and call the one tool twice. Returns (check, passed, detail)."""
    checks: list[tuple[str, bool, str]] = []
    async with Client(streamable_http_client(url)) as client:
        tools = (await client.list_tools()).tools
        names = [t.name for t in tools]
        checks.append(
            ("tools/list returns exactly one tool", names == ["get_role_bundle"], str(names))
        )
        ok = await client.call_tool("get_role_bundle", {"bundle_id": "engineering"})
        body = ok.structured_content or {}
        checks.append(
            (
                "tools/call get_role_bundle(engineering)",
                not ok.is_error and body.get("bundle_id") == "engineering",
                json.dumps(body, sort_keys=True)[:300],
            )
        )
        bad = await client.call_tool("get_role_bundle", {"bundle_id": "astronaut"})
        text = " ".join(getattr(c, "text", "") for c in bad.content)
        checks.append(
            (
                "tools/call get_role_bundle(astronaut) is a tool error",
                bool(bad.is_error) and "[not_found]" in text,
                text,
            )
        )
    return checks


def main() -> int:
    logging.disable(logging.INFO)  # keep the SDK's per-request INFO lines out of the output
    port = _free_port()
    url = f"http://127.0.0.1:{port}/mcp"
    server = build_one_tool_server()
    runner = uvicorn.Server(
        uvicorn.Config(
            server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=runner.run, daemon=True)
    print(f"$ one_tool_check  ({datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC)")
    print(f"MCP SDK server 'kestrel-one-tool-check' starting on {url}")
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started:
        if time.monotonic() > deadline:
            print("FAIL: the server did not start", file=sys.stderr)
            return 1
        time.sleep(0.02)
    print("server started; connecting with the official MCP client (streamable HTTP)")
    try:
        checks = asyncio.run(_exercise(url))
    finally:
        runner.should_exit = True
        thread.join(10)
    for name, passed, detail in checks:
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
        print(f"       -> {detail}")
    failed = [name for name, passed, _ in checks if not passed]
    print(f"{len(checks) - len(failed)}/{len(checks)} checks passed; server stopped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
