"""OpenTelemetry wiring: one tracer provider, correlation IDs on every span.

Spans use the OpenInference attribute conventions (ADR 0037 keeps them, ADR 0003 chose
them), and every process writes them to the trace store the Activity panel reads:

- ``session.id`` is the conversation ID, so a conversation's turns can be found.
- ``user.id`` is the pseudonymised employee ID.
- ``metadata`` (a JSON string) and flat ``kestrel.*`` copies carry the request number,
  request type, pipeline, LangGraph thread and run IDs.
- ``kestrel.env`` (``local``, ``test`` or ``eval``) is on every span.

A :class:`CorrelationSpanProcessor` stamps these fields from the OpenTelemetry context when
each span starts, so spans from the MCP SDK and LangGraph carry them too, without every
call site having to remember.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)

from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, RedactingSpanExporter, content_allowed
from kestrel.telemetry.store import NOT_STORED_ATTRIBUTE, storing_allowed

# How often a process's batch of finished spans is written to the trace store, so the
# Activity panel sees a running decision's steps within about a second.
EXPORT_DELAY_MS = 500

ENVIRONMENTS = ("local", "test", "eval")

_CORRELATION = otel_context.create_key("kestrel.correlation")

# Correlation field -> attribute names it is written to. Fields not listed here become
# ``kestrel.<field>`` plus an entry in the ``metadata`` JSON.
_OPENINFERENCE_FIELDS = {"conversation_id": "session.id", "user_id": "user.id"}


class CorrelationSpanProcessor(SpanProcessor):
    """Copies the correlation fields active in the context onto every span as it starts."""

    def __init__(self, environment: str) -> None:
        if environment not in ENVIRONMENTS:
            raise ValueError(f"environment must be one of {ENVIRONMENTS}, got {environment!r}")
        self._environment = environment

    def on_start(self, span: Span, parent_context: otel_context.Context | None = None) -> None:
        """Stamp the environment and every correlation field that is set.

        A span started inside :func:`~kestrel.telemetry.redaction.sensitive_content` is
        marked redacted, so the exporter strips its content whoever set it.
        """
        span.set_attribute("kestrel.env", self._environment)
        if not content_allowed(parent_context):
            span.set_attribute(REDACTED_ATTRIBUTE, True)
        if not storing_allowed(parent_context):
            span.set_attribute(NOT_STORED_ATTRIBUTE, True)
        fields = _current_fields(parent_context)
        metadata: dict[str, str] = {}
        for name, value in fields.items():
            if name in _OPENINFERENCE_FIELDS:
                span.set_attribute(_OPENINFERENCE_FIELDS[name], value)
            else:
                span.set_attribute(f"kestrel.{name}", value)
                metadata[name] = value
        if metadata:
            span.set_attribute("metadata", json.dumps(metadata, sort_keys=True))

    def on_end(self, span: ReadableSpan) -> None:
        """Nothing to do when a span ends."""

    def shutdown(self) -> None:
        """Nothing to release."""

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Nothing is buffered here."""
        return True


def _current_fields(ctx: otel_context.Context | None = None) -> Mapping[str, str]:
    """The correlation fields attached to ``ctx`` (default: the current context)."""
    value = otel_context.get_value(_CORRELATION, ctx)
    return value if isinstance(value, Mapping) else {}


@contextmanager
def correlate(
    *,
    conversation_id: str | None = None,
    user_id: str | None = None,
    request_number: str | None = None,
    request_type: str | None = None,
    pipeline: str | None = None,
    thread_id: str | None = None,
    run_id: str | None = None,
) -> Iterator[None]:
    """Attach correlation IDs to every span started inside the block.

    Nested blocks add fields to the outer ones; ``None`` leaves a field as it was.

    Args:
        conversation_id: Conversation ID (``session.id``).
        user_id: Pseudonymised employee ID. Never pass the raw employee ID.
        request_number: Request record number, e.g. ``"REQ0001"``.
        request_type: Routed request type.
        pipeline: Pipeline that handles the request.
        thread_id: LangGraph thread ID.
        run_id: LangGraph run ID.
    """
    given = {
        "conversation_id": conversation_id,
        "user_id": user_id,
        "request_number": request_number,
        "request_type": request_type,
        "pipeline": pipeline,
        "thread_id": thread_id,
        "run_id": run_id,
    }
    merged = dict(_current_fields())
    merged.update({name: value for name, value in given.items() if value is not None})
    token = otel_context.attach(otel_context.set_value(_CORRELATION, merged))
    try:
        yield
    finally:
        otel_context.detach(token)


def build_tracer_provider(
    *, environment: str, exporter: SpanExporter, batch: bool = False
) -> TracerProvider:
    """Build the tracer provider every component uses.

    Spans pass through :class:`RedactingSpanExporter` before ``exporter`` sees them.

    Args:
        environment: ``local``, ``test`` or ``eval``.
        exporter: Where spans go: the trace store's exporter, or an in-memory one in tests.
        batch: Export in the background every ``EXPORT_DELAY_MS`` (a running process),
            instead of as each span ends (tests).

    Raises:
        ValueError: If the environment is unknown.
    """
    provider = TracerProvider()
    provider.add_span_processor(CorrelationSpanProcessor(environment))
    redacting = RedactingSpanExporter(exporter)
    if batch:
        provider.add_span_processor(
            BatchSpanProcessor(redacting, schedule_delay_millis=EXPORT_DELAY_MS)
        )
    else:
        provider.add_span_processor(SimpleSpanProcessor(redacting))
    return provider
