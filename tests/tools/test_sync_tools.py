"""SyncTools: the synchronous face of the async ToolGateway, for sync graph nodes."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kestrel.adapters.mcp_client.sync import SyncTools
from kestrel.ports.tools import ToolCallError


class Recording:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], bool]] = []

    async def call(
        self, tool: str, arguments: dict[str, Any], *, sensitive: bool = False
    ) -> dict[str, Any]:
        self.calls.append((tool, arguments, sensitive))
        if tool == "boom":
            raise ToolCallError("not_found", "no such thing")
        return {"tool": tool}


def test_it_passes_calls_through() -> None:
    gateway = Recording()

    assert SyncTools(gateway).call("get_my_profile", {"conversation_id": "c"}, sensitive=True) == {
        "tool": "get_my_profile"
    }
    assert gateway.calls == [("get_my_profile", {"conversation_id": "c"}, True)]


def test_errors_come_through_unchanged() -> None:
    with pytest.raises(ToolCallError) as caught:
        SyncTools(Recording()).call("boom", {})

    assert caught.value.code == "not_found"


def test_it_works_inside_a_running_event_loop() -> None:
    async def inside() -> dict[str, Any]:
        return SyncTools(Recording()).call("x", {})

    assert asyncio.run(inside()) == {"tool": "x"}
