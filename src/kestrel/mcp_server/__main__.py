"""``python -m kestrel.mcp_server [--port 8765]``: the four tools over streamable HTTP.

It listens on 127.0.0.1 only, with no option to listen elsewhere. Every MCP request needs
a bearer token signed with ``KESTREL_MCP_SIGNING_KEY`` (:mod:`kestrel.mcp_server.auth`);
``/healthz`` needs none and returns no data. The process builds no model and no vector
index, so it never holds the Foundry key. SIGTERM stops it cleanly.
"""

import argparse
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from types import FrameType

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Serve until stopped. Returns 1 if the configuration is invalid."""
    parser = argparse.ArgumentParser(prog="python -m kestrel.mcp_server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[3]

    from dotenv import load_dotenv

    load_dotenv(os.environ.get("KESTREL_DOTENV") or root / ".env")
    env = os.environ if environ is None else environ

    from kestrel.logs import configure_logging

    configure_logging(env.get("KESTREL_LOG_LEVEL", "INFO"))

    import uvicorn

    from kestrel.config import Settings
    from kestrel.errors import ConfigurationError
    from kestrel.factory import build_equipment_functions, build_token_verifier
    from kestrel.mcp_server.server import PATH, build_equipment_server

    base_url = f"http://{HOST}:{args.port}"
    try:
        settings = Settings.from_env(env, root)
        server = build_equipment_server(
            build_equipment_functions(settings), build_token_verifier(env), base_url=base_url
        )
    except ConfigurationError as exc:
        print(f"mcp server failed: {exc}", file=sys.stderr)
        return 1
    # uvicorn shuts down gracefully on SIGTERM, then re-raises it. With the default handler
    # that kills the process before the finally block runs, so make it unwind instead.
    signal.signal(signal.SIGTERM, _exit_on_signal)
    try:
        print(f"Kestrel MCP server (four tools) on {base_url}{PATH}", flush=True)
        uvicorn.run(server.streamable_http_app(), host=HOST, port=args.port, log_level="warning")
    except (SystemExit, KeyboardInterrupt):
        pass
    finally:
        print("Kestrel MCP server stopped", flush=True)
    return 0


def _exit_on_signal(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


if __name__ == "__main__":
    sys.exit(main())
