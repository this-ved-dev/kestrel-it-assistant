"""``python -m kestrel.api``: the Conversation API under uvicorn, on 127.0.0.1 only.

``make up`` runs it as ``python -m kestrel.api --host 127.0.0.1 --port 8766``
(``scripts/dev.py``, ADR 0030). ``--host`` accepts only ``127.0.0.1``, and ``--mcp-url``
(the MCP server the agent's tools call, ``http://127.0.0.1:8765/mcp`` by default) must be
on 127.0.0.1 too, since every tool call carries a token signed here.

The app, both graphs and the worker's handlers come from ``factory.build_service``, the
only composition root. This process calls models, so it builds its container with the
real environment: the Foundry key is read in ``factory.build_model_provider`` and nowhere
else. Spans go to the trace store the Activity panel reads (ADR 0037), and the last
batch is written on SIGTERM. FastAPI's own telemetry stays off (``api.app``).
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from types import FrameType

DEFAULT_PORT = 8766
NAME = "Kestrel Conversation API"


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Start the API; returns only when it stops."""
    from kestrel.factory import LOOPBACK
    from kestrel.mcp_server.server import DEFAULT_PORT as MCP_PORT
    from kestrel.mcp_server.server import PATH as MCP_PATH

    parser = argparse.ArgumentParser(prog="python -m kestrel.api")
    parser.add_argument("--host", default=LOOPBACK, help=f"only {LOOPBACK} is accepted")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--mcp-url",
        default=f"http://{LOOPBACK}:{MCP_PORT}{MCP_PATH}",
        help="the MCP server's URL, on 127.0.0.1",
    )
    args = parser.parse_args(argv)
    if args.host != LOOPBACK:
        parser.error(f"--host must be {LOOPBACK}: the API never listens beyond this machine")

    from kestrel.errors import ConfigurationError
    from kestrel.factory import loopback_url

    try:
        mcp_url = loopback_url(args.mcp_url)
    except ConfigurationError as exc:
        parser.error(f"--mcp-url {exc}")

    root = Path(__file__).resolve().parents[3]
    from dotenv import load_dotenv

    load_dotenv(os.environ.get("KESTREL_DOTENV") or root / ".env")
    env = os.environ if environ is None else environ

    import uvicorn
    from opentelemetry.sdk.trace import TracerProvider

    from kestrel.config import Settings
    from kestrel.factory import build_container, build_service, open_checkpointer, start_tracing

    try:
        settings = Settings.from_env(env, root)
    except ConfigurationError as exc:
        print(f"api failed: {exc}", file=sys.stderr)
        return 1
    provider: TracerProvider | None = None
    base_url = f"http://{LOOPBACK}:{args.port}"
    # uvicorn shuts down gracefully on SIGTERM, then re-raises it. With the default handler
    # that kills the process before the spans are flushed, so make it unwind instead.
    signal.signal(signal.SIGTERM, _exit_on_signal)
    try:
        with (
            build_container(settings, environ=env) as container,
            open_checkpointer(settings) as checkpointer,
        ):
            provider = start_tracing(settings, container.traces)
            service = build_service(
                container, mcp_url=mcp_url, environ=env, checkpointer=checkpointer
            )
            if settings.records == "memory":
                print(
                    "warning: memory records are this process's own; the MCP server, the "
                    "worker and the API share records only with KESTREL_RECORDS=sqlite",
                    flush=True,
                )
            print(
                f"{NAME} on {base_url} ({settings.records} records, "
                f"{settings.llm_provider} model, tools at {mcp_url})",
                flush=True,
            )
            uvicorn.run(service.app, host=LOOPBACK, port=args.port, log_level="warning")
    except ConfigurationError as exc:
        print(f"api failed: {exc}", file=sys.stderr)
        return 1
    except (SystemExit, KeyboardInterrupt):
        pass
    finally:
        if provider is not None:
            provider.shutdown()  # writes the last batch of spans
        print(f"{NAME} stopped", flush=True)
    return 0


def _exit_on_signal(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


if __name__ == "__main__":
    sys.exit(main())
