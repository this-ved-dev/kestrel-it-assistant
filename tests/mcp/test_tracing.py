"""Trace context crosses the MCP boundary (brief section 7): one trace, spans on both sides.

The agent's span, our client-side tool span, the SDK's client span, the SDK's server span
and our records span all share one trace ID, linked parent to child. The server takes the
decision's trace ID from that propagated context, so a decision always points at the trace
that made it. Content from sensitive calls never reaches a span.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from kestrel.adapters.mcp_client.gateway import McpToolGateway, ToolCallError
from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.telemetry.setup import correlate

from .conftest import Running

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
CONTENT = ("input.value", "output.value")


def gateway(mcp: Running, *roles: str) -> McpToolGateway:
    return McpToolGateway(mcp.url, token=lambda: mcp.token(*(roles or (READ_ROLE,))))


def traced(
    spans: InMemorySpanExporter, mcp: Running, tool: str, arguments: dict[str, Any], **kwargs: Any
) -> tuple[ReadableSpan, list[ReadableSpan], Any]:
    """Call ``tool`` inside an agent span; return that span, its trace's spans and the result."""
    spans.clear()
    roles = kwargs.pop("roles", (READ_ROLE,))
    with trace.get_tracer("test").start_as_current_span("agent.turn") as root:
        try:
            result: Any = asyncio.run(gateway(mcp, *roles).call(tool, arguments, **kwargs))
        except ToolCallError as exc:
            result = exc
    trace_id = root.get_span_context().trace_id
    finished = [s for s in spans.get_finished_spans() if s.context.trace_id == trace_id]
    agent = next(s for s in finished if s.name == "agent.turn")
    return agent, finished, result


def named(found: list[ReadableSpan], prefix: str) -> ReadableSpan:
    matches = [s for s in found if s.name.startswith(prefix)]
    assert len(matches) == 1, [s.name for s in found]
    return matches[0]


def parent_of(span: ReadableSpan, found: list[ReadableSpan]) -> ReadableSpan:
    assert span.parent is not None
    return next(s for s in found if s.context.span_id == span.parent.span_id)


