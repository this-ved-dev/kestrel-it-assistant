"""ToolGateway over the official MCP client and streamable HTTP, with a fresh token per call.

Each call opens a short connection (the 2026-07-28 protocol is stateless), sends the bearer
token, and lets the SDK inject the W3C trace context into ``_meta`` so the server's spans
join this trace. Our own ``mcp.call <tool>`` span wraps the SDK's client span and carries
the OpenInference tool attributes, with content left off for sensitive calls.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from opentelemetry import trace
from opentelemetry.trace import SpanKind, StatusCode

from kestrel.ports.tools import ToolCallError
from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, content_allowed

__all__ = ["McpToolGateway", "ToolCallError"]

SENSITIVE_META_KEY = "kestrel/sensitive"
_CODE = re.compile(r"\[([a-z_]+)\]")
_tracer = trace.get_tracer(__name__)


class McpToolGateway:
    """Calls Kestrel's MCP tools at ``url`` with tokens from ``token``."""

    def __init__(self, url: str, *, token: Callable[[], str], timeout_s: float = 30.0) -> None:
        self._url = url
        self._token = token
        self._timeout = httpx2.Timeout(timeout_s)

    async def call(
        self, tool: str, arguments: dict[str, Any], *, sensitive: bool = False
    ) -> dict[str, Any]:
        """Call ``tool`` and return its structured content.

        Raises:
            ToolCallError: With the server's code, or ``unauthorized``, ``unavailable`` or
                ``internal``.
        """
        redact = sensitive or not content_allowed()
        with _tracer.start_as_current_span(f"mcp.call {tool}", kind=SpanKind.CLIENT) as span:
            span.set_attribute("openinference.span.kind", "TOOL")
            span.set_attribute("tool.name", tool)
            if redact:
                span.set_attribute(REDACTED_ATTRIBUTE, True)
            else:
                span.set_attribute("input.value", json.dumps(arguments, sort_keys=True))
                span.set_attribute("input.mime_type", "application/json")
            try:
                result = await self._send(tool, arguments, redact)
            except ToolCallError as exc:
                span.set_attribute("kestrel.mcp.error_code", exc.code)
                span.set_status(StatusCode.ERROR, exc.code)
                raise
            if result.is_error:
                message = " ".join(getattr(b, "text", "") for b in result.content)
                found = _CODE.search(message)
                code = found.group(1) if found else "internal"
                span.set_attribute("kestrel.mcp.error_code", code)
                span.set_status(StatusCode.ERROR, code)
                raise ToolCallError(code, message)
            content = result.structured_content
            if not isinstance(content, dict):
                span.set_status(StatusCode.ERROR, "internal")
                raise ToolCallError("internal", f"{tool} returned no structured content")
            if not redact:
                span.set_attribute("output.value", json.dumps(content, sort_keys=True))
                span.set_attribute("output.mime_type", "application/json")
            return content

    async def _send(self, tool: str, arguments: dict[str, Any], redact: bool) -> Any:
        headers = {"Authorization": f"Bearer {self._token()}"}
        meta = {SENSITIVE_META_KEY: True} if redact else None
        refused: list[int] = []

        async def note_refusal(response: httpx2.Response) -> None:
            # The SDK reports a 401/403 only as a generic error, so we note the status here.
            if response.status_code in (401, 403):
                refused.append(response.status_code)

        try:
            async with create_mcp_http_client(headers=headers, timeout=self._timeout) as http:
                hooks = http.event_hooks
                http.event_hooks = {**hooks, "response": [*hooks["response"], note_refusal]}
                async with Client(streamable_http_client(self._url, http_client=http)) as client:
                    return await client.call_tool(tool, arguments, meta=meta)  # type: ignore[arg-type]
        except BaseException as exc:  # the SDK raises exception groups from its task group
            raise _classify(exc, refused=bool(refused)) from exc


def _classify(exc: BaseException, *, refused: bool) -> BaseException:
    """Map a transport failure to a ToolCallError; let cancellation and exits through."""
    leaves = list(_leaves(exc))
    if any(isinstance(e, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)) for e in leaves):
        return exc
    if refused:
        return ToolCallError("unauthorized", "the MCP server refused the token")
    if any(isinstance(leaf, (httpx2.ConnectError, httpx2.ConnectTimeout)) for leaf in leaves):
        return ToolCallError("unavailable", "the MCP server is not reachable")
    return ToolCallError("internal", type(leaves[0]).__name__ if leaves else "error")


def _leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for inner in exc.exceptions for leaf in _leaves(inner)]
    return [exc]
