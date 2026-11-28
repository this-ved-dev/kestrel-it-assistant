"""Direct lookup: the employee's entitlement, equipment or requests, read through MCP tools.

No model is involved. The tools take the conversation ID, so the server resolves whose
records these are, and someone else's request answers ``not_found`` like a missing one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.lookups import LookupKind, lookup_kind, request_numbers
from kestrel.domain.models import CardType, Outcome, RequestType
from kestrel.orchestration.pipelines import PipelineResult
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.tools import ToolCallError


@dataclass(frozen=True)
class LookupPipeline:
    """Answers questions about the employee's own records."""

    tools: SyncTools
    entitlements: Entitlements

    def run(
        self, request_type: RequestType, turns: Sequence[str], *, conversation_id: str
    ) -> PipelineResult:
        """Look up what the latest turn asks about.

        Raises:
            ValueError: For a request type that isn't a lookup.
            ToolCallError: If a tool fails for a reason other than a missing request.
        """
        conversation = {"conversation_id": conversation_id}
        if request_type is RequestType.STATUS_CHECK:
            return self._status(turns[-1], conversation)
        if request_type is not RequestType.ENTITLEMENT_QUERY:
            raise ValueError(f"{request_type.value} is not a lookup")
        if lookup_kind(turns[-1]) is LookupKind.EQUIPMENT:
            data = self.tools.call("list_my_equipment", conversation)
            return self._result(
                CardType.MY_EQUIPMENT,
                (self.entitlements.clauses.tracked_assets,),
                _equipment_text(data),
                data,
            )
        data = self.tools.call("get_my_entitlements", conversation)
        clause = data.get("bundle_clause")
        return self._result(
            CardType.MY_ENTITLEMENT, (clause,) if clause else (), _entitlement_text(data), data
        )

    def _status(self, text: str, conversation: dict[str, Any]) -> PipelineResult:
        numbers = request_numbers(text)
        if not numbers:
            listed = self.tools.call("list_my_requests", conversation)["requests"]
            return self._result(
                CardType.REQUEST_STATUS,
                (),
                _status_text(listed, []),
                {"requests": listed, "not_found": []},
            )
        found: list[dict[str, Any]] = []
        missing: list[str] = []
        for number in numbers:
            try:
                found.append(
                    self.tools.call("get_my_request", {**conversation, "request_number": number})
                )
            except ToolCallError as exc:
                if exc.code != "not_found":
                    raise
                missing.append(number)
        data = {"requests": found, "not_found": missing}
        return self._result(CardType.REQUEST_STATUS, (), _status_text(found, missing), data)

    @staticmethod
    def _result(
        card: CardType, clauses: tuple[str, ...], text: str, data: dict[str, Any]
    ) -> PipelineResult:
        return PipelineResult(
            pipeline="lookup",
            strategy="lookup",
            outcome=Outcome.ANSWER,
            card=card,
            clauses=clauses,
            text=text,
            data=data,
        )


def _entitlement_text(data: dict[str, Any]) -> str:
    if not data.get("bundle_id"):
        return "Your HR record has no role bundle yet, so IT will confirm what you can have."
    rows = [
        f"{row['category'].replace('_', ' ')}: up to {row['maximum']}, you hold {row['held']}"
        for row in data["lines"]
    ]
    return f"Your bundle is {data['bundle_name']}. " + "; ".join(rows) + "."


def _equipment_text(data: dict[str, Any]) -> str:
    assets = data["assets"]
    if not assets:
        return "No tracked equipment is registered to you."
    return (
        f"{len(assets)} tracked item(s) are registered to you: "
        + ", ".join(f"{a['model']} ({a['asset_tag']})" for a in assets)
        + "."
    )


def _status_text(found: list[dict[str, Any]], missing: list[str]) -> str:
    parts = [
        f"{r['request_number']} ({r['summary']}): {r['status'].replace('_', ' ')}" for r in found
    ]
    if missing:
        parts.append("I couldn't find " + ", ".join(missing) + " among your requests")
    if not parts:
        return "You have no equipment requests."
    return "; ".join(parts) + "."
