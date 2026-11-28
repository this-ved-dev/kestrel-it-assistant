"""Each pipeline's ``lines`` keyword (ADR 0028): it decides only those request lines.

A line-scoped run leaves the request-level checks (employee record, delivery, the cost
threshold) to decompose-and-route, and a model pipeline sees only its lines in its request
context and in the ``check_policy`` result it reads.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import pytest

from kestrel.adapters.fake.model import FakeCall, FakeModel
from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.domain.models import (
    Delivery,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.prompts import TextBlock, ToolResultBlock
from kestrel.domain.requests import NewRequest
from kestrel.factory import build_pipelines
from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.orchestration.pipelines import DecisionPipeline
from kestrel.orchestration.tools import SyncTools
from tests.live_mcp import Running
from tests.orchestration.pipeline_cases import ETHAN, MARCUS, _draft_and_accept
from tests.orchestration.react_script import AISHA, script_aisha

R = EscalationReason
PLAIN = RequestSignals()
HANNAH = "KES-1013"  # a role change in progress (golden G-0185)
FORECAST = "The forecasting tool our team adopted won't run on it"


@pytest.fixture
def model(mcp: Running) -> FakeModel:
    provider = mcp.container.model_provider
    assert isinstance(provider, FakeModel)
    return provider


@pytest.fixture
def pipelines(mcp: Running) -> Mapping[str, DecisionPipeline]:
    gateway = McpToolGateway(mcp.url, token=lambda: mcp.token(READ_ROLE, WRITE_ROLE))
    return build_pipelines(mcp.container, SyncTools(gateway))


def submit(
    mcp: Running,
    employee_id: str,
    key: str,
    *lines: RequestLine,
    justification: str | None = None,
) -> str:
    conversation = f"conv-{key}"
    mcp.container.conversations.bind(conversation, employee_id)
    record = mcp.container.ticketing.create(
        NewRequest(
            employee_id=employee_id,
            conversation_id=conversation,
            summary="Line-scoped run",
            idempotency_key=key,
            request_type=RequestType.MULTI_ITEM,
            request=EquipmentRequest(employee_id, lines, Delivery.OFFICE, justification),
        )
    )
    return record.request_number


def user_text(call: FakeCall) -> str:
    return "\n".join(
        b.text for m in call.prompt.messages for b in m.blocks if isinstance(b, TextBlock)
    )


def between(text: str, start: str, end: str) -> str:
    """The part of a prompt from ``start`` up to ``end`` (one section of the facts)."""
    return text.split(start, 1)[1].split(end, 1)[0]


def tool_results(call: FakeCall) -> list[Any]:
    return [
        json.loads(b.content)
        for m in call.prompt.messages
        for b in m.blocks
        if isinstance(b, ToolResultBlock) and not b.is_error
    ]


G0177 = (RequestLine("LAP-16-PERF", replacement=True), RequestLine("MON-27"), RequestLine("MS-STD"))


class TestRulesFirst:
    def test_it_leaves_the_cost_threshold_to_the_request(
        self, mcp: Running, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        number = submit(mcp, ETHAN, "scoped-rules-total", *G0177)
        whole = pipelines["rules_first"].run(number, signals=PLAIN)
        assert whole.outcome is Outcome.ESCALATE
        assert whole.reasons == (R.OVER_COST_THRESHOLD,)

        scoped = pipelines["rules_first"].run(number, signals=PLAIN, lines=[2, 0])

        assert scoped.gate is not None
        assert scoped.outcome is Outcome.APPROVE
        assert scoped.gate.lines == (whole.gate.lines[2], whole.gate.lines[0])  # type: ignore[union-attr]
        assert "gate.cost_threshold" not in {r.name for r in scoped.gate.rules if r.fired}
        assert [line["item_id"] for line in scoped.data["lines"]] == ["MS-STD", "LAP-16-PERF"]

    def test_it_leaves_the_employee_record_to_the_request(
        self, mcp: Running, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        number = submit(mcp, HANNAH, "scoped-rules-role", RequestLine("MON-27"))
        whole = pipelines["rules_first"].run(number, signals=PLAIN)
        assert R.ROLE_CHANGE_IN_PROGRESS in whole.reasons

        scoped = pipelines["rules_first"].run(number, signals=PLAIN, lines=[0])

        assert scoped.outcome is Outcome.APPROVE
        assert scoped.reasons == ()

    def test_it_refuses_a_line_the_request_does_not_have(
        self, mcp: Running, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        number = submit(mcp, ETHAN, "scoped-rules-missing", RequestLine("MON-27"))

        with pytest.raises(ValueError):
            pipelines["rules_first"].run(number, signals=PLAIN, lines=[1])


class TestPlanExecuteCritic:
    def test_its_prompts_hold_only_its_lines(
        self, mcp: Running, model: FakeModel, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        number = submit(
            mcp,
            MARCUS,
            "scoped-plan",
            RequestLine("MS-STD"),
            RequestLine("LAP-14-STD", replacement=True),
            justification=FORECAST,
        )
        _draft_and_accept(model, ["EQ-4.1", "EQ-11.1"])
        before = len(model.calls)

        result = pipelines["plan_execute_critic"].run(number, signals=PLAIN, lines=[1])

        draft, critique = model.calls[before:]
        for call in (draft, critique):
            text = user_text(call)
            requested = between(text, "Requested lines:", "Requester:")
            assert "LAP-14-STD" in requested and "MS-STD" not in requested
            assert FORECAST in text
            checks = between(text, "Engine checks:", "\n<")
            assert "line[1]" in checks and "line[0]" not in checks
            assert "request.cost_threshold" not in checks and "employee." not in checks
        assert result.outcome is Outcome.ESCALATE
        assert result.gate is not None and len(result.gate.lines) == 1
        assert result.reasons == (R.OVER_LIMIT_WITH_JUSTIFICATION,)


class TestReactReflect:
    def test_its_prompts_and_tool_results_hold_only_its_lines(
        self, mcp: Running, model: FakeModel, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        number = submit(mcp, AISHA, "scoped-react", RequestLine("MON-27"), RequestLine("WKS-GPU"))
        script_aisha(model)
        before = len(model.calls)

        result = pipelines["react_reflect"].run(number, signals=PLAIN, lines=[1])

        calls = model.calls[before:]
        assert len(calls) == 3  # decide, decide, critique
        for call in (calls[0], calls[2]):
            requested = between(user_text(call), "Lines:", "Delivery:")
            assert "WKS-GPU" in requested and "MON-27" not in requested
        [view] = [r for r in tool_results(calls[1]) if "checks" in r]  # check_policy's
        assert [line["item_id"] for line in view["lines"]] == ["WKS-GPU"]
        assert [c["rule"] for c in view["checks"]] == ["line[1].bundle"]
        assert view["total_cost_usd"] == 0
        assert result.gate is not None and len(result.gate.lines) == 1
        assert [line["item_id"] for line in result.data["lines"]] == ["WKS-GPU"]


class TestGuardedHandoff:
    def test_a_hand_off_is_about_the_whole_request(
        self, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        signals = RequestSignals(sensitive=True)

        whole = pipelines["guarded_handoff"].run("KES-REQ-0", signals=signals)
        scoped = pipelines["guarded_handoff"].run("KES-REQ-0", signals=signals, lines=[1])

        assert scoped == whole
        assert scoped.lines == ()
