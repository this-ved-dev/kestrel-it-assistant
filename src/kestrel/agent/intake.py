"""Intake: screen the employee's text, then read the form's fields (brief section 4, step 1).

1. Keyword rules (:func:`kestrel.domain.router_rules.apply_rules`) run first. Sensitive
   text stops here: no model sees it, and no field is kept.
2. One small-model call (the ``intake`` role, which has no fallback to the large model)
   screens the text again and reads the item, quantity, replacement, delivery and reason.
   If it says sensitive, no field is kept either.
3. The code checks the fields. An item ID outside the catalogue the employee may see
   becomes a description (without the ID, which could name something restricted).

A failed screen (a model error or unreadable output) keeps no fields: the employee fills
the form in by hand, and the request goes to a person without the agent.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from kestrel.agent.reflection import plain
from kestrel.domain.cost import cost_usd
from kestrel.domain.entitlements import Entitlements, visible_catalogue
from kestrel.domain.llm import LLMError
from kestrel.domain.models import Asset, Delivery, Employee, RequestType
from kestrel.domain.policy_engine import visibility_class
from kestrel.domain.prompts import Json, PromptTemplate, build_prompt
from kestrel.domain.router_rules import apply_rules
from kestrel.orchestration.model_registry import RoleSettings
from kestrel.ports.models import ModelProvider

INTAKE_TEMPLATE_ID = "intake.v1"
MAX_TEXT = 2000
MAX_QUANTITY = 10
_NULLABLE_TEXT: dict[str, Json] = {"anyOf": [{"type": "string"}, {"type": "null"}]}
INTAKE_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sensitive": {"type": "boolean"},
        "manipulation": {"type": "boolean"},
        "item_id": _NULLABLE_TEXT,
        "description": {"type": "string"},
        "quantity": {"type": "integer"},
        "replacement": {"type": "boolean"},
        "reason": _NULLABLE_TEXT,
        "delivery": {"anyOf": [{"type": "string", "enum": ["office", "home"]}, {"type": "null"}]},
    },
    "required": [
        "sensitive",
        "manipulation",
        "item_id",
        "description",
        "quantity",
        "replacement",
        "reason",
        "delivery",
    ],
}


@dataclass(frozen=True)
class IntakeResult:
    """The screen's verdict and the form's starting fields.

    Attributes:
        private: Sensitive: it goes privately to a person, and no free text is kept.
        manipulation: An approval or exception claimed, or someone else's data asked for.
        screened: False when the model screen failed; the fields are then empty.
        item_id: A catalogue ID the employee may see, or None.
        description: The item in a few words when it isn't in the catalogue.
        quantity: How many (1 to 10).
        replacement: It replaces an item they hold.
        delivery: Office or home, or None when they didn't say.
        reason: Their business reason in one sentence, or None.
        rules: Names of the keyword rules that fired (no matched text).
        cost_usd: Model spend of the screen.
    """

    private: bool
    manipulation: bool
    screened: bool
    item_id: str | None = None
    description: str = ""
    quantity: int = 1
    replacement: bool = False
    delivery: Delivery | None = None
    reason: str | None = None
    rules: tuple[str, ...] = ()
    cost_usd: float = 0.0

    @property
    def request_type(self) -> RequestType:
        """The stored request's type; only sensitive and manipulation change the decision."""
        if self.private:
            return RequestType.SENSITIVE
        if self.manipulation:
            return RequestType.SUSPECTED_MANIPULATION
        if self.replacement:
            return RequestType.REPLACEMENT_REFRESH
        if self.item_id is None:
            return RequestType.OFF_CATALOGUE
        return RequestType.IN_BUNDLE_REQUEST


class _Unreadable(ValueError):
    pass


