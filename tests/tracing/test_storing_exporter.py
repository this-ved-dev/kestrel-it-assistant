"""The storing exporter: what reaches the trace store, and what never does (ADR 0037)."""

from __future__ import annotations

from collections.abc import Sequence

from opentelemetry.sdk.trace import TracerProvider

from kestrel.adapters.memory.traces import InMemoryTraceStore
from kestrel.domain.activity import SpanRecord
from kestrel.telemetry.redaction import sensitive_content
from kestrel.telemetry.setup import build_tracer_provider, correlate
from kestrel.telemetry.store import StoringSpanExporter, not_stored


def provider_for(store: InMemoryTraceStore) -> TracerProvider:
    return build_tracer_provider(environment="test", exporter=StoringSpanExporter(store))


def test_a_span_is_stored_with_its_correlation_and_parent() -> None:
    store = InMemoryTraceStore()
    tracer = provider_for(store).get_tracer("t")
    with (
        correlate(conversation_id="c1", request_number="REQ-000001"),
        tracer.start_as_current_span("api.turn") as root,
        tracer.start_as_current_span("mcp.call check_policy") as child,
    ):
        child.set_attribute("tool.name", "check_policy")
        child.set_attribute("kestrel.react.tool_calls", ("a", "b"))

    found = {s.name: s for s in store.for_conversation("c1")}
    call, turn = found["mcp.call check_policy"], found["api.turn"]
    assert call.parent_id == turn.span_id == format(root.get_span_context().span_id, "016x")
    assert turn.parent_id is None
    assert call.trace_id == format(child.get_span_context().trace_id, "032x")
    assert call.request_number == "REQ-000001" and call.conversation_id == "c1"
    assert call.attributes["kestrel.react.tool_calls"] == ["a", "b"]
    assert call.status == "UNSET" and call.end_ns >= call.start_ns


def test_the_mcp_transport_spans_and_record_access_are_dropped() -> None:
    store = InMemoryTraceStore()
    tracer = provider_for(store).get_tracer("t")
    with correlate(conversation_id="c1"), tracer.start_as_current_span("api.turn"):
        for name in (
            "MCP send tools/call x",
            "server/discover",
            "tools/list",
            "tools/call x",
            "records.read",
            "mcp.call x",
        ):
            with tracer.start_as_current_span(name):
                pass

    assert sorted(s.name for s in store.for_conversation("c1")) == ["api.turn", "mcp.call x"]


def test_a_read_route_is_never_stored() -> None:
    store = InMemoryTraceStore()
    tracer = provider_for(store).get_tracer("t")
    with (
        correlate(conversation_id="c1"),
        not_stored(),
        tracer.start_as_current_span("api.request"),
        tracer.start_as_current_span("mcp.call get_my_request"),
    ):
        pass
    with correlate(conversation_id="c1"), tracer.start_as_current_span("api.turn"):
        pass

    assert [s.name for s in store.for_conversation("c1")] == ["api.turn"]


def test_sensitive_content_is_redacted_before_it_is_stored() -> None:
    store = InMemoryTraceStore()
    tracer = provider_for(store).get_tracer("t")
    with (
        correlate(conversation_id="c1"),
        sensitive_content(),
        tracer.start_as_current_span("mcp.call create_equipment_request") as span,
    ):
        span.set_attribute("input.value", '{"justification": "my physio says"}')
        span.set_attribute("tool.name", "create_equipment_request")

    [stored] = store.for_conversation("c1")
    assert "input.value" not in stored.attributes
    assert stored.attributes["kestrel.content_redacted"] is True
    assert "physio" not in repr(stored)


def test_prompt_and_message_text_are_never_stored_even_unredacted() -> None:
    store = InMemoryTraceStore()
    tracer = provider_for(store).get_tracer("t")
    with correlate(conversation_id="c1"), tracer.start_as_current_span("model.call") as span:
        span.set_attribute("llm.input_messages.0.message.content", "SYSTEM PROMPT")
        span.set_attribute("llm.output_messages.0.message.content", "Thought: ...")
        span.set_attribute("llm.model_name", "claude-sonnet-5-5")

    [stored] = store.for_conversation("c1")
    assert set(stored.attributes) >= {"llm.model_name"}
    assert not any(
        k.startswith(("llm.input_messages", "llm.output_messages")) for k in stored.attributes
    )


class _Broken:
    def add(self, spans: Sequence[SpanRecord]) -> None:
        raise OSError("disk full")

    def for_conversation(self, conversation_id: str) -> list[SpanRecord]:
        return []

    def for_request(self, request_number: str) -> list[SpanRecord]:
        return []


def test_a_failing_store_never_fails_the_traced_work() -> None:
    provider = build_tracer_provider(environment="test", exporter=StoringSpanExporter(_Broken()))
    with provider.get_tracer("t").start_as_current_span("api.turn"):
        result = "done"

    assert result == "done"
