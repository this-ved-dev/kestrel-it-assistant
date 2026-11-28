"""The MCP server: tools over streamable HTTP on localhost, behind local tokens (ADR 0016).

Run it with ``uv run python -m kestrel.mcp_server`` (port 8765). It listens on 127.0.0.1
only; there is no option to listen elsewhere. Every request needs a bearer token (see
:mod:`kestrel.mcp_server.auth`). Spans go to Phoenix through the global tracer provider,
which the MCP SDK's own client and server spans use. The project is
``kestrel-<KESTREL_ENV>`` (``kestrel-local`` by default). If Phoenix is down the server
starts anyway, with a warning. The server calls no model: its container is built
without one, so it starts with any ``KESTREL_LLM_PROVIDER`` and never holds the Foundry key.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from types import FrameType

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


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Start the server; returns only when it stops."""
    parser = argparse.ArgumentParser(prog="python -m kestrel.mcp_server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--demo-data",
        action="store_true",
        help="bind two demo conversations with a request each (memory records only)",
    )
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[3]
    from dotenv import load_dotenv

    load_dotenv(os.environ.get("KESTREL_DOTENV") or root / ".env")
    env = os.environ if environ is None else environ

    import uvicorn
    from opentelemetry import trace

    from kestrel.config import Settings
    from kestrel.errors import ConfigurationError
    from kestrel.factory import build_container, build_token_verifier, build_tool_deps
    from kestrel.mcp_server.demo import seed_demo
    from kestrel.telemetry.setup import build_tracer_provider, phoenix_is_reachable

    try:
        settings = Settings.from_env(env, root)
        if args.demo_data and settings.records != "memory":
            parser.error("--demo-data needs KESTREL_RECORDS=memory")
        verifier = build_token_verifier(env)
    except ConfigurationError as exc:
        print(f"mcp server failed: {exc}", file=sys.stderr)
        return 1
    provider = None
    if phoenix_is_reachable(settings.phoenix_url):
        provider = build_tracer_provider(
            project_name=project_for(settings.env),
            environment=settings.env,
            endpoint=f"{settings.phoenix_url}/v1/traces",
        )
        trace.set_tracer_provider(provider)
    else:
        print(f"warning: Phoenix is not reachable at {settings.phoenix_url}; not tracing")
    base_url = f"http://{HOST}:{args.port}"
    # uvicorn shuts down gracefully on SIGTERM, then re-raises it. With the default handler
    # that kills the process before the spans are flushed, so make it unwind instead.
    signal.signal(signal.SIGTERM, _exit_on_signal)
    try:
        # The tools call no model, so the container has none: no Foundry credential is
        # read or held here, whatever KESTREL_LLM_PROVIDER says.
        with build_container(settings, environ={}, with_model=False) as container:
            if args.demo_data:
                ids = seed_demo(container.conversations, container.ticketing)
                print(
                    f"demo data: conversations {ids.priya}, {ids.ethan}; "
                    f"requests {ids.priya_request}, {ids.ethan_request}",
                    flush=True,
                )
            server = build_server(build_tool_deps(container), verifier, base_url=base_url)
            print(
                f"Kestrel MCP server on {base_url}{PATH} ({settings.records} records)",
                flush=True,
            )
            uvicorn.run(
                server.streamable_http_app(), host=HOST, port=args.port, log_level="warning"
            )
    except (SystemExit, KeyboardInterrupt):
        pass
    finally:
        if provider is not None:
            provider.shutdown()  # flushes the last batch of spans
        print("Kestrel MCP server stopped", flush=True)
    return 0


def project_for(environment: str) -> str:
    """The Phoenix project for this environment: ``kestrel-local``, ``kestrel-test``, ..."""
    return f"kestrel-{environment}"


def _exit_on_signal(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(0)
