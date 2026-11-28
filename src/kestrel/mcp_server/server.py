"""The MCP server: tools over streamable HTTP on localhost, behind local tokens (ADR 0016).

Run it with ``uv run python -m kestrel.mcp_server`` (port 8765). It listens on 127.0.0.1
only; there is no option to listen elsewhere. Every request needs a bearer token (see
:mod:`kestrel.mcp_server.auth`). It stores no spans: the API's and the worker's
``mcp.call`` spans already hold each tool's arguments and result (ADR 0037). The server
calls no model: its container is built without one, so it starts with any
``KESTREL_LLM_PROVIDER`` and never holds the Foundry key.
"""

from __future__ import annotations

from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import AnyHttpUrl

from kestrel.mcp_server.tools import ToolDeps, build_tools

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
PATH = "/mcp"
INSTRUCTIONS = (
    "Kestrel's IT equipment records and policy. Tools are scoped by conversation or request "
    "ID; the server resolves the employee itself. Read tools need Tools.Read, write tools "
    "Decisions.Write. Errors start with a code in brackets, e.g. [not_found]."
)


def build_server(deps: ToolDeps, verifier: TokenVerifier, *, base_url: str) -> MCPServer:
    """The server with every tool, checking tokens with ``verifier``.

    Args:
        deps: What the tools use, from :func:`kestrel.factory.build_tool_deps`.
        verifier: Checks each request's bearer token.
        base_url: Where it listens, e.g. ``http://127.0.0.1:8765``. Published in the OAuth
            protected-resource metadata; the token's audience is checked by the verifier.
    """
    return MCPServer(
        "kestrel-it-equipment",
        instructions=INSTRUCTIONS,
        version="0.1.0",
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(base_url),
            resource_server_url=AnyHttpUrl(f"{base_url}{PATH}"),
            validate_token_resource=False,
        ),
        tools=build_tools(deps),
    )
