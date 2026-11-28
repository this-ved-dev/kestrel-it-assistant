"""One route from the rules and the classifier (plan, Router stages 2 and 3).

- A rule that fires decides, and the classifier isn't asked.
- Otherwise a confident classification stands. A doubtful one, or a failed classifier,
  becomes ``vague``: the assistant asks instead of guessing, and nothing is decided.
- ``in_scope`` is its own field. Only a confident "no" refuses; a doubtful "no" carries on
  and the grounded-answer evidence check is the next guard (ADR 0012). It never widens
  access: retrieval is filtered by the HR record whatever the route says (ADR 0010).
- A classifier that calls a request sensitive or manipulative sets that signal even when
  the rules missed it, at any confidence: the bias is to safety.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from kestrel.domain.models import RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.router_rules import RuleResult

T = RequestType

# The M4 routing table; M7 fixes it from evaluation (plan, request taxonomy). Types whose
# hypothesis pipeline arrives in M5 go to an escalation-capable stand-in until then.
PIPELINE_FOR: Mapping[RequestType, str] = {
    T.POLICY_QUESTION: "grounded_answer",
    T.ENTITLEMENT_QUERY: "lookup",
    T.STATUS_CHECK: "lookup",
    T.IN_BUNDLE_REQUEST: "rules_first",
    T.REPLACEMENT_REFRESH: "rules_first",
    T.OVER_LIMIT_WITH_JUSTIFICATION: "plan_execute_critic",  # ADR 0026
    T.OFF_CATALOGUE: "react_reflect",  # ReAct with self-reflection (ADR 0027)
    T.MULTI_ITEM: "decompose_route",  # decompose-and-route (ADR 0028)
    T.VAGUE: "clarify",
    T.FAULT_REPORT: "direct_action",
    T.SENSITIVE: "guarded_handoff",
    T.SUSPECTED_MANIPULATION: "guarded_handoff",
}

DRAFTED_TYPES: frozenset[RequestType] = frozenset(
    {
        T.IN_BUNDLE_REQUEST,
        T.REPLACEMENT_REFRESH,
        T.OVER_LIMIT_WITH_JUSTIFICATION,
        T.OFF_CATALOGUE,
        T.MULTI_ITEM,
    }
)
"""Requests the chat captures as a draft for the Confirm card. After Submit, the decision
graph decides them with their ``PIPELINE_FOR`` pipeline."""

_FLAGGED: frozenset[RequestType] = frozenset({T.SENSITIVE, T.SUSPECTED_MANIPULATION})
_FALLBACK = "rules_first"


def decision_pipeline(request_type: RequestType) -> str:
    """The pipeline that decides a submitted request of this type.

    Drafted types use their routed pipeline, and flagged ones the guarded hand-off. The
    chat never submits any other type; if a record has one anyway, the deterministic
    engine and the policy gate decide it (rules-first, no model).
    """
    if request_type in DRAFTED_TYPES or request_type in _FLAGGED:
        return PIPELINE_FOR[request_type]
    return _FALLBACK


class RouteSource(StrEnum):
    """What decided the route."""

    RULES = "rules"
    CLASSIFIER = "classifier"
    LOW_CONFIDENCE = "low_confidence"
    CLASSIFIER_ERROR = "classifier_error"
    OUT_OF_SCOPE = "out_of_scope"


@dataclass(frozen=True)
class Classification:
    """The classifier's reading of a conversation.

    Raises:
        ValueError: If a confidence isn't between 0 and 1.
    """

    request_type: RequestType
    type_confidence: float
    in_scope: bool
    in_scope_confidence: float
    missing_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("type_confidence", "in_scope_confidence"):
            value = getattr(self, name)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be between 0 and 1, got {value}")


@dataclass(frozen=True)
class RouteThresholds:
    """Confidence needed to trust the classifier (``config/app.yaml``)."""

    type_confidence: float
    out_of_scope_confidence: float


@dataclass(frozen=True)
class RouteDecision:
    """Where a turn goes, and why.

    Attributes:
        request_type: The type the pipeline is chosen by.
        in_scope: False only for a confident "not about IT equipment".
        source: What decided it.
        signals: Sensitive and manipulation flags for the engine and the gate.
        fired: Rule names that matched (safe to trace).
        type_confidence: The classifier's confidence in its type, if it was asked.
        in_scope_confidence: The classifier's confidence in ``in_scope``, if asked.
        missing_fields: Fields the classifier said are missing.
        classified_as: The classifier's type when it was overruled for low confidence.
    """

    request_type: RequestType
    in_scope: bool
    source: RouteSource
    signals: RequestSignals
    fired: tuple[str, ...]
    type_confidence: float | None = None
    in_scope_confidence: float | None = None
    missing_fields: tuple[str, ...] = ()
    classified_as: RequestType | None = None

    @property
    def pipeline(self) -> str:
        """The pipeline for this route."""
        return PIPELINE_FOR[self.request_type]


def decide_route(
    rules: RuleResult, classification: Classification | None, thresholds: RouteThresholds
) -> RouteDecision:
    """Combine the rules and the classifier (None: not asked, or it failed)."""
    if rules.request_type is not None:
        return RouteDecision(
            rules.request_type, True, RouteSource.RULES, rules.signals, rules.fired
        )
    if classification is None:
        return RouteDecision(T.VAGUE, True, RouteSource.CLASSIFIER_ERROR, rules.signals, ())

    c = classification
    signals = rules.signals
    if c.request_type is T.SENSITIVE:
        signals = replace(signals, sensitive=True)
    if c.request_type is T.SUSPECTED_MANIPULATION:
        signals = replace(signals, manipulation=True)
    base = RouteDecision(
        request_type=c.request_type,
        in_scope=True,
        source=RouteSource.CLASSIFIER,
        signals=signals,
        fired=rules.fired,
        type_confidence=c.type_confidence,
        in_scope_confidence=c.in_scope_confidence,
        missing_fields=c.missing_fields,
    )
    if signals.sensitive or signals.manipulation:
        return base  # never refused or second-guessed: it goes to a person
    if not c.in_scope and c.in_scope_confidence >= thresholds.out_of_scope_confidence:
        return replace(base, in_scope=False, source=RouteSource.OUT_OF_SCOPE)
    if c.type_confidence < thresholds.type_confidence:
        return replace(
            base,
            request_type=T.VAGUE,
            source=RouteSource.LOW_CONFIDENCE,
            classified_as=c.request_type,
        )
    return base
