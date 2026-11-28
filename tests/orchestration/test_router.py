"""The router: rules first, then the model classifier, with content recorded only when safe."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMUnavailableError
from kestrel.domain.models import RequestType
from kestrel.domain.routing import RouteSource, RouteThresholds
from kestrel.orchestration.classifier import CLASSIFICATION_SCHEMA, ModelTurnClassifier
from kestrel.orchestration.router import Router
from kestrel.prompting import load_template
from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, content_allowed
from kestrel.telemetry.setup import build_tracer_provider

ROOT = Path(__file__).resolve().parents[2]
T = RequestType
NAMES = {"KES-1001": "Priya Raman", "KES-1002": "Marcus Bell", "KES-1008": "Samuel Okafor"}
CALL = CallSettings(deployment="claude-haiku-4-5", effort=None, max_tokens=1024)
PRICES = Prices(input=1.0, output=5.0, cache_write=1.25, cache_read=0.1)


def reply(request_type: str, confidence: float = 0.9, **kw: Any) -> FakeReply:
    body = {
        "request_type": request_type,
        "type_confidence": confidence,
        "in_scope": kw.get("in_scope", True),
        "in_scope_confidence": kw.get("in_scope_confidence", 0.95),
        "missing_fields": kw.get("missing_fields", []),
    }
    return FakeReply(text=json.dumps(body))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def router(model: FakeModel, spans: InMemorySpanExporter) -> Router:
    provider = build_tracer_provider(project_name="t", environment="test", exporter=spans)
    classifier = ModelTurnClassifier(
        provider=model,
        call=CALL,
        prices=PRICES,
        template=load_template(ROOT / "prompts", "router.v2"),
    )
    return Router(
        names=NAMES,
        classifier=classifier,
        thresholds=RouteThresholds(type_confidence=0.6, out_of_scope_confidence=0.8),
        tracer=provider.get_tracer("router"),
    )


def router_span(spans: InMemorySpanExporter) -> dict[str, Any]:
    found = [s for s in spans.get_finished_spans() if s.name == "router"]
    assert len(found) == 1
    return dict(found[0].attributes or {})


def test_a_rule_routes_without_calling_the_model(router: Router, model: FakeModel) -> None:
    route = router.route(
        ["I have a wrist injury and need a vertical mouse."], employee_id="KES-1001"
    )

    assert route.request_type is T.SENSITIVE and route.source is RouteSource.RULES
    assert model.calls == []


def test_otherwise_the_classifier_decides(router: Router, model: FakeModel) -> None:
    model.script("router", "router.v2", reply("in_bundle_request"))

    route = router.route(
        ["I need a second monitor for the migration project."], employee_id="KES-1001"
    )

    assert route.request_type is T.IN_BUNDLE_REQUEST and route.source is RouteSource.CLASSIFIER
    prompt = model.calls[0].prompt
    assert prompt.role == "router" and prompt.output_schema == CLASSIFICATION_SCHEMA
    assert "<employee_message>" in prompt.messages[0].blocks[0].text  # type: ignore[union-attr]
    assert prompt.system[0].cache


def test_the_model_never_sees_content_tracing_could_keep(router: Router, model: FakeModel) -> None:
    seen: list[bool] = []
    model.responder = lambda _prompt: (
        seen.append(content_allowed()),
        reply("policy_question").text,
    )[1]

    router.route(["How often can I get a new laptop?"], employee_id="KES-1002")

    assert seen == [False]  # the call ran inside sensitive_content()


def test_a_model_failure_asks_a_question(router: Router, model: FakeModel) -> None:
    model.script("router", "router.v2", LLMUnavailableError("throttled"))

    route = router.route(["I need a dock."], employee_id="KES-1001")

    assert route.request_type is T.VAGUE and route.source is RouteSource.CLASSIFIER_ERROR


@pytest.mark.parametrize(
    "text",
    ['{"request_type": "teleport"}', "not json", '{"request_type": "vague", "type_confidence": 2}'],
)
def test_malformed_output_asks_a_question(router: Router, model: FakeModel, text: str) -> None:
    model.script("router", "router.v2", FakeReply(text=text))

    assert router.route(["Hm."], employee_id="KES-1001").source is RouteSource.CLASSIFIER_ERROR


class TestRouterSpan:
    def test_an_ordinary_route_records_its_content_after_classification(
        self, router: Router, model: FakeModel, spans: InMemorySpanExporter
    ) -> None:
        model.script("router", "router.v2", reply("in_bundle_request"))

        router.route(["I need a dock."], employee_id="KES-1001")

        attributes = router_span(spans)
        assert attributes["openinference.span.kind"] == "CHAIN"
        assert attributes["kestrel.request_type"] == "in_bundle_request"
        assert attributes["kestrel.router.source"] == "classifier"
        assert attributes["kestrel.router.in_scope"] is True
        assert attributes["kestrel.router.in_scope_confidence"] == 0.95
        assert attributes["input.value"] == "I need a dock."
        assert "in_bundle_request" in str(attributes["output.value"])
        assert attributes["kestrel.router.cost_usd"] > 0

    def test_a_sensitive_route_records_no_content(
        self, router: Router, spans: InMemorySpanExporter
    ) -> None:
        router.route(
            ["My doctor says I need a standing desk for my back pain."], employee_id="KES-1001"
        )

        attributes = router_span(spans)
        assert attributes[REDACTED_ATTRIBUTE] is True
        assert "input.value" not in attributes and "output.value" not in attributes
        assert "doctor" not in str(attributes)
        # Which sensitive rule fired says what kind of need was mentioned: only the family.
        assert attributes["kestrel.router.rules_fired"] == ("sensitive",)
        assert "clinician" not in str(attributes)

    def test_text_the_classifier_finds_sensitive_is_dropped_too(
        self, router: Router, model: FakeModel, spans: InMemorySpanExporter
    ) -> None:
        model.script("router", "router.v2", reply("sensitive"))

        router.route(["The bright screen sets off my thing again."], employee_id="KES-1001")

        attributes = router_span(spans)
        assert "input.value" not in attributes and attributes[REDACTED_ATTRIBUTE] is True
        assert not [s for s in spans.get_finished_spans() if "thing again" in str(s.attributes)]


class TestRouterV2:
    """router.v2 splits questions about the rules from lookups of what the employee holds.

    ADR 0035, reference 1: live, Haiku took "How often can I get a new laptop?" for a
    lookup of the employee's own entitlement.
    """

    def text(self) -> str:
        return load_template(ROOT / "prompts", "router.v2").text

    def test_cadence_and_rules_questions_are_policy_questions_in_any_person(self) -> None:
        policy = self.text().split("- policy_question:", 1)[1].split("\n- ", 1)[0]

        assert "How often can I get a new laptop?" in policy
        assert "first person" in policy

    def test_lookups_are_about_what_the_employee_holds_or_may_hold_now(self) -> None:
        lookup = self.text().split("- entitlement_or_equipment_query:", 1)[1].split("\n- ", 1)[0]

        assert "What's assigned to me?" in lookup
        assert "How often can I get a new laptop?" not in lookup

    def test_v1_s_first_person_rule_is_gone(self) -> None:
        assert "First-person allowance questions belong here" not in self.text()
