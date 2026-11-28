"""An in-memory trace store for tests and single-process runs."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence

from kestrel.domain.activity import SpanRecord


class InMemoryTraceStore:
    """A dict behind a lock, in insertion order."""

    def __init__(self) -> None:
        self._spans: dict[str, SpanRecord] = {}
        self._lock = threading.Lock()

    def add(self, spans: Sequence[SpanRecord]) -> None:
        """Store the spans; a span ID already stored is left as it was."""
        with self._lock:
            for span in spans:
                self._spans.setdefault(span.span_id, span)

    def for_conversation(self, conversation_id: str) -> list[SpanRecord]:
        """Every span of the traces that touch this conversation."""
        return self._traces(lambda s: s.conversation_id == conversation_id)

    def for_request(self, request_number: str) -> list[SpanRecord]:
        """Every span of the traces that touch this request."""
        return self._traces(lambda s: s.request_number == request_number)

    def _traces(self, matches: Callable[[SpanRecord], bool]) -> list[SpanRecord]:
        with self._lock:
            spans = list(self._spans.values())
        traces = {s.trace_id for s in spans if matches(s)}
        return sorted((s for s in spans if s.trace_id in traces), key=lambda s: s.start_ns)
