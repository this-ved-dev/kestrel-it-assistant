"""Rebuild the engine's ``Evaluation`` from the ``check_policy`` tool's output, for the gate.

The engine runs in the MCP server, where the full records are; the gate runs in the graph.
The rebuilt evaluation must equal the engine's exactly (``tests/orchestration``), and
anything that doesn't fit is refused rather than guessed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import EscalationReason, Outcome, RequestLine
from kestrel.domain.policy_engine import Evaluation, LineEvaluation, RuleCheck


class PolicyCheckError(Exception):
    """The tool's output isn't a valid evaluation for this catalogue."""


def evaluation_from_view(view: Mapping[str, Any], entitlements: Entitlements) -> Evaluation:
    """The ``Evaluation`` a ``check_policy`` result describes.

    Raises:
        PolicyCheckError: On a missing or malformed field, or a catalogue item that
            doesn't exist.
    """
    try:
        return Evaluation(
            outcome=Outcome(view["outcome"]),
            reasons=_reasons(view["reasons"]),
            clauses=tuple(str(c) for c in view["clauses"]),
            next_steps=tuple(str(c) for c in view["next_steps"]),
            lines=tuple(_line(raw, entitlements) for raw in view["lines"]),
            checks=tuple(_check(raw) for raw in view["checks"]),
            total_cost_usd=int(view["total_cost_usd"]),
            cost_tier=str(view["cost_tier"]),
        )
    except PolicyCheckError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise PolicyCheckError(f"malformed policy check: {exc}") from exc


def _reasons(raw: Any) -> tuple[EscalationReason, ...]:
    return tuple(EscalationReason(r) for r in raw)


def _line(raw: Mapping[str, Any], entitlements: Entitlements) -> LineEvaluation:
    item_id = raw["item_id"]
    item = None
    if raw["in_catalogue"]:
        item = entitlements.catalogue.get(item_id) if item_id is not None else None
        if item is None:
            raise PolicyCheckError(f"{item_id!r} is not in the catalogue")
    return LineEvaluation(
        line=RequestLine(
            item_id=item_id,
            quantity=int(raw["quantity"]),
            replacement=bool(raw["replacement"]),
            description=str(raw["description"]),
            replaces_asset_tag=raw["replaces_asset_tag"],
        ),
        item=item,
        outcome=Outcome(raw["outcome"]),
        clauses=tuple(str(c) for c in raw["clauses"]),
        reasons=_reasons(raw["reasons"]),
        detail=str(raw["detail"]),
        held=raw["held"],
        maximum=raw["maximum"],
    )


def _check(raw: Mapping[str, Any]) -> RuleCheck:
    reason = raw["reason"]
    return RuleCheck(
        rule=str(raw["rule"]),
        outcome=Outcome(raw["outcome"]),
        clauses=tuple(str(c) for c in raw["clauses"]),
        detail=str(raw["detail"]),
        reason=EscalationReason(reason) if reason is not None else None,
        next_step=raw["next_step"],
    )
