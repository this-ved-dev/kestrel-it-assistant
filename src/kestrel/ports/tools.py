"""The agent's port to the MCP tools (brief section 4.6, layer 3).

The agent calls tools by name with arguments its code fills in (scope IDs come from the
graph state, never from the model). Failures arrive as :class:`ToolCallError` with a code.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class ToolCallError(Exception):
    """A tool call failed.

    Attributes:
        code: ``not_found``, ``unknown_conversation``, ``forbidden``, ``invalid_argument``,
            ``conflict`` (from the server), ``unauthorized`` (token refused), ``unavailable``
            (server unreachable) or ``internal`` (anything else).
        message: The server's message, safe to log.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@runtime_checkable
class ToolGateway(Protocol):
    """Calls one tool and returns its structured result."""

    async def call(
        self, tool: str, arguments: dict[str, Any], *, sensitive: bool = False
    ) -> dict[str, Any]:
        """Call ``tool``. ``sensitive`` keeps content off spans on both sides.

        Raises:
            ToolCallError: If the call fails for any reason.
        """
        ...


@runtime_checkable
class RunTools(Protocol):
    """The four lab tools, bound to one decision run: its employee and its request.

    ``by`` says who is calling: ``agent`` for a call the model asked for, ``code`` for one
    the code makes itself (the server records it on the flag).
    """

    def call(self, tool: str, arguments: dict[str, Any], *, by: str = "agent") -> dict[str, Any]:
        """Call ``tool`` and wait for its structured result.

        Raises:
            ToolCallError: If the call fails or times out (``unavailable``).
            ValueError: If ``by`` is neither ``agent`` nor ``code``.
        """
        ...
