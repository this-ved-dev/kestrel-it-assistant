"""Decompose-and-route for multi-item requests (ADR 0028).

The engine evaluates the whole request once. Each line goes to one sub-pipeline, chosen by
code from the engine's line evaluation; each sub-pipeline runs once with its lines. The
rows are combined with the request-level checks, and the gate has the last word.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.domain.models import (
    CardType,
    Delivery,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.policy_engine import LineEvaluation, RequestSignals
from kestrel.domain.requests import NewRequest, RequestStatus
from kestrel.domain.routing import PIPELINE_FOR
from kestrel.factory import build_pipelines
from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.orchestration.pipelines import (
    SUMMARY_MAX_CHARS,
    CaseSummary,
    DecisionPipeline,
    PipelineResult,
)
from kestrel.orchestration.pipelines.decompose import (
    PIPELINE,
    SUB_PIPELINES,
    DecomposeRoutePipeline,
    route_for,
)
from kestrel.orchestration.tools import SyncTools
from tests.factories import entitlements
from tests.live_mcp import Running
from tests.orchestration.pipeline_cases import (
    DESK,
    ETHAN,
    MARCUS,
    PRIYA,
    _draft_and_accept,
    script_off_catalogue,
)
from tests.orchestration.test_decision_graph import CountingTools

R = EscalationReason
PLAIN = RequestSignals()
HANNAH = "KES-1013"
FORECAST = "The forecasting tool our team adopted won't run on it"
ENT = entitlements()
G0177 = (RequestLine("LAP-16-PERF", replacement=True), RequestLine("MON-27"), RequestLine("MS-STD"))
MIXED = (  # Marcus (Sales): approve, justified early replacement, off-catalogue, not in bundle
    RequestLine("MS-STD"),
    RequestLine("LAP-14-STD", replacement=True),
    RequestLine(None, description=DESK),
    RequestLine("DOCK-USBC"),
)


@dataclass
class Spy:
    """Records how decompose called a sub-pipeline, and can change what it returns."""

    inner: DecisionPipeline
    log: list[str]
    name: str
    cost: float | None = None
    summary: CaseSummary | None = None
    calls: list[tuple[tuple[int, ...] | None, float]] = field(default_factory=list)
    costs: list[float] = field(default_factory=list)

    def run(
        self,
        request_number: str,
        *,
        signals: RequestSignals,
        run_cost_usd: float = 0.0,
        lines: Any = None,
    ) -> PipelineResult:
        self.log.append(self.name)
        self.calls.append((None if lines is None else tuple(lines), run_cost_usd))
        result = self.inner.run(
            request_number, signals=signals, run_cost_usd=run_cost_usd, lines=lines
        )
        if self.cost is not None:
            result = replace(result, cost_usd=self.cost)
        if self.summary is not None:
            result = replace(result, case_summary=self.summary)
        self.costs.append(result.cost_usd)
        return result


@pytest.fixture
def tools(mcp: Running) -> CountingTools:
    gateway = McpToolGateway(mcp.url, token=lambda: mcp.token(READ_ROLE, WRITE_ROLE))
    return CountingTools(SyncTools(gateway))


@pytest.fixture
def model(mcp: Running) -> FakeModel:
    provider = mcp.container.model_provider
    assert isinstance(provider, FakeModel)
    return provider


@pytest.fixture
def pipelines(mcp: Running, tools: CountingTools) -> Mapping[str, DecisionPipeline]:
    return build_pipelines(mcp.container, tools)


@pytest.fixture
def decompose(pipelines: Mapping[str, DecisionPipeline]) -> DecomposeRoutePipeline:
    found = pipelines[PIPELINE]
    assert isinstance(found, DecomposeRoutePipeline)
    return found


def spied(
    decompose: DecomposeRoutePipeline, **changes: dict[str, Any]
) -> tuple[DecomposeRoutePipeline, dict[str, Spy], list[str]]:
    log: list[str] = []
    spies = {
        name: Spy(decompose.pipelines[name], log, name, **changes.get(name, {}))
        for name in SUB_PIPELINES
    }
    return replace(decompose, pipelines={**decompose.pipelines, **spies}), spies, log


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
            summary="Multi-item request",
            idempotency_key=key,
            request_type=RequestType.MULTI_ITEM,
            request=EquipmentRequest(employee_id, lines, Delivery.OFFICE, justification),
        )
    )
    return record.request_number


def outcomes(result: PipelineResult) -> list[Outcome]:
    return [row.outcome for row in result.lines]


def test_multi_item_requests_go_to_decompose_route() -> None:
    assert PIPELINE_FOR[RequestType.MULTI_ITEM] == PIPELINE


def test_it_dispatches_to_the_same_instances_the_graph_uses(
    pipelines: Mapping[str, DecisionPipeline], decompose: DecomposeRoutePipeline
) -> None:
    assert set(SUB_PIPELINES) == {"rules_first", "plan_execute_critic", "react_reflect"}
    for name in SUB_PIPELINES:
        assert decompose.pipelines[name] is pipelines[name]


def test_it_refuses_to_build_without_its_sub_pipelines(
    decompose: DecomposeRoutePipeline,
) -> None:
    partial = {k: v for k, v in decompose.pipelines.items() if k != "react_reflect"}

    with pytest.raises(ValueError, match="react_reflect"):
        replace(decompose, pipelines=partial)


class TestRouting:
    """Code routes each line from the engine's evaluation of it; no model is asked."""

    def line(self, item_id: str | None, outcome: Outcome, *reasons: R) -> LineEvaluation:
        item = ENT.catalogue.get(item_id) if item_id else None
        return LineEvaluation(
            RequestLine(item_id, description="x"), item, outcome, ("EQ-11.2",), reasons, ""
        )

    def test_an_item_not_in_the_catalogue_goes_to_react(self) -> None:
        assert route_for(self.line(None, Outcome.ESCALATE, R.OFF_CATALOGUE)) == "react_reflect"

    def test_a_justified_overage_goes_to_plan_and_execute(self) -> None:
        line = self.line("MON-27", Outcome.ESCALATE, R.OVER_LIMIT_WITH_JUSTIFICATION)

        assert route_for(line) == "plan_execute_critic"

    @pytest.mark.parametrize(
        ("item_id", "outcome", "reasons"),
        [
            ("MON-27", Outcome.APPROVE, ()),
            ("LAP-14-STD", Outcome.DENY, ()),
            ("DOCK-USBC", Outcome.ESCALATE, (R.OFF_CATALOGUE,)),  # catalogued, not in bundle
            ("LAP-14-STD", Outcome.ESCALATE, (R.NO_ASSET_RECORD,)),
        ],
    )
    def test_every_other_line_goes_to_rules_first(
        self, item_id: str, outcome: Outcome, reasons: tuple[R, ...]
    ) -> None:
        assert route_for(self.line(item_id, outcome, *reasons)) == "rules_first"


