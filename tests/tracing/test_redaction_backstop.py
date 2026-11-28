"""The redaction backstop: no content leaves from a span started in a sensitive context.

That holds whoever created the span: our code, the MCP SDK or a model instrumentor.
"""

from __future__ import annotations

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.telemetry.redaction import CONTENT_PREFIXES, REDACTED_ATTRIBUTE, sensitive_content
from kestrel.telemetry.setup import build_tracer_provider

LEAKY = {
    "input.value": "I have a wrist injury",
    "output.value": "private",
    "llm.input_messages.0.message.content": "I have a wrist injury",
    "llm.output_messages.0.message.content": "ok",
    "llm.prompts": "x",
    "llm.invocation_parameters": '{"max_tokens": 5}',
    "tool.parameters": '{"text": "injury"}',
}


def provider() -> tuple[object, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    return build_tracer_provider(project_name="t", environment="test", exporter=exporter), exporter


def test_content_is_stripped_from_spans_started_in_a_sensitive_context() -> None:
    tp, exporter = provider()
    tracer = tp.get_tracer("instrumentor")  # type: ignore[attr-defined]

    with sensitive_content(), tracer.start_as_current_span("ChatCompletion") as span:
        span.set_attributes({**LEAKY, "llm.token_count.prompt": 12, "llm.model_name": "m"})
        with tracer.start_as_current_span("child") as child:
            child.set_attribute("input.value", "injury again")

    for exported in exporter.get_finished_spans():
        attributes = dict(exported.attributes or {})
        assert attributes[REDACTED_ATTRIBUTE] is True, exported.name
        assert not [k for k in attributes if k.startswith(CONTENT_PREFIXES)], exported.name
        assert "injury" not in str(attributes)
    llm = next(s for s in exporter.get_finished_spans() if s.name == "ChatCompletion")
    assert (llm.attributes or {})["llm.token_count.prompt"] == 12  # counts are kept


def test_ordinary_spans_keep_their_content() -> None:
    tp, exporter = provider()

    with tp.get_tracer("x").start_as_current_span("ordinary") as span:  # type: ignore[attr-defined]
        span.set_attributes(LEAKY)

    attributes = dict(exporter.get_finished_spans()[0].attributes or {})
    assert attributes["input.value"] == "I have a wrist injury"
    assert REDACTED_ATTRIBUTE not in attributes


def test_a_span_that_marks_itself_redacted_is_stripped_too() -> None:
    tp, exporter = provider()

    with tp.get_tracer("x").start_as_current_span("tool") as span:  # type: ignore[attr-defined]
        span.set_attributes({**LEAKY, REDACTED_ATTRIBUTE: True})

    attributes = dict(exporter.get_finished_spans()[0].attributes or {})
    assert not [k for k in attributes if k.startswith(CONTENT_PREFIXES)]
