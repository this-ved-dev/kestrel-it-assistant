"""OpenTelemetry wiring: one tracer provider, correlation IDs on every span, Phoenix links.

Spans use the OpenInference conventions that Phoenix renders natively (ADR 0003):

- ``session.id`` is the conversation ID, so Phoenix's Sessions view groups a conversation.
- ``user.id`` is the pseudonymised employee ID.
- ``metadata`` (a JSON string) and flat ``kestrel.*`` copies carry the request number,
  request type, pipeline, LangGraph thread and run IDs. The flat copies keep Phoenix filters
  simple (``attributes['kestrel.request_number'] == 'REQ0001'``).
- ``kestrel.env`` (``local``, ``test`` or ``eval``) is on every span.

A :class:`CorrelationSpanProcessor` stamps these fields from the OpenTelemetry context when
each span starts, so spans from auto-instrumentation (Anthropic SDK, LangGraph) carry them
too, without every call site having to remember.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
)

from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, RedactingSpanExporter, content_allowed

# OpenInference's resource attribute naming the Phoenix project spans belong to.
PROJECT_RESOURCE_ATTRIBUTE = "openinference.project.name"

ENVIRONMENTS = ("local", "test", "eval")

_CORRELATION = otel_context.create_key("kestrel.correlation")

# Correlation field -> attribute names it is written to. Fields not listed here become
# ``kestrel.<field>`` plus an entry in the ``metadata`` JSON.
_OPENINFERENCE_FIELDS = {"conversation_id": "session.id", "user_id": "user.id"}

_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")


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
        conversation_id: Conversation ID, shown as the Phoenix session.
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
    *,
    project_name: str,
    environment: str,
    exporter: SpanExporter | None = None,
    endpoint: str | None = None,
) -> TracerProvider:
    """Build the tracer provider every component uses.

    Pass ``exporter`` in tests (an ``InMemorySpanExporter``); spans are exported as each one
    ends. Otherwise spans go in batches to Phoenix's OTLP/HTTP endpoint, so a Phoenix that
    is down never slows a request (the batch exporter drops and logs instead; see ADR 0003).

    Args:
        project_name: Phoenix project the spans belong to.
        environment: ``local``, ``test`` or ``eval``.
        exporter: Export to this instead of Phoenix.
        endpoint: Phoenix OTLP/HTTP traces URL, e.g. ``http://127.0.0.1:6006/v1/traces``.

    Raises:
        ValueError: If neither ``exporter`` nor ``endpoint`` is given, or the environment
            is unknown.
    """
    provider = TracerProvider(resource=Resource.create({PROJECT_RESOURCE_ATTRIBUTE: project_name}))
    provider.add_span_processor(CorrelationSpanProcessor(environment))
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(RedactingSpanExporter(exporter)))
    elif endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        otlp = RedactingSpanExporter(OTLPSpanExporter(endpoint=endpoint))
        provider.add_span_processor(BatchSpanProcessor(otlp))
    else:
        raise ValueError("Pass an exporter (tests) or a Phoenix endpoint")
    return provider


def phoenix_trace_url(trace_id: int | str, *, base_url: str) -> str:
    """Link to one trace through Phoenix's stable redirect, ``/redirects/traces/{id}``.

    Args:
        trace_id: OpenTelemetry trace ID as an int, or as 32 lowercase hex characters.
        base_url: Phoenix UI root, e.g. ``http://localhost:6006``.

    Raises:
        ValueError: If ``trace_id`` is not a valid trace ID.
    """
    hex_id = format(trace_id, "032x") if isinstance(trace_id, int) else trace_id.lower()
    if not _TRACE_ID.match(hex_id):
        raise ValueError(f"Not an OpenTelemetry trace ID: {trace_id!r}")
    return f"{base_url.rstrip('/')}/redirects/traces/{hex_id}"


def phoenix_is_reachable(base_url: str, timeout_s: float = 1.0) -> bool:
    """Return ``True`` if Phoenix answers ``/healthz``; never raises.

    The app calls this at startup and shows a warning instead of failing when Phoenix is
    down (brief section 7).
    """
    url = f"{base_url.rstrip('/')}/healthz"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:  # noqa: S310 (local URL)
            status: Any = response.status
            return bool(200 <= status < 300)
    except (urllib.error.URLError, OSError, ValueError):
        return False
