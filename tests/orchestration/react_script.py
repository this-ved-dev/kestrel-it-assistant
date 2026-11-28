"""Scripted model replies for the ReAct-with-reflection pipeline (ADR 0027).

The decider is scripted per ``("decider", REACT_TEMPLATE_ID)`` and the critic per
``("critic", "react_critic.v1")``. A decider turn either uses tools (:func:`use`) or
proposes a decision (:func:`propose`); the critic accepts or asks for a revision
(:func:`critique`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.prompts import Json
from kestrel.orchestration.pipelines.react_reflect import REACT_TEMPLATE_ID

DECIDER = ("decider", REACT_TEMPLATE_ID)
CRITIC = ("critic", "react_critic.v1")
AISHA = "KES-1003"
AISHA_CLAUSES = ("EQ-3.3", "EQ-11.2", "EQ-6.1")  # golden dev case G-0153
AISHA_WHY = (
    "Role and equipment mismatch with a stated business justification: a GPU "
    "workstation is not in the Design and UX bundle, and the total is above the "
    "exception threshold."
)
AISHA_NEXT = "Needs manager and budget-owner sign-off before a workstation is ordered."


def use(*calls: str | tuple[str, dict[str, Json]]) -> FakeReply:
    """A decider turn that calls tools: a name (no arguments) or ``(name, arguments)``."""
    return FakeReply(
        tool_calls=tuple((c, {}) if isinstance(c, str) else c for c in calls),
    )


def proposal(
    outcome: str = "escalate",
    clauses: Sequence[str] = AISHA_CLAUSES,
    reasons: Sequence[str] = ("off_catalogue", "over_cost_threshold"),
    why: str = AISHA_WHY,
    next_step: str = AISHA_NEXT,
    rationale: str = "The engine escalates: the item is outside the bundle and over $2,500.",
) -> dict[str, Json]:
    """The ``propose_decision`` arguments."""
    return {
        "outcome": outcome,
        "clauses": list(clauses),
        "reasons": list(reasons),
        "why": why,
        "next_step": next_step,
        "rationale": rationale,
    }


def propose(**fields: object) -> FakeReply:
    """A decider turn that proposes a decision."""
    return FakeReply(tool_calls=(("propose_decision", proposal(**fields)),))  # type: ignore[arg-type]


def critique(
    verdict: str = "accept", problems: Sequence[str] = (), feedback: str = ""
) -> FakeReply:
    """The critic's structured verdict."""
    return FakeReply(
        text=json.dumps({"verdict": verdict, "problems": list(problems), "feedback": feedback})
    )


def script_aisha(model: FakeModel) -> None:
    """Reference 4: look up the evidence, propose an escalation, the critic accepts."""
    model.script(
        *DECIDER,
        use("get_requester_entitlements", "list_requester_equipment", "check_policy"),
        propose(),
    )
    model.script(*CRITIC, critique())
