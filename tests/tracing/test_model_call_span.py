"""Every model call is a ``model.call`` span: model, role, tokens, cost, never text (ADR 0037)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.cost import Prices, cost_usd
from kestrel.domain.llm import CallSettings, LLMUnavailableError
from kestrel.domain.prompts import build_prompt
from kestrel.orchestration.extractor import ExtractionError, Extractor
from kestrel.prompting import load_template
from kestrel.telemetry.llm import SPAN_NAME, traced_complete
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
CALL = CallSettings(deployment="claude-haiku-4-5", effort=None, max_tokens=2048)
PRICES = Prices(input=1.0, output=5.0, cache_write=1.25, cache_read=0.1)


def prompt():
    template = load_template(ROOT / "prompts", "extractor.v3")
    return build_prompt(
        role="extractor", template=template, request_context="ctx", employee_text="a monitor"
    )


def model_spans(spans: InMemorySpanExporter):
    return [s for s in spans.get_finished_spans() if s.name == SPAN_NAME]


def test_a_call_records_the_model_role_tokens_and_cost(spans: InMemorySpanExporter) -> None:
    spans.clear()
    model = FakeModel()
    model.script("extractor", "extractor.v3", FakeReply(text='{"ok": true}'))

    llm, cost = traced_complete(model, prompt(), CALL, PRICES)

    [span] = model_spans(spans)
    a = span.attributes
    assert cost == cost_usd(llm, PRICES)
    assert a["openinference.span.kind"] == "LLM"
    assert (a["llm.model_name"], a["kestrel.model.role"]) == ("claude-haiku-4-5", "extractor")
    assert a["kestrel.prompt.template_id"] == "extractor.v3"
    assert a["llm.token_count.completion"] == llm.output_tokens
    assert a["llm.token_count.prompt"] == (
        llm.input_tokens + llm.cache_read_tokens + llm.cache_write_tokens
    )
    assert a["kestrel.cost_usd"] == cost
    text = json.dumps({k: str(v) for k, v in a.items()})
    assert "a monitor" not in text and '{"ok": true}' not in text


def test_a_failed_call_is_an_error_span_and_still_raises(spans: InMemorySpanExporter) -> None:
    spans.clear()
    model = FakeModel()
    model.script("extractor", "extractor.v3", LLMUnavailableError("down"))

    with pytest.raises(LLMUnavailableError):
        traced_complete(model, prompt(), CALL, PRICES)

    [span] = model_spans(spans)
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["kestrel.model.error"] == "LLMUnavailableError"


def test_the_extractor_calls_its_model_through_the_span(spans: InMemorySpanExporter) -> None:
    spans.clear()
    model = FakeModel()
    model.script("extractor", "extractor.v3", LLMUnavailableError("down"))
    extractor = Extractor(
        provider=model,
        call=CALL,
        prices=PRICES,
        template=load_template(ROOT / "prompts", "extractor.v3"),
        entitlements=entitlements(),
    )

    with pytest.raises(ExtractionError):
        extractor.extract(["a monitor"], visibility_class="standard")

    assert [s.attributes["kestrel.model.role"] for s in model_spans(spans)] == ["extractor"]
