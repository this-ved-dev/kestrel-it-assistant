"""conclude: the policy gate decides what the agent proposed, and code flags what it must."""

from __future__ import annotations

from typing import Any

import pytest

from kestrel.agent.decide import conclude
from kestrel.agent.loop import AgentResult
from kestrel.agent.reflection import Draft
from kestrel.domain.eligibility import evaluate_for
from kestrel.domain.gate import GateLimits
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.policy_engine import Evaluation
from kestrel.domain.requests import RequestStatus, Step
from kestrel.ports.tools import ToolCallError
from tests.tools.conftest import AISHA, AS_OF, HANNAH, MARCUS, PRIYA, Env

from .conftest import LocalTools, record

R = EscalationReason
LIMITS = GateLimits(cost_threshold_usd=2500, run_cost_ceiling_usd=0.50, signoff_required=True)
AGENT_STEP = Step("tool", "Check it.", "check_request_eligibility", {"item": "MON-27"}, "ok")


def evaluation(env: Env, number: str) -> Evaluation:
    rec = record(env, number)
    assert rec.request is not None
    ent = env.entitlements.entitlements()
    with env.records.reading() as view:
        employee = view.directory.get(rec.employee_id)
        assets = view.inventory.assets_of(rec.employee_id)
    assert employee is not None
    return evaluate_for(rec.request, rec.request_type, employee, assets, ent, AS_OF.date())


def draft(outcome: str, clauses: tuple[str, ...], reasons: tuple[R, ...] = ()) -> Draft:
    return Draft(
        outcome=Outcome(outcome),
        clauses=clauses,
        dropped=(),
        reasons=reasons,
        why="It rests on the cited clauses.",
        next_step="IT will follow up.",
        rationale="The check says the same.",
    )


def result(**fields: Any) -> AgentResult:
    defaults: dict[str, Any] = {
        "draft": None,
        "flagged": False,
        "flag_reason": "",
        "steps": (AGENT_STEP,),
        "dropped": (),
        "cost_usd": 0.02,
        "model_calls": 3,
        "revisions": 0,
        "stopped": None,
    }
    return AgentResult(**{**defaults, **fields})


def decide(env: Env, tools: LocalTools, number: str, agent: AgentResult, **kwargs: Any) -> Any:
    tools.number = number
    return conclude(
        agent,
        record(env, number),
        evaluation(env, number),
        tools,
        kwargs.pop("limits", LIMITS),
        review_within="2 working days",
        **kwargs,
    )


class TestTheGateDecides:
    def test_an_approval_the_engine_agrees_with_stands(self, env: Env, tools: LocalTools) -> None:
        number = env.request(PRIYA, "MON-27")

        decision = decide(env, tools, number, result(draft=draft("approve", ("EQ-3.1", "EQ-5.1"))))

        assert decision.gate.final is Outcome.APPROVE
        assert decision.gate.status is RequestStatus.APPROVED
        assert "flag_for_human_review" not in tools.names()
        assert decision.steps[0] == AGENT_STEP
        assert decision.steps[-1].kind == "gate" and decision.steps[-1].by == "code"
        assert decision.explanation.startswith("Approved under EQ-3.1, EQ-5.1.")
        assert "deliver" not in decision.explanation  # nothing the records do not confirm

    def test_a_denial_waits_for_sign_off_and_is_not_called_final(
        self, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(MARCUS, "LAP-14-STD", replacement=True)

        decision = decide(env, tools, number, result(draft=draft("deny", ("EQ-4.1",))))

        assert decision.gate.final is Outcome.DENY
        assert decision.gate.status is RequestStatus.AWAITING_SIGNOFF
        assert "denied" not in decision.explanation.lower()
        assert "reviewer" in decision.explanation

    def test_the_agent_flag_escalates_without_a_second_flag(
        self, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(AISHA, None, description="GPU workstation")

        decision = decide(env, tools, number, result(flagged=True, flag_reason="Off-catalogue."))

        assert decision.gate.final is Outcome.ESCALATE
        assert R.FLAGGED_FOR_REVIEW in decision.gate.reasons
        assert "flag_for_human_review" not in tools.names()
        assert decision.flagged


class TestCodeFlags:
    def test_an_approval_the_engine_escalates_is_flagged_by_code(
        self, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(HANNAH, "MON-27")

        decision = decide(env, tools, number, result(draft=draft("approve", ("EQ-5.1",))))

        assert decision.gate.final is Outcome.ESCALATE
        [flag] = [c for c in tools.calls if c[0] == "flag_for_human_review"]
        assert flag[1]["employee_id"] == HANNAH and flag[1]["request"] == number
        assert flag[2] == "code"
        [step] = [s for s in decision.steps if s.action == "flag_for_human_review"]
        assert step.by == "code" and step.kind == "tool"
        rec = record(env, number)
        assert rec.flag is not None and rec.flag.by == "code"
        assert decision.flagged

    def test_a_run_that_stopped_is_escalated_and_flagged(self, env: Env, tools: LocalTools) -> None:
        number = env.request(PRIYA, "MON-27")

        decision = decide(env, tools, number, result(stopped="step_cap"))

        assert decision.gate.final is Outcome.ESCALATE
        assert R.NO_SUPPORTING_POLICY in decision.gate.reasons
        assert "flag_for_human_review" in tools.names()

    def test_a_failed_code_flag_still_escalates(self, env: Env, tools: LocalTools) -> None:
        number = env.request(HANNAH, "MON-27")
        tools.fail["flag_for_human_review"] = ToolCallError("unavailable", "down")

        decision = decide(env, tools, number, result(draft=draft("approve", ("EQ-5.1",))))

        assert decision.gate.final is Outcome.ESCALATE and not decision.flagged
        [step] = [s for s in decision.steps if s.action == "flag_for_human_review"]
        assert step.observation == "[unavailable] down" and step.by == "code"

    def test_the_cost_ceiling_counts_the_intake(self, env: Env, tools: LocalTools) -> None:
        number = env.request(PRIYA, "MON-27")
        agent = result(draft=draft("approve", ("EQ-3.1", "EQ-5.1")), cost_usd=0.2)

        decision = decide(env, tools, number, agent, prior_cost_usd=0.4)

        assert decision.gate.final is Outcome.ESCALATE
        assert R.RUN_COST_CEILING in decision.gate.reasons
        assert decision.cost_usd == pytest.approx(0.2)


def test_the_gate_step_says_what_it_overrode(env: Env, tools: LocalTools) -> None:
    number = env.request(HANNAH, "MON-27")

    decision = decide(env, tools, number, result(draft=draft("approve", ("EQ-5.1",))))

    gate = decision.steps[-1]
    assert gate.action == "policy gate"
    assert gate.observation.startswith("Escalated.")
    assert "approve became escalate" in gate.observation
