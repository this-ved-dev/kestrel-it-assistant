"""Spans into the trace store, for the Activity panel (ADR 0037).

:class:`StoringSpanExporter` sits behind ``RedactingSpanExporter``,
so nothing marked sensitive reaches the store with its content. On top of that it:

- **drops the MCP SDK's transport spans** (``MCP send``, ``tools/list``, the server's own
  ``tools/call``) and the record reads and writes: the client's ``mcp.call`` span already
  holds the tool's arguments and result.
- **drops spans started inside :func:`not_stored`**: the read routes the UI polls every
  few seconds, which would otherwise fill the store with page loads.
- **never stores prompt or message text**, whoever set it (a model instrumentor, say).
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from kestrel.domain.activity import AttributeValue, SpanRecord
from kestrel.ports.traces import TraceStore

NOT_STORED_ATTRIBUTE = "kestrel.not_stored"
_NOT_STORED = otel_context.create_key("kestrel.not_stored")

# The MCP SDK's transport and server spans, and the server's record access.
_DROPPED_NAMES = ("MCP send", "server/discover", "tools/list", "tools/call", "records.")
# Never stored, even when the span isn't redacted.
_NEVER_STORED = ("llm.input_messages", "llm.output_messages", "llm.prompts", "llm.system")


@contextmanager
def not_stored() -> Iterator[None]:
    """Spans started inside this block are never written to the trace store."""
    token = otel_context.attach(otel_context.set_value(_NOT_STORED, True))
    try:
        yield
    finally:
        otel_context.detach(token)


def storing_allowed(ctx: otel_context.Context | None = None) -> bool:
    """False inside :func:`not_stored`."""
    return otel_context.get_value(_NOT_STORED, ctx) is not True


class StoringSpanExporter(SpanExporter):
    """Writes finished spans to a :class:`~kestrel.ports.traces.TraceStore`."""

    def __init__(self, store: TraceStore) -> None:
        self.store = store

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Store the spans worth showing; a failing store never fails the caller."""
        records = [record(s) for s in spans if _kept(s)]
        try:
            self.store.add(records)
        except Exception:  # noqa: BLE001 (tracing must never break a request)
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        """Nothing to release."""

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Nothing is buffered here."""
        return True


def _kept(span: ReadableSpan) -> bool:
    if span.name.startswith(_DROPPED_NAMES):
        return False
    return not (span.attributes or {}).get(NOT_STORED_ATTRIBUTE)


def record(span: ReadableSpan) -> SpanRecord:
    """The span as a stored record."""
    attributes: dict[str, AttributeValue] = {
        k: _plain(v) for k, v in (span.attributes or {}).items() if not k.startswith(_NEVER_STORED)
    }
    context = span.context
    assert context is not None  # a finished SDK span always has one
    conversation = attributes.get("session.id")
    number = attributes.get("kestrel.request_number")
    return SpanRecord(
        trace_id=format(context.trace_id, "032x"),
        span_id=format(context.span_id, "016x"),
        parent_id=format(span.parent.span_id, "016x") if span.parent else None,
        name=span.name,
        start_ns=span.start_time or 0,
        end_ns=span.end_time or span.start_time or 0,
        status=span.status.status_code.name,
        attributes=attributes,
        conversation_id=conversation if isinstance(conversation, str) else None,
        request_number=number if isinstance(number, str) else None,
    )


def _plain(value: object) -> AttributeValue:
    if isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (tuple, list)):
        return [v for v in value]
    return str(value)
