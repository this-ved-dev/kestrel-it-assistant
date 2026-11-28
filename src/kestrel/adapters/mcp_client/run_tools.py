"""RunTools over MCP: the four tools for one decision run, with a fresh token per call.

Each token names the run's employee and request, so the server refuses any other value
whatever the arguments say. A call the model asked for is signed as the agent, with the
read and write roles; a call the code makes itself is signed as the code, with the write
role only. The whole call, connection included, is bounded by ``timeout_s``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.adapters.mcp_client.sync import SyncTools
from kestrel.mcp_server.auth import AGENT_SUBJECT, CODE_SUBJECT, READ_ROLE, WRITE_ROLE
from kestrel.ports.tools import ToolCallError

_CALLERS = {
    "agent": (AGENT_SUBJECT, (READ_ROLE, WRITE_ROLE)),
    "code": (CODE_SUBJECT, (WRITE_ROLE,)),
}


@dataclass(frozen=True)
class McpRunTools:
    """The four tools at ``url`` for one run.

    Attributes:
        url: The MCP endpoint, e.g. ``http://127.0.0.1:8765/mcp``.
        issue_token: Signs a token from keyword arguments (see ``auth.issue_token``).
        employee_id: The run's employee.
        request_number: The run's request.
        timeout_s: Each call's limit, end to end.
    """

    url: str
    issue_token: Callable[..., str]
    employee_id: str
    request_number: str
    timeout_s: float

    def call(self, tool: str, arguments: dict[str, Any], *, by: str = "agent") -> dict[str, Any]:
        """Call ``tool`` as ``by`` and wait for its structured result.

        Raises:
            ToolCallError: With the server's code, or ``unavailable`` on a timeout.
            ValueError: If ``by`` is neither ``agent`` nor ``code``.
        """
        if by not in _CALLERS:
            raise ValueError(f"by must be agent or code, not {by!r}")
        subject, roles = _CALLERS[by]
        token = self.issue_token(
            subject=subject, roles=roles, employee=self.employee_id, request=self.request_number
        )
        gateway = _Bounded(
            McpToolGateway(self.url, token=lambda: token, timeout_s=self.timeout_s),
            self.timeout_s,
        )
        return SyncTools(gateway).call(tool, arguments)


@dataclass(frozen=True)
class _Bounded:
    """A gateway whose calls give up after ``timeout_s``."""

    inner: McpToolGateway
    timeout_s: float

    async def call(
        self, tool: str, arguments: dict[str, Any], *, sensitive: bool = False
    ) -> dict[str, Any]:
        try:
            async with asyncio.timeout(self.timeout_s):
                return await self.inner.call(tool, arguments, sensitive=sensitive)
        except TimeoutError:
            raise ToolCallError(
                "unavailable", f"{tool} did not answer within {self.timeout_s:g} seconds"
            ) from None
