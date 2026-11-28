"""Serve the four tools over streamable HTTP in a thread, on a free localhost port."""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn

from kestrel.mcp_server.auth import JwtTokenVerifier
from kestrel.mcp_server.equipment import build_equipment_server
from kestrel.mcp_server.functions import EquipmentFunctions

KEY = bytes(range(32))  # a throwaway test key


@contextmanager
def serving(functions: EquipmentFunctions, key: bytes = KEY) -> Iterator[str]:
    """Run the equipment server until the block ends; yields its base URL."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    base_url = f"http://127.0.0.1:{port}"
    server = build_equipment_server(functions, JwtTokenVerifier(key), base_url=base_url)
    runner = uvicorn.Server(
        uvicorn.Config(
            server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started:
        assert time.monotonic() < deadline, "the MCP server did not start"
        time.sleep(0.02)
    try:
        yield base_url
    finally:
        runner.should_exit = True
        thread.join(10)
