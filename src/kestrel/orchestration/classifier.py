"""The router's classifier stage: one structured-output call on the ``router`` role.

Only messages no rule decided reach it. The call runs inside ``sensitive_content()``, so no
span (including a model instrumentor's) exports the employee's text: the router span adds
the content back after classification, and only when the message isn't sensitive.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMError, LLMResult
from kestrel.domain.models import RequestType
from kestrel.domain.prompts import Json, PromptTemplate, build_prompt
from kestrel.domain.routing import Classification
from kestrel.ports.models import ModelProvider
from kestrel.telemetry.llm import traced_complete
from kestrel.telemetry.redaction import sensitive_content

ROUTER_TEMPLATE_ID = "router.v2"
MISSING_FIELDS = ("item", "quantity", "delivery", "justification", "which_request")
CLASSIFICATION_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "request_type": {"type": "string", "enum": [t.value for t in RequestType]},
        "type_confidence": {"type": "number"},
        "in_scope": {"type": "boolean"},
        "in_scope_confidence": {"type": "number"},
        "missing_fields": {
            "type": "array",
            "items": {"type": "string", "enum": list(MISSING_FIELDS)},
        },
    },
    "required": [
        "request_type",
        "type_confidence",
        "in_scope",
        "in_scope_confidence",
        "missing_fields",
    ],
}


class ClassificationError(Exception):
    """The classifier failed or returned something unusable."""


@dataclass(frozen=True)
class ClassifierResult:
    """A classification and what it cost."""

    classification: Classification
    cost_usd: float
    llm: LLMResult


@dataclass(frozen=True)
class ModelTurnClassifier:
    """Classifies a conversation with the ``router`` role's model."""

    provider: ModelProvider
    call: CallSettings
    prices: Prices
    template: PromptTemplate

    def classify(self, turns: Sequence[str]) -> ClassifierResult:
        """Classify the conversation as it stands after the latest turn.

        Raises:
            ClassificationError: On a model error or output that doesn't fit the schema.
        """
        prompt = build_prompt(
            role="router",
            template=self.template,
            request_context=f"Conversation so far ({len(turns)} employee turn(s), oldest first).",
            employee_text=_numbered(turns),
            output_schema=CLASSIFICATION_SCHEMA,
        )
        try:
            with sensitive_content():
                llm, cost = traced_complete(self.provider, prompt, self.call, self.prices)
        except LLMError as exc:
            raise ClassificationError(type(exc).__name__) from exc
        return ClassifierResult(_parse(llm.text), cost, llm)


def _numbered(turns: Sequence[str]) -> str:
    if len(turns) == 1:
        return turns[0]
    return "\n".join(f"Turn {i}: {t}" for i, t in enumerate(turns, start=1))


def _parse(text: str) -> Classification:
    try:
        data = json.loads(text)
        missing = tuple(str(f) for f in data.get("missing_fields", []))
        if not set(missing) <= set(MISSING_FIELDS):
            raise ValueError("unknown missing field")
        return Classification(
            request_type=RequestType(data["request_type"]),
            type_confidence=float(data["type_confidence"]),
            in_scope=bool(data["in_scope"]),
            in_scope_confidence=float(data["in_scope_confidence"]),
            missing_fields=missing,
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ClassificationError("malformed_output") from exc
