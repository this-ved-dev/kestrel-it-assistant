"""The extractor: the employee's words to a structured request, for the Confirm request card.

The model fills fields; the code checks them. Item IDs must come from the catalogue the
employee's visibility class may see. Anything else becomes an off-catalogue description
(without the unknown ID, which could name something restricted), so the deterministic
engine, not the model, decides what the item is.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.cost import Prices
from kestrel.domain.entitlements import Entitlements, visible_catalogue
from kestrel.domain.llm import CallSettings, LLMError, LLMResult
from kestrel.domain.models import Delivery, RequestLine
from kestrel.domain.prompts import Json, PromptTemplate, build_prompt
from kestrel.ports.models import ModelProvider
from kestrel.telemetry.llm import traced_complete

EXTRACTOR_TEMPLATE_ID = "extractor.v3"
MAX_QUANTITY = 10
EXTRACT_MISSING = ("item", "quantity", "delivery")
_LINE: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "item_id": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "quantity": {"type": "integer"},
        "replacement": {"type": "boolean"},
        "description": {"type": "string"},
    },
    "required": ["item_id", "quantity", "replacement", "description"],
}
EXTRACTION_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "lines": {"type": "array", "items": _LINE},
        "justification": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "delivery": {"anyOf": [{"type": "string", "enum": ["office", "home"]}, {"type": "null"}]},
        "missing_fields": {
            "type": "array",
            "items": {"type": "string", "enum": list(EXTRACT_MISSING)},
        },
    },
    "required": ["lines", "justification", "delivery", "missing_fields"],
}


class ExtractionError(Exception):
    """The extractor failed or returned something unusable."""


@dataclass(frozen=True)
class Extraction:
    """A draft request for the Confirm card.

    Attributes:
        lines: The items, checked against the visible catalogue.
        justification: The employee's reason, or None.
        delivery: Office or home, or None when they didn't say.
        missing_fields: What still has to be asked or chosen on the card.
        unknown_items: IDs the model gave that aren't in the visible catalogue.
    """

    lines: tuple[RequestLine, ...]
    justification: str | None
    delivery: Delivery | None
    missing_fields: tuple[str, ...]
    unknown_items: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        """True when there is at least one line and no item or quantity is missing."""
        return bool(self.lines) and not {"item", "quantity"} & set(self.missing_fields)


@dataclass(frozen=True)
class ExtractionResult:
    """An extraction and what it cost."""

    extraction: Extraction
    cost_usd: float
    llm: LLMResult


@dataclass(frozen=True)
class Extractor:
    """Extracts a request with the ``extractor`` role's model."""

    provider: ModelProvider
    call: CallSettings
    prices: Prices
    template: PromptTemplate
    entitlements: Entitlements

    def extract(
        self, turns: Sequence[str], *, visibility_class: str, context: str = ""
    ) -> ExtractionResult:
        """Extract the request the conversation describes.

        Args:
            turns: The employee's turns, oldest first.
            visibility_class: The employee's class; it picks the catalogue shown.
            context: Trusted facts for the request context (role bundle, work arrangement,
                current equipment).

        Raises:
            ExtractionError: On a model error or output that doesn't fit the schema.
        """
        items = visible_catalogue(self.entitlements, visibility_class)
        catalogue = "Catalogue:\n" + "\n".join(
            f"{i.item_id}: {i.name} ({i.category.value})" for i in items
        )
        prompt = build_prompt(
            role="extractor",
            template=self.template,
            policy_context=catalogue,
            request_context=context or "Extract the request.",
            employee_text="\n".join(turns),
            output_schema=EXTRACTION_SCHEMA,
        )
        try:
            llm, cost = traced_complete(self.provider, prompt, self.call, self.prices)
        except LLMError as exc:
            raise ExtractionError(type(exc).__name__) from exc
        extraction = _parse(llm.text, {i.item_id for i in items})
        return ExtractionResult(extraction, cost, llm)


def _parse(text: str, visible: set[str]) -> Extraction:
    try:
        data = json.loads(text)
        lines: list[RequestLine] = []
        unknown: list[str] = []
        for raw in data["lines"]:
            quantity = int(raw["quantity"])
            if not 1 <= quantity <= MAX_QUANTITY:
                raise ValueError(f"quantity {quantity} out of range")
            item_id = raw["item_id"]
            description = str(raw.get("description") or "").strip()
            if item_id is not None and item_id not in visible:
                unknown.append(str(item_id))
                item_id = None
                description = description or "an item not in the catalogue"
            lines.append(
                RequestLine(
                    item_id=item_id,
                    quantity=quantity,
                    replacement=bool(raw["replacement"]),
                    description=description,
                )
            )
        delivery = Delivery(data["delivery"]) if data["delivery"] else None
        missing = [str(f) for f in data["missing_fields"]]
        if not set(missing) <= set(EXTRACT_MISSING):
            raise ValueError("unknown missing field")
        if lines and delivery is None and "delivery" not in missing:
            missing.append("delivery")  # asked only once there is something to deliver
        if not lines and "item" not in missing:
            missing.append("item")
        justification = data["justification"]
        return Extraction(
            lines=tuple(lines),
            justification=str(justification).strip() if justification else None,
            delivery=delivery,
            missing_fields=tuple(missing),
            unknown_items=tuple(unknown),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ExtractionError("malformed_output") from exc
