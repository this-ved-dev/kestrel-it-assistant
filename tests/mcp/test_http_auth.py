"""Auth at the HTTP boundary: every request needs a valid token, or it gets 401 (brief 4.4).

These go straight to the endpoint with ``urllib``, so they test the server, not a client.
Missing roles are a tool-level error instead (see ``test_tools.py``), because each tool needs
a different role.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

import pytest

from kestrel.mcp_server.auth import READ_ROLE

from .conftest import Running

# The 2026-07-28 protocol is stateless: every request carries its version and capabilities.
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}
BODY = json.dumps(
    {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": ENVELOPE}}
).encode()


def post(mcp: Running, authorization: str | None) -> int:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
    }
    if authorization is not None:
        headers["Authorization"] = authorization
    request = urllib.request.Request(mcp.url, data=BODY, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (localhost)
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def test_no_token(mcp: Running) -> None:
    assert post(mcp, None) == 401


@pytest.mark.parametrize("header", ["Bearer", "Bearer not-a-token", "Basic dXNlcjpwYXNz"])
def test_a_malformed_token(mcp: Running, header: str) -> None:
    assert post(mcp, header) == 401


def test_an_expired_token(mcp: Running) -> None:
    token = mcp.token(READ_ROLE, now=datetime.now(UTC) - timedelta(hours=1))

    assert post(mcp, f"Bearer {token}") == 401


def test_a_token_for_another_audience(mcp: Running) -> None:
    token = mcp.token(READ_ROLE, audience="some-other-server")

    assert post(mcp, f"Bearer {token}") == 401


def test_a_token_for_another_issuer(mcp: Running) -> None:
    token = mcp.token(READ_ROLE, issuer="someone-else")

    assert post(mcp, f"Bearer {token}") == 401


def test_a_valid_token_gets_through(mcp: Running) -> None:
    assert post(mcp, f"Bearer {mcp.token(READ_ROLE)}") == 200