class TestDecompose:
    def test_each_pipeline_runs_once_with_its_lines(
        self, mcp: Running, model: FakeModel, decompose: DecomposeRoutePipeline
    ) -> None:
        number = submit(mcp, MARCUS, "dr-mixed", *MIXED, justification=FORECAST)
        _draft_and_accept(model, ["EQ-4.1", "EQ-11.1"])
        script_off_catalogue(model)
        pipeline, spies, log = spied(decompose)

        result = pipeline.run(number, signals=PLAIN, run_cost_usd=0.01)

        assert log == ["rules_first", "plan_execute_critic", "react_reflect"]
        assert [c[0] for c in spies["rules_first"].calls] == [(0, 3)]
        assert [c[0] for c in spies["plan_execute_critic"].calls] == [(1,)]
        assert [c[0] for c in spies["react_reflect"].calls] == [(2,)]
        assert outcomes(result) == [
            Outcome.APPROVE,
            Outcome.ESCALATE,
            Outcome.ESCALATE,
            Outcome.ESCALATE,
        ]
        assert result.lines[1].reasons == (R.OVER_LIMIT_WITH_JUSTIFICATION,)
        assert R.OFF_CATALOGUE in result.lines[2].reasons
        assert result.pipeline == PIPELINE
        assert result.gate is not None and result.outcome is result.gate.final is Outcome.ESCALATE
        assert result.card is CardType.MULTI_ITEM_OUTCOME
        assert {R.OVER_LIMIT_WITH_JUSTIFICATION, R.OFF_CATALOGUE} <= set(result.reasons)
        assert result.data["routes"] == {
            "rules_first": [0, 3],
            "plan_execute_critic": [1],
            "react_reflect": [2],
        }

    def test_spend_adds_up_across_sub_runs(
        self, mcp: Running, model: FakeModel, decompose: DecomposeRoutePipeline
    ) -> None:
        number = submit(mcp, MARCUS, "dr-spend", *MIXED, justification=FORECAST)
        _draft_and_accept(model, ["EQ-4.1", "EQ-11.1"])
        script_off_catalogue(model)
        pipeline, spies, _ = spied(decompose)

        result = pipeline.run(number, signals=PLAIN, run_cost_usd=0.01)

        [(_, plan_start)] = spies["plan_execute_critic"].calls
        [(_, react_start)] = spies["react_reflect"].calls
        [plan_spent] = spies["plan_execute_critic"].costs
        [react_spent] = spies["react_reflect"].costs
        assert plan_spent > 0 and react_spent > 0
        assert plan_start == pytest.approx(0.01)
        assert react_start == pytest.approx(0.01 + plan_spent)
        assert result.cost_usd == pytest.approx(plan_spent + react_spent)

    def test_the_running_total_reaches_each_sub_run_and_the_final_gate(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        lines = MIXED[:3]
        number = submit(mcp, MARCUS, "dr-ceiling", *lines, justification=FORECAST)
        # Rules-first "spends" past the ceiling, so neither model pipeline calls its model.
        pipeline, spies, _ = spied(decompose, rules_first={"cost": 1.0})

        result = pipeline.run(number, signals=PLAIN)

        assert spies["plan_execute_critic"].calls[0][1] == pytest.approx(1.0)
        assert spies["react_reflect"].calls[0][1] == pytest.approx(1.0)
        assert result.gate is not None
        assert "gate.run_cost_ceiling" in {r.name for r in result.gate.rules if r.fired}
        assert R.RUN_COST_CEILING in result.reasons
        assert result.cost_usd == pytest.approx(1.0)
        assert outcomes(result) == [Outcome.APPROVE, Outcome.ESCALATE, Outcome.ESCALATE]

    def test_a_cost_threshold_escalates_a_request_whose_rows_approve(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        number = submit(mcp, ETHAN, "dr-g0177", *G0177)  # golden G-0177

        result = decompose.run(number, signals=PLAIN)

        assert outcomes(result) == [Outcome.APPROVE] * 3
        assert (result.outcome, result.reasons) == (Outcome.ESCALATE, (R.OVER_COST_THRESHOLD,))
        assert result.clauses == ("EQ-6.1",)
        assert result.case_summary is not None
        assert result.case_summary.why == (
            "Every item is within entitlement; the request total ($2,535) is over the "
            "$2,500 exception threshold."
        )
        assert "EQ-6.1" in result.case_summary.next_step

    def test_a_role_change_escalates_a_request_whose_rows_approve(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        lines = (RequestLine("MON-27"), RequestLine("DOCK-USBC"))
        number = submit(mcp, HANNAH, "dr-g0185", *lines)  # golden G-0185

        result = decompose.run(number, signals=PLAIN)

        assert outcomes(result) == [Outcome.APPROVE] * 2
        assert result.reasons == (R.ROLE_CHANGE_IN_PROGRESS,)
        assert result.case_summary is not None
        assert result.case_summary.why.startswith("Every item is within entitlement; role change")

    def test_a_mixed_denial_waits_for_sign_off_without_a_summary(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        lines = (RequestLine("MON-27"), RequestLine("LAP-16-PERF", replacement=True))
        number = submit(mcp, PRIYA, "dr-g0175", *lines)  # golden G-0175

        result = decompose.run(number, signals=PLAIN)

        assert outcomes(result) == [Outcome.APPROVE, Outcome.DENY]
        assert result.gate is not None and result.gate.status is RequestStatus.AWAITING_SIGNOFF
        assert (result.clauses, result.next_steps) == (("EQ-4.1",), ("EQ-4.2",))
        assert result.case_summary is None

    def test_sub_run_summaries_are_combined_and_name_their_lines(
        self, mcp: Running, model: FakeModel, decompose: DecomposeRoutePipeline
    ) -> None:
        number = submit(mcp, MARCUS, "dr-summary", *MIXED, justification=FORECAST)
        _draft_and_accept(model, ["EQ-4.1", "EQ-11.1"])
        script_off_catalogue(model)

        result = decompose.run(number, signals=PLAIN)

        summary = result.case_summary
        assert summary is not None
        assert "Line 2: The justification is not a reason the standard recognises." in summary.why
        assert "Line 3: " in summary.why and "not in the service catalogue" in summary.why
        assert "Line 2: Check the stated need with the budget owner." in summary.next_step
        assert "Line 3: Check whether facilities supplies desks." in summary.next_step

    def test_a_long_combined_summary_fits_the_cap(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        number = submit(mcp, ETHAN, "dr-long", *G0177)
        long = CaseSummary(why="word " * 120, next_step="step " * 120)
        pipeline, _, _ = spied(decompose, rules_first={"summary": long})

        result = pipeline.run(number, signals=PLAIN)

        summary = result.case_summary
        assert summary is not None
        assert len(summary.why) <= SUMMARY_MAX_CHARS
        assert len(summary.next_step) <= SUMMARY_MAX_CHARS
        assert summary.why.startswith("Every item is within entitlement; the request total")
        assert "Lines 1, 2 and 3: word" in summary.why
        assert summary.why.endswith("...")

    def test_a_line_scoped_run_leaves_out_the_request_level_checks(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        number = submit(mcp, ETHAN, "dr-scoped", *G0177)

        result = decompose.run(number, signals=PLAIN, lines=[2, 0])

        assert result.outcome is Outcome.APPROVE
        assert outcomes(result) == [Outcome.APPROVE] * 2
        assert result.data["routes"] == {"rules_first": [2, 0]}
        assert result.case_summary is None

    def test_a_flagged_request_goes_to_the_guarded_hand_off(
        self, decompose: DecomposeRoutePipeline, tools: CountingTools
    ) -> None:
        tools.calls.clear()

        result = decompose.run("KES-REQ-0", signals=RequestSignals(sensitive=True))

        assert result.pipeline == "guarded_handoff"
        assert result.card is CardType.PRIVATE_HANDOFF
        assert tools.calls == []

    def test_an_ungated_sub_run_may_only_escalate_its_rows(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        @dataclass(frozen=True)
        class Ungated:
            def run(self, request_number: str, **_: Any) -> PipelineResult:
                return PipelineResult(
                    "rules_first", "x", Outcome.ESCALATE, CardType.ESCALATED, ("EQ-11.2",),
                    (R.NO_SUPPORTING_POLICY,),
                )  # fmt: skip

        number = submit(mcp, ETHAN, "dr-ungated", *G0177)
        pipeline = replace(decompose, pipelines={**decompose.pipelines, "rules_first": Ungated()})

        result = pipeline.run(number, signals=PLAIN)

        assert outcomes(result) == [Outcome.ESCALATE] * 3
        assert all(row.reasons == (R.NO_SUPPORTING_POLICY,) for row in result.lines)
        assert result.outcome is Outcome.ESCALATE

    def test_a_sub_run_with_the_wrong_rows_is_refused(
        self, mcp: Running, decompose: DecomposeRoutePipeline
    ) -> None:
        @dataclass(frozen=True)
        class Short:
            inner: DecisionPipeline

            def run(self, request_number: str, **kwargs: Any) -> PipelineResult:
                result = self.inner.run(request_number, **kwargs)
                return replace(result, lines=result.gate.lines[:1])  # type: ignore[union-attr]

        number = submit(mcp, ETHAN, "dr-short", *G0177)
        short = Short(decompose.pipelines["rules_first"])
        pipeline = replace(decompose, pipelines={**decompose.pipelines, "rules_first": short})

        with pytest.raises(RuntimeError, match="rows"):
            pipeline.run(number, signals=PLAIN)


def test_its_span_names_the_routes_and_holds_no_request_content(
    mcp: Running,
    model: FakeModel,
    decompose: DecomposeRoutePipeline,
    spans: InMemorySpanExporter,
) -> None:
    number = submit(mcp, MARCUS, "dr-span", *MIXED, justification=FORECAST)
    _draft_and_accept(model, ["EQ-4.1", "EQ-11.1"])
    script_off_catalogue(model)
    spans.clear()

    decompose.run(number, signals=PLAIN)

    [span] = [s for s in spans.get_finished_spans() if s.name == PIPELINE]
    attributes = dict(span.attributes or {})
    assert attributes["openinference.span.kind"] == "CHAIN"
    assert attributes["kestrel.decompose.routes"] == (
        "rules_first=0,3;plan_execute_critic=1;react_reflect=2"
    )
    assert attributes["kestrel.gate.final"] == "escalate"
    assert attributes["kestrel.cost_usd"] > 0
    values = " ".join(str(v) for v in attributes.values())
    assert DESK not in values and FORECAST not in values
