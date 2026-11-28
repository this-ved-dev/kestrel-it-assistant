"""Structured JSON logs (brief section 8): one object per line, with the run's request ID.

Only the fields in :data:`FIELDS` are written, so a caller can't log employee free text
by accident: an ``extra`` key outside the list is dropped. An exception is logged by its
type only, since its message or traceback could quote what the employee wrote.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

FIELDS = frozenset(
    {
        "request_number",
        "employee_id",
        "status",
        "outcome",
        "kind",
        "tool",
        "error",
        "cost_usd",
        "steps",
        "stopped",
        "port",
        "records",
    }
)
_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "kestrel_request_id", default=None
)


@contextmanager
def log_context(*, request_id: str) -> Iterator[None]:
    """Tag every log line written inside the block with ``request_id``."""
    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


class JsonFormatter(logging.Formatter):
    """Formats a record as one JSON object with allowlisted fields only."""

    def format(self, record: logging.LogRecord) -> str:
        """The record as a JSON line."""
        entry: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = _request_id.get()
        if request_id is not None:
            entry["request_id"] = request_id
        for name in FIELDS:
            if name in record.__dict__:
                entry[name] = record.__dict__[name]
        if record.exc_info and record.exc_info[0] is not None:
            entry["error"] = record.exc_info[0].__name__
        return json.dumps(entry, default=str, sort_keys=True)


def configure_logging(level: str = "INFO") -> None:
    """Send the ``kestrel`` loggers to stderr as JSON lines. Safe to call more than once."""
    root = logging.getLogger("kestrel")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    root.setLevel(level)
    root.propagate = False
