"""The agent and the gate end to end over the real MCP server, with per-run tokens.

The model is scripted; everything else is real: streamable HTTP, the signed tokens that
bind the run's employee and request, the plain functions and the SQLite store.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from functools import partial

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.adapters.mcp_client.run_tools import McpRunTools
from kestrel.agent.decide import RunDecision, conclude
from kestrel.domain.eligibility import evaluate_for
from kestrel.domain.gate import GateLimits
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.requests import RequestStatus
from kestrel.mcp_server.auth import issue_token
from tests.tools.conftest import AISHA, AS_OF, HANNAH, MARCUS, PRIYA, Env
from tests.tools.serving import KEY, serving

from .conftest import CRITIC, DECIDER, build_agent, record, visibility

LIMITS = GateLimits(cost_threshold_usd=2500, run_cost_ceiling_usd=0.50, signoff_required=True)


@pytest.fixture
def base_url(env: Env) -> Iterator[str]:
    with serving(env.functions) as url:
        yield url


def turn(thought: str, *calls: tuple[str, dict[str, object]]) -> FakeReply:
    return FakeReply(text=f"Thought: {thought}", tool_calls=calls)  # type: ignore[arg-type]


def propose(outcome: str, clauses: list[str], reasons: list[str] | None = None) -> FakeReply:
    return turn(
        "Propose.",
        (
            "propose_decision",
            {
                "outcome": outcome,
                "clauses": clauses,
                "reasons": reasons or [],
                "why": "It rests on the cited clauses.",
                "next_step": "A reviewer or IT follows up.",
                "rationale": "The eligibility check says the same.",
            },
        ),
    )


ACCEPT = FakeReply(text=json.dumps({"verdict": "accept", "problems": [], "feedback": ""}))


def decide(env: Env, base_url: str, model: FakeModel, number: str) -> RunDecision:
    rec = record(env, number)
    tools = McpRunTools(
        url=f"{base_url}/mcp",
        issue_token=partial(issue_token, KEY),
        employee_id=rec.employee_id,
        request_number=number,
        timeout_s=10,
    )
    result = build_agent(model, env).run(
        rec, tools, visibility_class=visibility(env, rec.employee_id)
    )
    assert rec.request is not None
    with env.records.reading() as view:
        employee = view.directory.get(rec.employee_id)
        assets = view.inventory.assets_of(rec.employee_id)
    assert employee is not None
    evaluation = evaluate_for(
        rec.request,
        rec.request_type,
        employee,
        assets,
        env.entitlements.entitlements(),
        AS_OF.date(),
    )
    return conclude(result, rec, evaluation, tools, LIMITS, review_within="2 working days")


def test_priya_monitor_is_approved(env: Env, base_url: str) -> None:
    model = FakeModel()
    number = env.request(PRIYA, "MON-27")
    model.script(
        *DECIDER,
        turn("Role first.", ("get_employee_info", {}), ("get_policy_limits", {})),
        turn("Check it.", ("check_request_eligibility", {"item": "MON-27"})),
        propose("approve", ["EQ-3.1", "EQ-5.1"]),
    )
    model.script(*CRITIC, ACCEPT)

    decision = decide(env, base_url, model, number)

    assert decision.gate.final is Outcome.APPROVE
    assert [s.action for s in decision.steps][:3] == [
        "get_employee_info",
        "get_policy_limits",
        "check_request_eligibility",
    ]


def test_marcus_laptop_denial_awaits_sign_off(env: Env, base_url: str) -> None:
    model = FakeModel()
    number = env.request(MARCUS, "LAP-14-STD", replacement=True)
    model.script(
        *DECIDER,
        turn("Check it.", ("check_request_eligibility", {"item": "LAP-14-STD"})),
        propose("deny", ["EQ-4.1"]),
    )
    model.script(*CRITIC, ACCEPT)

    decision = decide(env, base_url, model, number)

    assert decision.gate.final is Outcome.DENY
    assert decision.gate.status is RequestStatus.AWAITING_SIGNOFF


def test_aisha_gpu_workstation_is_flagged_by_the_agent(env: Env, base_url: str) -> None:
    model = FakeModel()
    number = env.request(AISHA, None, description="GPU workstation", reason="ML training")
    model.script(
        *DECIDER,
        turn("Check it.", ("check_request_eligibility", {"item": "off-catalogue item"})),
        turn(
            "Off-catalogue.",
            ("flag_for_human_review", {"reason": "Off-catalogue GPU workstation."}),
        ),
    )

    decision = decide(env, base_url, model, number)

    assert decision.gate.final is Outcome.ESCALATE and decision.flagged
    assert EscalationReason.OFF_CATALOGUE in decision.gate.reasons
    flag = record(env, number).flag
    assert flag is not None and flag.by == "agent"


def test_hannah_role_change_is_escalated_and_flagged_by_code(env: Env, base_url: str) -> None:
    model = FakeModel()
    number = env.request(HANNAH, "MON-27")
    model.script(
        *DECIDER,
        turn("Check it.", ("check_request_eligibility", {"item": "MON-27"})),
        propose("approve", ["EQ-5.1"]),
    )
    model.script(*CRITIC, ACCEPT)

    decision = decide(env, base_url, model, number)

    assert decision.gate.final is Outcome.ESCALATE
    assert EscalationReason.ROLE_CHANGE_IN_PROGRESS in decision.gate.reasons
    flag = record(env, number).flag
    assert flag is not None and flag.by == "code"
    assert any(s.by == "code" and s.action == "flag_for_human_review" for s in decision.steps)