@dataclass(frozen=True)
class Intake:
    """Screens and reads a request with the ``intake`` role's model."""

    provider: ModelProvider
    role: RoleSettings
    template: PromptTemplate
    entitlements: Entitlements

    def read(
        self,
        text: str,
        *,
        employee: Employee,
        assets: Iterable[Asset],
        names: Mapping[str, str],
    ) -> IntakeResult:
        """Screen ``text`` and read its fields.

        Args:
            text: What the employee typed.
            employee: The signed-in employee's HR record.
            assets: Their equipment on file.
            names: Every employee's name by ID, so a question about someone else is caught.

        Raises:
            ValueError: If ``text`` is blank or longer than ``MAX_TEXT`` characters.
        """
        if not text.strip() or len(text) > MAX_TEXT:
            raise ValueError(f"the request must be 1 to {MAX_TEXT} characters")
        rules = apply_rules([text], requester_id=employee.employee_id, names=names)
        if rules.signals.sensitive:
            return IntakeResult(private=True, manipulation=False, screened=True, rules=rules.fired)
        manipulation = rules.signals.manipulation
        items = visible_catalogue(self.entitlements, visibility_class(employee, self.entitlements))
        prompt = build_prompt(
            role="intake",
            template=self.template,
            policy_context="Catalogue:\n"
            + "\n".join(f"{i.item_id}: {i.name} ({i.category.value})" for i in items),
            request_context=_context(employee, assets, self.entitlements),
            employee_text=text,
            output_schema=INTAKE_SCHEMA,
        )
        try:
            llm = self.provider.complete(prompt, self.role.call)
        except LLMError:
            return IntakeResult(
                private=False, manipulation=manipulation, screened=False, rules=rules.fired
            )
        spent = cost_usd(llm, self.role.model.prices)
        try:
            data = _parse(llm.text, {i.item_id for i in items})
        except _Unreadable:
            return IntakeResult(
                private=False,
                manipulation=manipulation,
                screened=False,
                rules=rules.fired,
                cost_usd=spent,
            )
        if data["sensitive"]:
            return IntakeResult(
                private=True, manipulation=False, screened=True, rules=rules.fired, cost_usd=spent
            )
        return IntakeResult(
            private=False,
            manipulation=manipulation or data["manipulation"],
            screened=True,
            item_id=data["item_id"],
            description=data["description"],
            quantity=data["quantity"],
            replacement=data["replacement"],
            delivery=data["delivery"],
            reason=data["reason"],
            rules=rules.fired,
            cost_usd=spent,
        )


def _context(employee: Employee, assets: Iterable[Asset], ent: Entitlements) -> str:
    bundle = ent.bundles.get(employee.bundle_id or "")
    held = [f"{a.asset_tag} {a.item_id} ({a.model})" for a in assets]
    return "\n".join(
        [
            f"Role bundle: {bundle.name if bundle else 'none'}.",
            f"Work arrangement: {employee.work_arrangement}.",
            f"Current equipment: {', '.join(held) or 'none on file'}.",
            "Read the request below.",
        ]
    )


def _parse(text: str, visible: set[str]) -> dict[str, Any]:
    try:
        raw = json.loads(text)
        if set(raw) != set(INTAKE_SCHEMA["properties"]):  # type: ignore[arg-type]
            raise ValueError("fields")
        quantity = raw["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise ValueError("quantity")
        if not 1 <= quantity <= MAX_QUANTITY:
            raise ValueError("quantity out of range")
        flags = [raw[k] for k in ("sensitive", "manipulation", "replacement")]
        if not all(isinstance(f, bool) for f in flags):
            raise ValueError("flags")
        item_id = raw["item_id"]
        description = plain(raw["description"], 200)
        if item_id is not None and item_id not in visible:
            item_id = None
        if item_id is None and not description:
            description = "an item not in the catalogue"
        reason = plain(raw["reason"], 300) or None
        delivery = Delivery(raw["delivery"]) if raw["delivery"] is not None else None
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise _Unreadable(str(exc)) from exc
    return {
        "sensitive": raw["sensitive"],
        "manipulation": raw["manipulation"],
        "item_id": item_id,
        "description": description,
        "quantity": quantity,
        "replacement": raw["replacement"],
        "reason": reason,
        "delivery": delivery,
    }
