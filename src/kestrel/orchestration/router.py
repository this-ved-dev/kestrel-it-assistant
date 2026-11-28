"""The request router (plan, Router): deterministic rules, then the classifier.

Every route is one ``router`` span with the type, its source, ``in_scope`` and the
confidences, the rules that fired and the classifier's cost. The employee's text and the
classification are recorded on it only after classification, and only when neither the
rules nor the classifier found the message sensitive.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from opentelemetry import trace

from kestrel.domain.router_rules import apply_rules
from kestrel.domain.routing import RouteDecision, RouteThresholds, decide_route
from kestrel.orchestration.classifier import (
    ClassificationError,
    ClassifierResult,
    ModelTurnClassifier,
)
from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, content_allowed


@dataclass
class Router:
    """Routes a conversation's latest turn."""

    names: Mapping[str, str]
    classifier: ModelTurnClassifier
    thresholds: RouteThresholds
    tracer: trace.Tracer | None = None

    def route(self, turns: Sequence[str], *, employee_id: str) -> RouteDecision:
        """Route the conversation as it stands after its latest turn."""
        tracer = self.tracer or trace.get_tracer(__name__)
        with tracer.start_as_current_span("router") as span:
            rules = apply_rules(turns, requester_id=employee_id, names=self.names)
            result: ClassifierResult | None = None
            error: str | None = None
            if rules.request_type is None:
                try:
                    result = self.classifier.classify(turns)
                except ClassificationError as exc:
                    error = str(exc)
            route = decide_route(rules, result.classification if result else None, self.thresholds)
            _record(span, route, turns, result, error)
            return route


def _record(
    span: trace.Span,
    route: RouteDecision,
    turns: Sequence[str],
    result: ClassifierResult | None,
    error: str | None,
) -> None:
    # On a sensitive route, which rule fired names the kind of need mentioned (an injury,
    # a clinician), so only the rule families are recorded.
    fired = (
        tuple(dict.fromkeys(name.split(".", 1)[0] for name in route.fired))
        if route.signals.sensitive
        else route.fired
    )
    span.set_attributes(
        {
            "openinference.span.kind": "CHAIN",
            "kestrel.request_type": route.request_type.value,
            "kestrel.pipeline": route.pipeline,
            "kestrel.router.source": route.source.value,
            "kestrel.router.in_scope": route.in_scope,
            "kestrel.router.rules_fired": list(fired),
            "kestrel.router.sensitive": route.signals.sensitive,
            "kestrel.router.manipulation": route.signals.manipulation,
            "kestrel.router.missing_fields": list(route.missing_fields),
            "kestrel.router.cost_usd": result.cost_usd if result else 0.0,
        }
    )
    if route.type_confidence is not None:
        span.set_attribute("kestrel.router.type_confidence", route.type_confidence)
    if route.in_scope_confidence is not None:
        span.set_attribute("kestrel.router.in_scope_confidence", route.in_scope_confidence)
    if route.classified_as is not None:
        span.set_attribute("kestrel.router.classified_as", route.classified_as.value)
    if error:
        span.set_attribute("kestrel.router.classifier_error", error)
    if result:
        span.set_attribute("llm.token_count.prompt", result.llm.input_tokens)
        span.set_attribute("llm.token_count.completion", result.llm.output_tokens)
    if route.signals.sensitive or not content_allowed():
        span.set_attribute(REDACTED_ATTRIBUTE, True)
        return
    span.set_attribute("input.value", turns[-1])
    span.set_attribute(
        "output.value",
        json.dumps(
            {
                "request_type": route.request_type.value,
                "in_scope": route.in_scope,
                "source": route.source.value,
                "type_confidence": route.type_confidence,
                "in_scope_confidence": route.in_scope_confidence,
            }
        ),
    )
