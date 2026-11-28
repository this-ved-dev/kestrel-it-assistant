"""The trace store port: redacted spans, kept for the Activity panel (ADR 0037)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from kestrel.domain.activity import SpanRecord


class TraceStore(Protocol):
    """Where every process writes its spans, and the API reads them back.

    Spans arrive already redacted (``telemetry.store.StoringSpanExporter``). A span is
    written once; adding one again with the same span ID is ignored.
    """

    def add(self, spans: Sequence[SpanRecord]) -> None:
        """Store the spans."""
        ...

    def for_conversation(self, conversation_id: str) -> list[SpanRecord]:
        """Every span of every trace that has a span in this conversation."""
        ...

    def for_request(self, request_number: str) -> list[SpanRecord]:
        """Every span of every trace that has a span about this request."""
        ...
