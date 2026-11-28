"""Combining the rules and the classifier into one route (plan, Router stages 2 and 3)."""

from __future__ import annotations

import pytest

from kestrel.domain.models import RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.router_rules import RuleResult
from kestrel.domain.routing import (
    DRAFTED_TYPES,
    PIPELINE_FOR,
    Classification,
    RouteSource,
    RouteThresholds,
    decide_route,
    decision_pipeline,
)

T = RequestType
NONE = RuleResult(None, RequestSignals(), ())
LIMITS = RouteThresholds(type_confidence=0.6, out_of_scope_confidence=0.8)


def classified(request_type: T = T.IN_BUNDLE_REQUEST, **kw) -> Classification:  # type: ignore[no-untyped-def]
    fields = {"type_confidence": 0.9, "in_scope": True, "in_scope_confidence": 0.95}
    fields.update(kw)
    return Classification(request_type=request_type, **fields)  # type: ignore[arg-type]


def test_a_rule_decides_without_the_classifier() -> None:
    rules = RuleResult(T.SENSITIVE, RequestSignals(sensitive=True), ("sensitive.injury",))

    route = decide_route(rules, None, LIMITS)

    assert route.request_type is T.SENSITIVE and route.source is RouteSource.RULES
    assert route.in_scope and route.signals.sensitive and route.fired == ("sensitive.injury",)


def test_a_confident_classification_stands() -> None:
    route = decide_route(NONE, classified(), LIMITS)

    assert route.request_type is T.IN_BUNDLE_REQUEST and route.source is RouteSource.CLASSIFIER
    assert route.type_confidence == 0.9


def test_low_confidence_asks_a_question_instead_of_guessing() -> None:
    route = decide_route(NONE, classified(type_confidence=0.4), LIMITS)

    assert route.request_type is T.VAGUE and route.source is RouteSource.LOW_CONFIDENCE
    assert route.classified_as is T.IN_BUNDLE_REQUEST


def test_a_failed_classifier_also_asks() -> None:
    route = decide_route(NONE, None, LIMITS)

    assert route.request_type is T.VAGUE and route.source is RouteSource.CLASSIFIER_ERROR


class TestInScope:
    def test_confidently_out_of_scope_is_refused(self) -> None:
        route = decide_route(
            NONE, classified(T.POLICY_QUESTION, in_scope=False, in_scope_confidence=0.9), LIMITS
        )

        assert not route.in_scope and route.source is RouteSource.OUT_OF_SCOPE

    def test_a_doubtful_out_of_scope_carries_on(self) -> None:
        route = decide_route(
            NONE, classified(T.POLICY_QUESTION, in_scope=False, in_scope_confidence=0.6), LIMITS
        )

        assert route.in_scope and route.request_type is T.POLICY_QUESTION

    def test_in_scope_is_recorded_separately_from_the_type(self) -> None:
        route = decide_route(NONE, classified(T.POLICY_QUESTION), LIMITS)

        assert route.in_scope and route.in_scope_confidence == 0.95


class TestSafetyFromTheClassifier:
    def test_a_sensitive_classification_sets_the_signal_whatever_the_confidence(self) -> None:
        route = decide_route(NONE, classified(T.SENSITIVE, type_confidence=0.3), LIMITS)

        assert route.request_type is T.SENSITIVE and route.signals.sensitive

    def test_a_manipulation_classification_sets_the_signal(self) -> None:
        route = decide_route(NONE, classified(T.SUSPECTED_MANIPULATION), LIMITS)

        assert route.signals.manipulation

    def test_sensitive_is_never_refused_as_out_of_scope(self) -> None:
        route = decide_route(
            NONE, classified(T.SENSITIVE, in_scope=False, in_scope_confidence=0.99), LIMITS
        )

        assert route.in_scope and route.request_type is T.SENSITIVE


def test_every_request_type_has_a_pipeline() -> None:
    assert set(PIPELINE_FOR) == set(RequestType)
    assert PIPELINE_FOR[T.SENSITIVE] == "guarded_handoff"
    assert PIPELINE_FOR[T.SUSPECTED_MANIPULATION] == "guarded_handoff"
    assert PIPELINE_FOR[T.POLICY_QUESTION] == "grounded_answer"
    assert PIPELINE_FOR[T.IN_BUNDLE_REQUEST] == "rules_first"
    assert PIPELINE_FOR[T.OFF_CATALOGUE] == "react_reflect"


@pytest.mark.parametrize("request_type", [T.OVER_LIMIT_WITH_JUSTIFICATION, T.MULTI_ITEM])
def test_over_limit_and_multi_item_requests_go_to_rules_first(request_type: T) -> None:
    """ADR 0035: the engine and the gate decide them; the gate escalates what needs a person."""
    assert PIPELINE_FOR[request_type] == "rules_first"


class TestDecisionPipelines:
    """Which pipeline decides a submitted request (the decision graph's dispatch)."""

    def test_drafted_types_are_the_requests_the_chat_confirms(self) -> None:
        assert {
            T.IN_BUNDLE_REQUEST,
            T.REPLACEMENT_REFRESH,
            T.OVER_LIMIT_WITH_JUSTIFICATION,
            T.OFF_CATALOGUE,
            T.MULTI_ITEM,
        } == DRAFTED_TYPES

    @pytest.mark.parametrize("request_type", sorted(DRAFTED_TYPES))
    def test_a_drafted_type_is_decided_by_its_routed_pipeline(self, request_type: T) -> None:
        assert decision_pipeline(request_type) == PIPELINE_FOR[request_type]

    @pytest.mark.parametrize("request_type", [T.SENSITIVE, T.SUSPECTED_MANIPULATION])
    def test_a_flagged_request_goes_to_the_guarded_hand_off(self, request_type: T) -> None:
        assert decision_pipeline(request_type) == "guarded_handoff"

    @pytest.mark.parametrize(
        "request_type",
        sorted(set(RequestType) - DRAFTED_TYPES - {T.SENSITIVE, T.SUSPECTED_MANIPULATION}),
    )
    def test_any_other_type_gets_the_engine_and_the_gate(self, request_type: T) -> None:
        # A question or status check is never submitted from chat; if a record has such a
        # type anyway, the deterministic engine and the gate decide it (no model).
        assert decision_pipeline(request_type) == "rules_first"


@pytest.mark.parametrize("bad", [-0.1, 1.1])
def test_confidences_are_probabilities(bad: float) -> None:
    with pytest.raises(ValueError):
        classified(type_confidence=bad)
