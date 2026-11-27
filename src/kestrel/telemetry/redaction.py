"""Redaction at source for sensitive requests (medical or accessibility mentions).

Code that records content on a span checks :func:`content_allowed` first, so sensitive
text never reaches a span attribute, let alone an exporter. The flag lives in the
OpenTelemetry context, so it follows the work through nested calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import context as otel_context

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


def content_allowed() -> bool:
    """False inside :func:`sensitive_content`."""
    return not otel_context.get_value(_SENSITIVE)
