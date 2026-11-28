"""SyncTools: call the async ``ToolGateway`` from synchronous code (graph nodes, API handlers).

With no event loop running in the thread, the call runs on a fresh loop. Inside a running
loop (an async test or caller), it runs on a worker thread so it never blocks or nests.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from kestrel.ports.tools import ToolGateway


@dataclass(frozen=True)
class SyncTools:
    """A blocking wrapper around a tool gateway."""

    gateway: ToolGateway

    def call(
        self, tool: str, arguments: dict[str, Any], *, sensitive: bool = False
    ) -> dict[str, Any]:
        """Call one tool and wait for its structured result.

        Raises:
            ToolCallError: As the gateway raises it.
        """

        def run() -> dict[str, Any]:
            return asyncio.run(self.gateway.call(tool, arguments, sensitive=sensitive))

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return run()
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(run).result()