def test_both_sides_of_a_tool_call_join_the_agents_trace(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    agent, found, _ = traced(spans, mcp, "get_my_profile", {"conversation_id": mcp.demo.priya})

    ours = named(found, "mcp.call get_my_profile")
    sdk_client = named(found, "MCP send tools/call get_my_profile")
    server = named(found, "tools/call get_my_profile")
    records = named(found, "records.read")

    assert ours.kind is SpanKind.CLIENT and server.kind is SpanKind.SERVER
    assert parent_of(ours, found) is agent
    assert parent_of(sdk_client, found) is ours
    assert parent_of(server, found) is sdk_client
    assert parent_of(records, found) is server


def test_tool_spans_carry_openinference_fields_and_the_conversation(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    _, found, _ = traced(spans, mcp, "get_my_profile", {"conversation_id": mcp.demo.priya})

    for span in (named(found, "mcp.call"), named(found, "tools/call")):
        attributes = span.attributes or {}
        assert attributes["openinference.span.kind"] == "TOOL"
        assert attributes["tool.name"] == "get_my_profile"
        assert mcp.demo.priya in str(attributes["input.value"])
        assert "Priya Raman" in str(attributes["output.value"])
    server = named(found, "tools/call").attributes or {}
    assert server["session.id"] == mcp.demo.priya
    assert server["kestrel.mcp.client"] == "kestrel-agent"
    assert (named(found, "records.read").attributes or {})["session.id"] == mcp.demo.priya


def test_the_decision_records_the_trace_it_was_made_in(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    number = asyncio.run(
        gateway(mcp, READ_ROLE, WRITE_ROLE).call(
            "create_equipment_request",
            {
                "conversation_id": mcp.demo.priya,
                "summary": "Dock",
                "idempotency_key": "t-trace-1",
                "request_type": "in_bundle_request",
                "lines": [{"item_id": "DOCK-USBC"}],
                "delivery": "office",
            },
        )
    )["request_number"]

    agent, found, result = traced(
        spans,
        mcp,
        "record_decision",
        {
            "request_number": number,
            "outcome": "approve",
            "clauses": ["EQ-3.1"],
            "reasons": [],
            "pipeline": "rules_first",
            "strategy": "rules-first",
            "explanation": "In bundle.",
        },
        roles=(READ_ROLE, WRITE_ROLE),
    )

    assert result["decision"]["trace_id"] == format(agent.context.trace_id, "032x")
    assert (named(found, "records.write").attributes or {})["kestrel.request_number"] == number


def test_a_sensitive_call_records_no_content_on_either_side(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    _, found, result = traced(
        spans, mcp, "get_my_profile", {"conversation_id": mcp.demo.priya}, sensitive=True
    )

    assert result["name"] == "Priya Raman"  # the caller still gets the answer
    for span in found:
        attributes = span.attributes or {}
        assert not {k for k in attributes if k in CONTENT or k.startswith("llm.")}, span.name
        assert "Priya" not in json.dumps({k: str(v) for k, v in attributes.items()}), span.name
    assert (named(found, "tools/call").attributes or {})["kestrel.content_redacted"] is True
    assert (named(found, "mcp.call").attributes or {})["kestrel.content_redacted"] is True


def test_a_sensitive_request_is_redacted_on_the_server_without_being_told(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    number = asyncio.run(
        gateway(mcp, READ_ROLE, WRITE_ROLE).call(
            "create_equipment_request",
            {
                "conversation_id": mcp.demo.priya,
                "summary": "Ergonomic keyboard for a wrist condition",
                "idempotency_key": "t-sensitive",
                "request_type": "sensitive",
                "lines": [{"item_id": None, "description": "Ergonomic keyboard"}],
                "delivery": "office",
            },
            sensitive=True,
        )
    )["request_number"]

    _, found, _ = traced(spans, mcp, "get_request_context", {"request_number": number})

    server = named(found, "tools/call").attributes or {}
    assert server["kestrel.content_redacted"] is True
    assert not {k for k in server if k in CONTENT}
    assert "wrist" not in json.dumps({k: str(v) for k, v in server.items()})


def test_a_tool_error_is_marked_on_the_span_and_raised_with_its_code(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    _, found, result = traced(spans, mcp, "get_my_profile", {"conversation_id": "conv-nobody"})

    assert isinstance(result, ToolCallError) and result.code == "unknown_conversation"
    server = named(found, "tools/call")
    assert server.status.status_code is StatusCode.ERROR
    assert (server.attributes or {})["kestrel.mcp.error_code"] == "unknown_conversation"
    assert named(found, "mcp.call").status.status_code is StatusCode.ERROR


def test_correlation_ids_from_the_agent_reach_the_client_span(
    spans: InMemorySpanExporter, mcp: Running
) -> None:
    spans.clear()
    with correlate(conversation_id=mcp.demo.priya, pipeline="grounded_answer"):
        asyncio.run(gateway(mcp).call("get_my_profile", {"conversation_id": mcp.demo.priya}))

    client = named(list(spans.get_finished_spans()), "mcp.call").attributes or {}
    assert client["session.id"] == mcp.demo.priya
    assert client["kestrel.pipeline"] == "grounded_answer"


class TestGatewayErrors:
    def test_a_rejected_token_is_unauthorized(self, mcp: Running) -> None:
        bad = McpToolGateway(mcp.url, token=lambda: "not-a-token")

        with pytest.raises(ToolCallError) as caught:
            asyncio.run(bad.call("get_my_profile", {"conversation_id": mcp.demo.priya}))

        assert caught.value.code == "unauthorized"

    def test_an_unreachable_server(self) -> None:
        down = McpToolGateway("http://127.0.0.1:9/mcp", token=lambda: "x")

        with pytest.raises(ToolCallError) as caught:
            asyncio.run(down.call("get_my_profile", {"conversation_id": "c"}))

        assert caught.value.code == "unavailable"

    def test_a_missing_role_is_forbidden(self, mcp: Running) -> None:
        with pytest.raises(ToolCallError) as caught:
            asyncio.run(
                gateway(mcp, WRITE_ROLE).call("get_my_profile", {"conversation_id": mcp.demo.priya})
            )

        assert caught.value.code == "forbidden"
        assert "Priya" not in str(caught.value)
