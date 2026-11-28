"""A pipeline's case summary reaches the reviewer as a work note (brief, reference 4).

When a run stops for a reviewer (escalated, or a denial awaiting sign-off) and the pipeline
gave a ``CaseSummary``, the decision graph adds one work note, in its own step, so a retry
neither repeats nor loses it. A private case never gets one, and no summary reaches a span.
"""

# ruff: noqa: F811  (the fixtures are imported from the shared suite)

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.memory.ledger import InMemoryDecisionLedger
from kestrel.domain.models import CardType, EscalationReason, Outcome, RequestLine, RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.orchestration.decision_graph import AGENT, DecisionGraph
from kestrel.orchestration.pipelines import CaseSummary, DecisionPipeline, PipelineResult
from kestrel.orchestration.tools import SyncTools
from tests.live_mcp import Running
from tests.orchestration.pipeline_cases import LENA, PRIYA, PipelineCase, submit
from tests.orchestration.test_decision_graph import CountingTools
from tests.orchestration.test_decision_pipelines import (  # noqa: F401
    ledger,
    pipelines,
    reviewer_tools,
    tools,
)

SUMMARY = CaseSummary(
    why="Role and equipment mismatch with a stated business justification.",
    next_step="Needs manager and budget-owner sign-off.",
)
MONITOR = PipelineCase(
    "case-summary",
    "rules_first",
    PRIYA,
    RequestType.IN_BUNDLE_REQUEST,
    RequestLine("MON-27"),
    "escalated",
)
PRIVATE = PipelineCase(
    "case-summary-private",
    "guarded_handoff",
    LENA,
    RequestType.SENSITIVE,
    RequestLine(None, description="Private case"),
    "escalated",
)


@dataclass(frozen=True)
class _Fixed:
    """A pipeline that returns one result, gate-free (it only escalates) unless approving."""

    name: str
    outcome: Outcome
    summary: CaseSummary | None

    def run(
        self, request_number: str, *, signals: RequestSignals, run_cost_usd: float = 0.0
    ) -> PipelineResult:
        reasons = (EscalationReason.OFF_CATALOGUE,) if self.outcome is Outcome.ESCALATE else ()
        return PipelineResult(
            pipeline=self.name,
            strategy="fixed",
            outcome=self.outcome,
            card=CardType.ESCALATED,
            clauses=("EQ-3.1",),
            reasons=reasons,
            text="A reviewer needs to look at this.",
            case_summary=self.summary,
        )


def graph_with(
    mcp: Running,
    tools: SyncTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    pipelines: Mapping[str, DecisionPipeline],
    stub: _Fixed,
) -> DecisionGraph:
    return DecisionGraph(
        tools=tools,
        reviewer_tools=reviewer_tools,
        pipelines={**pipelines, stub.name: stub},
        ledger=ledger,
        clock=mcp.container.clock,
        checkpointer=InMemorySaver(),
    )


def notes(mcp: Running, number: str) -> list[tuple[str, str]]:
    record = mcp.container.ticketing.get(number)
    assert record is not None
    return [(n.author, n.text) for n in record.work_notes]


class TestCaseSummary:
    def test_an_escalation_with_a_summary_gets_one_work_note(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        stub = _Fixed("rules_first", Outcome.ESCALATE, SUMMARY)
        graph = graph_with(mcp, tools, reviewer_tools, ledger, pipelines, stub)
        number = submit(mcp, MONITOR, "cs-escalate")

        run = graph.start(number)

        assert run.waiting_for_review
        [(author, text)] = notes(mcp, number)
        assert author == AGENT
        assert SUMMARY.why in text and SUMMARY.next_step in text and "EQ-3.1" in text

    def test_no_summary_means_no_note(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        stub = _Fixed("rules_first", Outcome.ESCALATE, None)
        graph = graph_with(mcp, tools, reviewer_tools, ledger, pipelines, stub)
        number = submit(mcp, MONITOR, "cs-none")

        assert graph.start(number).waiting_for_review
        assert notes(mcp, number) == []
        assert "add_work_note" not in tools.calls

    def test_a_private_case_never_gets_a_summary_note(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        stub = _Fixed("guarded_handoff", Outcome.ESCALATE, SUMMARY)
        graph = graph_with(mcp, tools, reviewer_tools, ledger, pipelines, stub)
        number = submit(mcp, PRIVATE, "cs-private")

        assert graph.start(number).waiting_for_review
        assert notes(mcp, number) == []

    def test_a_failed_note_is_retried_alone(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        pipelines: Mapping[str, DecisionPipeline],
    ) -> None:
        from kestrel.ports.tools import ToolCallError

        stub = _Fixed("rules_first", Outcome.ESCALATE, SUMMARY)
        graph = graph_with(mcp, tools, reviewer_tools, ledger, pipelines, stub)
        number = submit(mcp, MONITOR, "cs-retry")
        tools.failures["add_work_note"] = 1  # type: ignore[attr-defined]

        with pytest.raises(ToolCallError):
            graph.start(number)
        run = graph.start(number)

        assert run.waiting_for_review
        assert len(notes(mcp, number)) == 1
        assert tools.calls.count("record_decision") == 1  # type: ignore[attr-defined]
        assert len(ledger.for_request(number)) == 1

    def test_the_summary_never_reaches_a_node_span(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        pipelines: Mapping[str, DecisionPipeline],
        spans: InMemorySpanExporter,
    ) -> None:
        stub = _Fixed("rules_first", Outcome.ESCALATE, SUMMARY)
        graph = graph_with(mcp, tools, reviewer_tools, ledger, pipelines, stub)
        number = submit(mcp, MONITOR, "cs-spans")
        spans.clear()

        graph.start(number)

        nodes = [s for s in spans.get_finished_spans() if s.name.startswith("decision.")]
        assert "decision.note_case" in {s.name for s in nodes}
        for span in nodes:
            values = {str(v) for v in (span.attributes or {}).values()}
            assert not any(SUMMARY.why in v for v in values), span.name


def test_a_summary_holds_plain_text_only() -> None:
    with pytest.raises(ValueError):
        CaseSummary(why="", next_step="Ask the manager.")
    long = CaseSummary(why="x" * 5000, next_step="y")
    assert len(long.why) <= 500
