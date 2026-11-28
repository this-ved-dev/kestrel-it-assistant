"""``python -m kestrel.worker``: lease queued decision runs and run them (ADR 0018).

``make up`` runs it with no arguments (``scripts/dev.py``, ADR 0030). The handlers are the
ones ``factory.build_service`` wires (``decide:<request number>`` jobs), and the queue's
lease time and concurrency come from ``config/app.yaml``. Its tools call the MCP server at
``--mcp-url`` (``http://127.0.0.1:8765/mcp`` by default), which must be on 127.0.0.1:
every call carries a token signed here.

**Stopping.** On SIGTERM or Ctrl-C it stops leasing, lets the job it is running finish
(complete or fail it, as usual), flushes spans and exits 0. A second signal exits at once
without finishing: the lease then lapses after ``queue.lease_s`` and another worker takes
the job over as a new attempt, which is safe because handlers are idempotent.

Like the API, it calls models, so its container is built with the real environment and the
Foundry key is read only in ``factory.build_model_provider``.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import FrameType

from kestrel.worker.worker import Worker

NAME = "Kestrel worker"


def serve(
    worker: Worker,
    *,
    stop_requested: Callable[[], bool],
    poll_s: float = 0.2,
    idle_s: float = 0.5,
) -> int:
    """Run ``worker`` until ``stop_requested()``, then let its current job finish.

    The loop runs in a daemon thread; this thread only polls. A signal handler can then
    just set a flag (setting a ``threading.Event`` inside a handler can deadlock).

    Returns:
        0 after a requested stop, 1 if the worker loop itself died.
    """
    stop = threading.Event()
    died: list[BaseException] = []

    def loop() -> None:
        try:
            worker.run(stop, idle_s=idle_s)
        except BaseException as exc:  # noqa: BLE001 - reported below, and the process exits 1
            died.append(exc)

    thread = threading.Thread(target=loop, name="kestrel-worker", daemon=True)
    thread.start()
    while thread.is_alive() and not stop_requested():
        time.sleep(poll_s)
    stop.set()
    thread.join()
    if died:
        print(f"worker loop stopped: {type(died[0]).__name__}: {died[0]}", flush=True)
        return 1
    return 0


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Run the worker until a signal stops it."""
    from kestrel.errors import ConfigurationError
    from kestrel.factory import LOOPBACK, loopback_url
    from kestrel.mcp_server.server import DEFAULT_PORT as MCP_PORT
    from kestrel.mcp_server.server import PATH as MCP_PATH

    parser = argparse.ArgumentParser(prog="python -m kestrel.worker")
    parser.add_argument(
        "--mcp-url",
        default=f"http://{LOOPBACK}:{MCP_PORT}{MCP_PATH}",
        help="the MCP server's URL, on 127.0.0.1",
    )
    args = parser.parse_args(argv)
    try:
        mcp_url = loopback_url(args.mcp_url)
    except ConfigurationError as exc:
        parser.error(f"--mcp-url {exc}")

    root = Path(__file__).resolve().parents[3]
    from dotenv import load_dotenv

    load_dotenv(os.environ.get("KESTREL_DOTENV") or root / ".env")
    env = os.environ if environ is None else environ

    from opentelemetry.sdk.trace import TracerProvider

    from kestrel.config import Settings
    from kestrel.factory import build_container, build_service, open_checkpointer, start_tracing

    try:
        settings = Settings.from_env(env, root)
    except ConfigurationError as exc:
        print(f"worker failed: {exc}", file=sys.stderr)
        return 1
    signals: list[int] = []

    def on_signal(signum: int, frame: FrameType | None) -> None:
        if signals:
            raise SystemExit(1)  # a second signal: leave now; the lease lapses
        signals.append(signum)
        print(f"{NAME}: {signal.Signals(signum).name}, finishing the current job", flush=True)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    provider: TracerProvider | None = None
    code = 0
    try:
        with (
            build_container(settings, environ=env) as container,
            open_checkpointer(settings) as checkpointer,
        ):
            provider = start_tracing(settings, container.traces)
            service = build_service(
                container, mcp_url=mcp_url, environ=env, checkpointer=checkpointer
            )
            queue = container.app.queue
            worker = Worker(
                queue=container.queue,
                handlers=service.handlers,
                owner=f"worker-{socket.gethostname()}-{os.getpid()}",
                lease_for=queue.lease_for,
                concurrency=queue.concurrency,
            )
            if settings.records == "memory":
                print(
                    "warning: memory records are this process's own, so this worker sees "
                    "only its own queue; use KESTREL_RECORDS=sqlite to share it",
                    flush=True,
                )
            print(
                f"{NAME} started as {worker.owner} ({settings.records} records, "
                f"{settings.llm_provider} model, {', '.join(sorted(service.handlers))} jobs, "
                f"tools at {mcp_url})",
                flush=True,
            )
            code = serve(worker, stop_requested=lambda: bool(signals))
    except ConfigurationError as exc:
        print(f"worker failed: {exc}", file=sys.stderr)
        code = 1
    except (SystemExit, KeyboardInterrupt):
        code = 1
    finally:
        if provider is not None:
            provider.shutdown()  # flushes the last batch of spans
        print(f"{NAME} stopped", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
