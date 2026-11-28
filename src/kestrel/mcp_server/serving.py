"""Serve the four tools over streamable HTTP in a background thread, on a free port.

For processes that run the server next to the app in one Python process: the submission
script and the tests. The real server runs as its own process (``python -m
kestrel.mcp_server``). Both listen on 127.0.0.1 only.
"""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn

from kestrel.mcp_server.auth import JwtTokenVerifier
from kestrel.mcp_server.functions import EquipmentFunctions
from kestrel.mcp_server.server import build_equipment_server

HOST = "127.0.0.1"
START_TIMEOUT_S = 10.0


@contextmanager
def serving_in_thread(functions: EquipmentFunctions, verifier: JwtTokenVerifier) -> Iterator[str]:
    """Run the server until the block ends; yields its base URL (``http://127.0.0.1:<port>``).

    Raises:
        RuntimeError: If the server hasn't started within ``START_TIMEOUT_S``.
    """
    with socket.socket() as s:
        s.bind((HOST, 0))
        port = int(s.getsockname()[1])
    base_url = f"http://{HOST}:{port}"
    server = build_equipment_server(functions, verifier, base_url=base_url)
    runner = uvicorn.Server(
        uvicorn.Config(server.streamable_http_app(), host=HOST, port=port, log_level="warning")
    )
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while not runner.started:
        if time.monotonic() > deadline or not thread.is_alive():
            runner.should_exit = True
            raise RuntimeError("the MCP server did not start")
        time.sleep(0.02)
    try:
        yield base_url
    finally:
        runner.should_exit = True
        thread.join(START_TIMEOUT_S)
