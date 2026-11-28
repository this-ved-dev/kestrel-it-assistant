"""Telemetry wiring: spans reach the exporter with every correlation ID (ADR 0037).

Tests use OpenTelemetry's in-memory exporter; nothing needs to be running.
"""

from __future__ import annotations

import json

import pytest
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.telemetry.redaction import sensitive_content
from kestrel.telemetry.setup import EXPORT_DELAY_MS, build_tracer_provider, correlate
from kestrel.telemetry.store import NOT_STORED_ATTRIBUTE, not_stored


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


def _provider(exporter: InMemorySpanExporter, environment: str = "test"):
    return build_tracer_provider(environment=environment, exporter=exporter)


def test_spans_reach_the_injected_exporter_as_each_one_ends(exporter) -> None:
    provider = _provider(exporter)
    with provider.get_tracer("t").start_as_current_span("turn"):
        pass

    [span] = exporter.get_finished_spans()
    assert span.name == "turn"
    assert "openinference.project.name" not in span.resource.attributes  # no Phoenix project


def test_a_running_process_exports_in_batches_about_every_half_second(exporter) -> None:
    provider = build_tracer_provider(environment="local", exporter=exporter, batch=True)
    processors = provider._active_span_processor._span_processors  # noqa: SLF001
    assert any(isinstance(p, BatchSpanProcessor) for p in processors)
    assert EXPORT_DELAY_MS == 500
    with provider.get_tracer("t").start_as_current_span("turn"):
        pass
    provider.force_flush()

    assert [s.name for s in exporter.get_finished_spans()] == ["turn"]


def test_spans_are_redacted_before_the_exporter_sees_them(exporter) -> None:
    provider = _provider(exporter)
    with sensitive_content(), provider.get_tracer("t").start_as_current_span("turn") as span:
        span.set_attribute("input.value", "my physiotherapist says")

    [found] = exporter.get_finished_spans()
    assert "input.value" not in found.attributes


def test_spans_started_inside_not_stored_are_marked(exporter) -> None:
    provider = _provider(exporter)
    tracer = provider.get_tracer("t")
    with not_stored(), tracer.start_as_current_span("api.request"):
        pass
    with tracer.start_as_current_span("api.turn"):
        pass

    marked = {s.name: s.attributes.get(NOT_STORED_ATTRIBUTE) for s in exporter.get_finished_spans()}
    assert marked == {"api.request": True, "api.turn": None}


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
        # OpenInference names: the conversation is the session, the employee the user.
        assert attrs["session.id"] == "conv-1"
        assert attrs["user.id"] == "emp-7f3a"
        # Flat copies, which the trace store indexes (kestrel.request_number).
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
