"""Serve the four tools over streamable HTTP in a thread, with a throwaway test key."""

from collections.abc import Iterator
from contextlib import contextmanager

from kestrel.mcp_server.auth import JwtTokenVerifier
from kestrel.mcp_server.functions import EquipmentFunctions
from kestrel.mcp_server.serving import serving_in_thread

KEY = bytes(range(32))  # a throwaway test key


@contextmanager
def serving(functions: EquipmentFunctions, key: bytes = KEY) -> Iterator[str]:
    """Run the equipment server until the block ends; yields its base URL."""
    with serving_in_thread(functions, JwtTokenVerifier(key)) as base_url:
        yield base_url
