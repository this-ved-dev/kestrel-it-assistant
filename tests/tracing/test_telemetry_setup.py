"""Telemetry wiring: spans reach the exporter with every correlation ID, and Phoenix links work.

Tests never need Phoenix running: they use OpenTelemetry's in-memory exporter (brief section 7).
"""

from __future__ import annotations

import json
import socket

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.telemetry.setup import (
    PROJECT_RESOURCE_ATTRIBUTE,
    build_tracer_provider,
    correlate,
    phoenix_is_reachable,
    phoenix_trace_url,
)


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


def _provider(exporter: InMemorySpanExporter, environment: str = "test"):
    return build_tracer_provider(
        project_name="kestrel-test", environment=environment, exporter=exporter
    )


def test_spans_reach_the_injected_exporter_under_the_project(exporter) -> None:
    provider = _provider(exporter)
    with provider.get_tracer("t").start_as_current_span("turn"):
        pass

    [span] = exporter.get_finished_spans()
    assert span.name == "turn"
    assert span.resource.attributes[PROJECT_RESOURCE_ATTRIBUTE] == "kestrel-test"


def test_every_span_carries_the_environment_even_without_correlation(exporter) -> None:
    provider = _provider(exporter, environment="eval")
    with provider.get_tracer("t").start_as_current_span("startup"):
        pass

    [span] = exporter.get_finished_spans()
    assert span.attributes["kestrel.env"] == "eval"


def test_correlation_ids_are_stamped_on_parent_and_child_spans(exporter) -> None:
    provider = _provider(exporter)
    tracer = provider.get_tracer("t")
    with (
        correlate(
            conversation_id="conv-1",
            user_id="emp-7f3a",
            request_number="REQ0001",
            request_type="in_bundle_request",
            pipeline="rules_first",
            thread_id="thread-1",
            run_id="run-1",
        ),
        tracer.start_as_current_span("turn"),
        tracer.start_as_current_span("gate"),
    ):
        pass

    spans = {s.name: s for s in exporter.get_finished_spans()}
    for span in spans.values():
        attrs = span.attributes
        # OpenInference names Phoenix renders: conversation -> Sessions view, user -> user id.
        assert attrs["session.id"] == "conv-1"
        assert attrs["user.id"] == "emp-7f3a"
        # Flat copies so Phoenix filters can use attributes['kestrel.request_number'].
        assert attrs["kestrel.request_number"] == "REQ0001"
        assert attrs["kestrel.request_type"] == "in_bundle_request"
        assert attrs["kestrel.pipeline"] == "rules_first"
        assert attrs["kestrel.thread_id"] == "thread-1"
        assert attrs["kestrel.run_id"] == "run-1"
        assert attrs["kestrel.env"] == "test"
        metadata = json.loads(attrs["metadata"])
        assert metadata["request_number"] == "REQ0001"
        assert metadata["pipeline"] == "rules_first"


def test_nested_correlation_adds_fields_without_dropping_outer_ones(exporter) -> None:
    provider = _provider(exporter)
    tracer = provider.get_tracer("t")
    with (
        correlate(conversation_id="conv-1", user_id="emp-1"),
        correlate(request_number="REQ0002"),
        tracer.start_as_current_span("write_back"),
    ):
        pass

    [span] = exporter.get_finished_spans()
    assert span.attributes["session.id"] == "conv-1"
    assert span.attributes["kestrel.request_number"] == "REQ0002"


def test_unset_correlation_fields_are_left_off_rather_written_as_none(exporter) -> None:
    provider = _provider(exporter)
    with (
        correlate(conversation_id="conv-1"),
        provider.get_tracer("t").start_as_current_span("turn"),
    ):
        pass

    [span] = exporter.get_finished_spans()
    assert "kestrel.request_number" not in span.attributes
    assert "user.id" not in span.attributes


def test_correlation_ends_when_the_block_exits(exporter) -> None:
    provider = _provider(exporter)
    tracer = provider.get_tracer("t")
    with correlate(conversation_id="conv-1"):
        pass
    with tracer.start_as_current_span("later"):
        pass

    [span] = exporter.get_finished_spans()
    assert "session.id" not in span.attributes


def test_trace_url_uses_phoenix_stable_redirect_with_32_hex_trace_id() -> None:
    assert (
        phoenix_trace_url(0x1F, base_url="http://localhost:6006/")
        == "http://localhost:6006/redirects/traces/0000000000000000000000000000001f"
    )


def test_trace_url_accepts_a_hex_string() -> None:
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    assert phoenix_trace_url(trace_id, base_url="http://127.0.0.1:6006") == (
        f"http://127.0.0.1:6006/redirects/traces/{trace_id}"
    )


def test_trace_url_rejects_a_malformed_trace_id() -> None:
    with pytest.raises(ValueError):
        phoenix_trace_url("not-a-trace", base_url="http://localhost:6006")


def test_phoenix_down_is_reported_not_raised() -> None:
    with socket.socket() as sock:  # find a port with nothing listening on it
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
    assert phoenix_is_reachable(f"http://127.0.0.1:{free_port}", timeout_s=0.5) is False
