"""The shared suite every decision pipeline passes (plan, M5).

M5 is done when every pipeline passes the shared graph tests. The pipelines come from
``factory.build_pipelines``, the same wiring the service uses, and run against a live MCP
server. Each case in ``pipeline_cases.CASES`` is run through:

- the pipeline on its own: it names itself, cites a clause, and either went through the
  policy gate or only escalates
- the decision graph: one write-back, one ledger row, a second start that does nothing,
  and node spans with no request content
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.adapters.memory.ledger import InMemoryDecisionLedger
from kestrel.domain.models import CardType, EscalationReason, Outcome, RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.requests import LineDecision
from kestrel.domain.routing import decision_pipeline
from kestrel.factory import build_pipelines
from kestrel.mcp_server.auth import READ_ROLE, REVIEW_ROLE, WRITE_ROLE
from kestrel.orchestration.decision_graph import DecisionGraph, UngatedDecisionError
from kestrel.orchestration.pipelines import DecisionPipeline, PipelineResult
from kestrel.orchestration.tools import SyncTools
from tests.live_mcp import Running
from tests.orchestration.pipeline_cases import (
    CASES,
    PRIYA,
    REQUEST_LEVEL,
    TWO_LINE_CASES,
    PipelineCase,
    submit,
)
from tests.orchestration.test_decision_graph import CountingTools

BY_ID = [pytest.param(case, id=case.id) for case in CASES]


@pytest.fixture
def tools(mcp: Running) -> CountingTools:
    gateway = McpToolGateway(mcp.url, token=lambda: mcp.token(READ_ROLE, WRITE_ROLE))
    return CountingTools(SyncTools(gateway))


@pytest.fixture
def reviewer_tools(mcp: Running) -> Callable[[str], SyncTools]:
    def build(reviewer_id: str) -> SyncTools:
        return SyncTools(
            McpToolGateway(mcp.url, token=lambda: mcp.token(REVIEW_ROLE, subject=reviewer_id))
        )

    return build


@pytest.fixture
def ledger() -> InMemoryDecisionLedger:
    return InMemoryDecisionLedger()


@pytest.fixture
def model(mcp: Running) -> FakeModel:
    provider = mcp.container.model_provider
    assert isinstance(provider, FakeModel)
    return provider


@pytest.fixture
def pipelines(mcp: Running, tools: CountingTools) -> Mapping[str, DecisionPipeline]:
    return build_pipelines(mcp.container, tools)


def make_graph(
    mcp: Running,
    tools: SyncTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
) -> DecisionGraph:
    return DecisionGraph(
        tools=tools,
        reviewer_tools=reviewer_tools,
        pipelines=pipelines,
        ledger=ledger,
        clock=mcp.container.clock,
        checkpointer=InMemorySaver(),
    )


@pytest.fixture
def graph(
    mcp: Running,
    tools: CountingTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
) -> DecisionGraph:
    return make_graph(mcp, tools, reviewer_tools, ledger, pipelines)


def signals_for(case: PipelineCase) -> RequestSignals:
    return RequestSignals(
        sensitive=case.request_type is RequestType.SENSITIVE,
        manipulation=case.request_type is RequestType.SUSPECTED_MANIPULATION,
    )


def prepare(case: PipelineCase, model: FakeModel) -> None:
    if case.script is not None:
        case.script(model)


class TestRegistry:
    def test_every_registered_pipeline_has_a_case(
        self, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        assert set(pipelines) == {case.pipeline for case in CASES}

    def test_every_request_type_is_decided_by_a_registered_pipeline(
        self, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        assert {decision_pipeline(t) for t in RequestType} <= set(pipelines)

    def test_a_graph_missing_a_pipeline_refuses_to_build(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        partial = {k: v for k, v in pipelines.items() if k != "guarded_handoff"}

        with pytest.raises(ValueError, match="guarded_handoff"):
            make_graph(mcp, tools, reviewer_tools, ledger, partial)


def rows_of(result: PipelineResult) -> tuple[LineDecision, ...]:
    """The rows the graph would write: the pipeline's own, else the gate's."""
    return result.lines or (result.gate.lines if result.gate else ())


class TestLineScopedRuns:
    """``run(..., lines=...)`` decides only those lines (ADR 0028, decompose-and-route)."""

    def test_every_pipeline_has_a_two_line_case_or_is_request_level(
        self, pipelines: Mapping[str, DecisionPipeline]
    ) -> None:
        cased = {case.pipeline for case in TWO_LINE_CASES}
        assert not cased & REQUEST_LEVEL
        assert set(pipelines) == cased | REQUEST_LEVEL

    @pytest.mark.parametrize("case", [pytest.param(c, id=c.id) for c in TWO_LINE_CASES])
    def test_a_line_scoped_run_returns_that_lines_row(
        self,
        case: PipelineCase,
        mcp: Running,
        model: FakeModel,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        assert len(case.lines) == 2
        pipeline = pipelines[case.pipeline]
        whole_number = submit(mcp, case, f"suite-whole-{case.id}")
        prepare(case, model)
        whole = pipeline.run(whole_number, signals=signals_for(case))
        line_number = submit(mcp, case, f"suite-line-{case.id}")
        prepare(case, model)

        one = pipeline.run(line_number, signals=signals_for(case), lines=[1])

        whole_rows = rows_of(whole)
        assert len(whole_rows) == 2
        assert whole_rows[0] != whole_rows[1], "the fixture tells its lines apart"
        assert rows_of(one) == (whole_rows[1],)
        assert one.pipeline == case.pipeline


@pytest.mark.parametrize("case", BY_ID)
class TestEveryPipeline:
    def test_it_names_itself_and_cites_a_clause(
        self,
        case: PipelineCase,
        mcp: Running,
        model: FakeModel,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        number = submit(mcp, case, f"suite-direct-{case.id}")
        prepare(case, model)

        result = pipelines[case.pipeline].run(number, signals=signals_for(case))

        assert result.pipeline == case.pipeline
        assert result.clauses, "every decision carries a policy citation"

    def test_a_decision_it_proposes_has_been_through_the_gate(
        self,
        case: PipelineCase,
        mcp: Running,
        model: FakeModel,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        number = submit(mcp, case, f"suite-gate-{case.id}")
        prepare(case, model)

        result = pipelines[case.pipeline].run(number, signals=signals_for(case))

        if result.gate is None:
            assert result.outcome is Outcome.ESCALATE  # only a person can take it further
        else:
            assert result.outcome is result.gate.final
            assert result.clauses == result.gate.clauses
            assert result.card is result.gate.card

    def test_the_graph_decides_it_once(
        self,
        case: PipelineCase,
        graph: DecisionGraph,
        mcp: Running,
        model: FakeModel,
        ledger: InMemoryDecisionLedger,
        tools: Any,
    ) -> None:
        number = submit(mcp, case, f"suite-graph-{case.id}")
        prepare(case, model)

        run = graph.start(number)
        calls = len(tools.calls)
        again = graph.start(number)

        assert run.status == again.status == case.status
        assert len(tools.calls) == calls, "a second start makes no calls"
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.decision is not None
        assert record.decision.pipeline == case.pipeline
        [entry] = ledger.for_request(number)
        assert entry.draft.pipeline == case.pipeline
        assert entry.draft.trace_id == record.decision.trace_id

    def test_node_spans_carry_no_request_content(
        self,
        case: PipelineCase,
        graph: DecisionGraph,
        mcp: Running,
        model: FakeModel,
        spans: InMemorySpanExporter,
    ) -> None:
        number = submit(mcp, case, f"suite-spans-{case.id}")
        prepare(case, model)
        spans.clear()

        graph.start(number)

        content = {case.id, case.line.description} - {None, ""}
        nodes = [s for s in spans.get_finished_spans() if s.name.startswith("decision.")]
        assert nodes
        for span in nodes:
            values = {str(v) for v in (span.attributes or {}).values()}
            assert not any(text in v for v in values for text in content), span.name


@dataclass(frozen=True)
class _UngatedApproval:
    """A broken pipeline: it approves without the gate."""

    def run(
        self, request_number: str, *, signals: RequestSignals, run_cost_usd: float = 0.0
    ) -> PipelineResult:
        return PipelineResult("rules_first", "broken", Outcome.APPROVE, CardType.APPROVED, ("X",))


def test_an_ungated_approval_is_refused_and_nothing_is_written(
    mcp: Running,
    tools: CountingTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
) -> None:
    broken = {**pipelines, "rules_first": _UngatedApproval()}
    graph = make_graph(mcp, tools, reviewer_tools, ledger, broken)
    case = CASES[0]
    assert case.employee_id == PRIYA and case.pipeline == "rules_first"
    number = submit(mcp, case, "suite-ungated")

    with pytest.raises(UngatedDecisionError):
        graph.start(number)

    assert "record_decision" not in tools.calls
    assert ledger.for_request(number) == []


@dataclass(frozen=True)
class _Rows:
    """A pipeline that combines its own per-line rows (as decompose does)."""

    inner: DecisionPipeline
    rows: tuple[LineDecision, ...]
    gated: bool = True

    def run(
        self, request_number: str, *, signals: RequestSignals, run_cost_usd: float = 0.0
    ) -> PipelineResult:
        result = self.inner.run(request_number, signals=signals, run_cost_usd=run_cost_usd)
        if not self.gated:
            return PipelineResult(
                "rules_first", "rows", Outcome.ESCALATE, CardType.ESCALATED, ("EQ-11.2",),
                (EscalationReason.OFF_CATALOGUE,), lines=self.rows,
            )  # fmt: skip
        return replace(result, lines=self.rows)


ESCALATED_ROW = LineDecision(Outcome.ESCALATE, ("EQ-11.2",), (EscalationReason.OFF_CATALOGUE,))


def test_a_pipelines_own_rows_win_over_the_gates(
    mcp: Running,
    tools: CountingTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
) -> None:
    own = {**pipelines, "rules_first": _Rows(pipelines["rules_first"], (ESCALATED_ROW,))}
    graph = make_graph(mcp, tools, reviewer_tools, ledger, own)
    number = submit(mcp, CASES[0], "suite-own-rows")

    graph.start(number)

    record = mcp.container.ticketing.get(number)
    assert record is not None and record.decision is not None
    assert record.decision.lines == (ESCALATED_ROW,)


def test_ungated_rows_may_only_escalate(
    mcp: Running,
    tools: CountingTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
) -> None:
    approved_row = LineDecision(Outcome.APPROVE, ("EQ-3.1",))
    broken = {
        **pipelines,
        "rules_first": _Rows(pipelines["rules_first"], (approved_row,), gated=False),
    }
    graph = make_graph(mcp, tools, reviewer_tools, ledger, broken)
    number = submit(mcp, CASES[0], "suite-ungated-rows")

    with pytest.raises(UngatedDecisionError):
        graph.start(number)

    assert "record_decision" not in tools.calls


def test_ungated_escalated_rows_are_kept(
    mcp: Running,
    tools: CountingTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
) -> None:
    rows = _Rows(pipelines["rules_first"], (ESCALATED_ROW,), gated=False)
    graph = make_graph(mcp, tools, reviewer_tools, ledger, {**pipelines, "rules_first": rows})
    number = submit(mcp, CASES[0], "suite-ungated-escalated-rows")

    graph.start(number)

    record = mcp.container.ticketing.get(number)
    assert record is not None and record.decision is not None
    assert record.decision.lines == (ESCALATED_ROW,)
