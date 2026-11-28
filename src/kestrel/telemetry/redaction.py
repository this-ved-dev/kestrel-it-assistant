"""Redaction at source for sensitive requests (medical or accessibility mentions).

Code that records content on a span checks :func:`content_allowed` first, so sensitive
text never reaches a span attribute, let alone an exporter. The flag lives in the
OpenTelemetry context, so it follows the work through nested calls.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from opentelemetry import context as otel_context
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import Status

_SENSITIVE = otel_context.create_key("kestrel.sensitive")
REDACTED_ATTRIBUTE = "kestrel.content_redacted"


@contextmanager
def sensitive_content() -> Iterator[None]:
    """Mark everything inside the block as sensitive: spans carry no content."""
    token = otel_context.attach(otel_context.set_value(_SENSITIVE, True))
    try:
        yield
    finally:
        otel_context.detach(token)


def content_allowed(ctx: otel_context.Context | None = None) -> bool:
    """False inside :func:`sensitive_content` (in ``ctx``, default the current context)."""
    return not otel_context.get_value(_SENSITIVE, ctx)


# Attributes that can carry what someone wrote or what a model or tool returned. Counts,
# names, IDs and statuses are kept.
CONTENT_PREFIXES = (
    "input.value",
    "output.value",
    "llm.input_messages",
    "llm.output_messages",
    "llm.prompts",
    "llm.prompt_template",
    "llm.invocation_parameters",
    "llm.tools",
    "tool.parameters",
    "tool_call.",
    "retrieval.documents",
    "reranker.",
    "embedding.embeddings",
    "gen_ai.prompt",
    "gen_ai.completion",
    "gen_ai.input",
    "gen_ai.output",
    "gen_ai.system_instructions",
    "gen_ai.tool.call",
)


class RedactingSpanExporter(SpanExporter):
    """Strips content from every span marked redacted, then hands spans to ``inner``.

    The backstop behind :func:`sensitive_content`: whoever created a span (our code, the
    MCP SDK, a model instrumentor), if it started in a sensitive context or marked itself
    redacted, its content attributes and event details never leave the process.
    """

    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export, redacting where marked."""
        return self._inner.export([_redacted(s) if _marked(s) else s for s in spans])

    def shutdown(self) -> None:
        """Shut the inner exporter down."""
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the inner exporter."""
        return self._inner.force_flush(timeout_millis)


def _marked(span: ReadableSpan) -> bool:
    return bool((span.attributes or {}).get(REDACTED_ATTRIBUTE))


def _redacted(span: ReadableSpan) -> ReadableSpan:
    attributes = {
        k: v for k, v in (span.attributes or {}).items() if not k.startswith(CONTENT_PREFIXES)
    }
    events = [Event(e.name, {}, e.timestamp) for e in span.events]  # messages may quote text
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=events,
        links=span.links,
        kind=span.kind,
        status=Status(span.status.status_code),  # the description can quote text
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )
