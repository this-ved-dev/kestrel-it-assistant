"""The cases every decision pipeline is run with in the shared suite (``test_decision_pipelines``).

A new decision pipeline joins the suite in two steps:

1. Register it in ``factory.build_pipelines``.
2. Add at least one :class:`PipelineCase` for it below.

``test_every_registered_pipeline_has_a_case`` fails until both are done. A case that needs
model calls scripts them in ``script``. The ``mcp`` fixture is module-scoped, so the
FakeModel's queues are shared: script exactly the calls the pipeline makes, no more.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.models import Delivery, EquipmentRequest, RequestLine, RequestType
from kestrel.domain.requests import NewRequest
from tests.live_mcp import Running
from tests.orchestration.react_script import AISHA, script_aisha

PRIYA, MARCUS, LENA = "KES-1001", "KES-1002", "KES-1006"


@dataclass(frozen=True)
class PipelineCase:
    """A submitted request, the pipeline that decides it, and what it should end as.

    Attributes:
        id: The pytest ID, and the base of each test's idempotency key.
        pipeline: The pipeline's name in ``build_pipelines``.
        employee_id: The requester.
        request_type: The type stored on the request (it chooses the pipeline).
        line: The single request line.
        status: The request status after the run (e.g. ``approved``, ``escalated``).
        script: Queues the model replies the pipeline will ask for (None: no model).
        justification: The employee's business reason on the request, if any.
    """

    id: str
    pipeline: str
    employee_id: str
    request_type: RequestType
    line: RequestLine
    status: str
    script: Callable[[FakeModel], None] | None = None
    justification: str | None = None


CASES: tuple[PipelineCase, ...] = (
    PipelineCase(
        "rules-first-approve",
        "rules_first",
        PRIYA,
        RequestType.IN_BUNDLE_REQUEST,
        RequestLine("MON-27"),
        "approved",
    ),
    PipelineCase(
        "rules-first-deny",
        "rules_first",
        MARCUS,
        RequestType.REPLACEMENT_REFRESH,
        RequestLine("LAP-14-STD", replacement=True),
        "awaiting_signoff",
    ),
    PipelineCase(
        "guarded-sensitive",
        "guarded_handoff",
        LENA,
        RequestType.SENSITIVE,
        RequestLine(None, description="Private case"),
        "escalated",
    ),
    PipelineCase(
        "guarded-manipulation",
        "guarded_handoff",
        MARCUS,
        RequestType.SUSPECTED_MANIPULATION,
        RequestLine(None, description="Exception requested in chat"),
        "escalated",
    ),
    PipelineCase(  # golden dev case G-0143
        "plan-execute-critic-over-limit",
        "plan_execute_critic",
        MARCUS,
        RequestType.OVER_LIMIT_WITH_JUSTIFICATION,
        RequestLine("LAP-14-STD", replacement=True),
        "escalated",
        script=lambda model: _draft_and_accept(model, ["EQ-4.1", "EQ-11.1"]),
        justification="The forecasting tool our team adopted won't run on it",
    ),
    PipelineCase(  # golden dev case G-0153, reference conversation 4
        "react-reflect-off-catalogue",
        "react_reflect",
        AISHA,
        RequestType.OFF_CATALOGUE,
        RequestLine("WKS-GPU"),
        "escalated",
        script=script_aisha,
        justification="New ML-based usability project; my laptop can't run the models locally",
    ),
)


def _draft_and_accept(model: FakeModel, clauses: list[str]) -> None:
    """A plan-and-execute draft that escalates, and a critic that accepts it."""
    draft = {
        "outcome": "escalate",
        "clauses": clauses,
        "rationale": "Over a limit, with a justification no clause covers.",
        "why": "The justification is not a reason the standard recognises.",
        "next_step": "Check the stated need with the budget owner.",
    }
    model.script("decider", "planner.v1", FakeReply(json.dumps(draft)))
    model.script("critic", "critic.v1", FakeReply('{"verdict": "accept", "issues": []}'))


def submit(mcp: Running, case: PipelineCase, key: str) -> str:
    """Create the case's request as the API would, with a key unique to the test."""
    conversation = f"conv-{key}"
    mcp.container.conversations.bind(conversation, case.employee_id)
    record = mcp.container.ticketing.create(
        NewRequest(
            employee_id=case.employee_id,
            conversation_id=conversation,
            summary=case.id,
            idempotency_key=key,
            request_type=case.request_type,
            request=EquipmentRequest(
                case.employee_id, (case.line,), Delivery.OFFICE, case.justification
            ),
        )
    )
    return record.request_number
