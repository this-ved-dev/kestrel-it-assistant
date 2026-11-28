"""The decision graph (brief section 4.5): decide, write back, then finish or pause for a reviewer.

It runs against a real MCP server through ``McpToolGateway``, with LangGraph's in-memory
checkpointer (and SQLite, for a run that survives a new graph). Reviewers act through
``record_review`` with their own token; the graph resumes only after the server accepted it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.adapters.memory.ledger import InMemoryDecisionLedger
from kestrel.adapters.memory.queue import InMemoryWorkQueue
from kestrel.domain.gate import GateLimits
from kestrel.domain.ledger import verify_chain
from kestrel.domain.models import Delivery, EquipmentRequest, RequestLine, RequestType
from kestrel.domain.queue import DECIDE, JobState, RetryPolicy, decide_key
from kestrel.domain.requests import NewRequest, RequestStatus
from kestrel.factory import build_pipelines
from kestrel.mcp_server.auth import READ_ROLE, REVIEW_ROLE, WRITE_ROLE
from kestrel.orchestration.decision_graph import (
    AGENT,
    REVIEW_QUEUE,
    DecisionGraph,
    ReviewAction,
    decide_handler,
)
from kestrel.orchestration.pipelines.guarded_handoff import GuardedHandoffPipeline
from kestrel.orchestration.pipelines.rules_first import RulesFirstPipeline
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.tools import ToolCallError
from kestrel.worker.worker import Worker
from tests.factories import entitlements
from tests.live_mcp import Running

ENT = entitlements()
LIMITS = GateLimits(cost_threshold_usd=2500, run_cost_ceiling_usd=0.5, signoff_required=True)
PRIYA, MARCUS, LENA = "KES-1001", "KES-1002", "KES-1006"
DANA, TOM = "KES-1004", "KES-1005"
S = RequestStatus


class CountingTools(SyncTools):
    """SyncTools that counts calls and can fail a tool's next N calls."""

    def __init__(self, inner: SyncTools) -> None:
        object.__setattr__(self, "gateway", inner.gateway)
        object.__setattr__(self, "calls", [])
        object.__setattr__(self, "failures", {})

    def call(
        self, tool: str, arguments: dict[str, Any], *, sensitive: bool = False
    ) -> dict[str, Any]:
        self.calls.append(tool)  # type: ignore[attr-defined]
        left = self.failures.get(tool, 0)  # type: ignore[attr-defined]
        if left:
            self.failures[tool] = left - 1  # type: ignore[attr-defined]
            raise ToolCallError("unavailable", f"{tool} is down")
        return super().call(tool, arguments, sensitive=sensitive)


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


def make_graph(
    mcp: Running,
    tools: SyncTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
    checkpointer: Any = None,
) -> DecisionGraph:
    return DecisionGraph(
        tools=tools,
        reviewer_tools=reviewer_tools,
        pipelines={
            **build_pipelines(mcp.container, tools),  # every pipeline the graph needs
            "rules_first": RulesFirstPipeline(tools=tools, entitlements=ENT, limits=LIMITS),
            "guarded_handoff": GuardedHandoffPipeline(ENT.clauses),
        },
        ledger=ledger,
        clock=mcp.container.clock,
        checkpointer=checkpointer or InMemorySaver(),
    )


@pytest.fixture
def graph(
    mcp: Running,
    tools: CountingTools,
    reviewer_tools: Callable[[str], SyncTools],
    ledger: InMemoryDecisionLedger,
) -> DecisionGraph:
    return make_graph(mcp, tools, reviewer_tools, ledger)


def submit(mcp: Running, employee_id: str, key: str, kind: str) -> str:
    """A received request for the employee, as the API would create it."""
    conversation = f"conv-{key}"
    mcp.container.conversations.bind(conversation, employee_id)
    lines, request_type = {
        "monitor": ((RequestLine("MON-27"),), RequestType.IN_BUNDLE_REQUEST),
        "laptop": ((RequestLine("LAP-14-STD", replacement=True),), RequestType.REPLACEMENT_REFRESH),
        "private": ((RequestLine(None, description="Private case"),), RequestType.SENSITIVE),
        "monitor_and_dock": (
            (RequestLine("MON-27"), RequestLine("DOCK-USBC")),
            RequestType.MULTI_ITEM,
        ),
    }[kind]
    record = mcp.container.ticketing.create(
        NewRequest(
            employee_id=employee_id,
            conversation_id=conversation,
            summary=kind,
            idempotency_key=key,
            request_type=request_type,
            request=EquipmentRequest(employee_id, lines, Delivery.OFFICE),
        )
    )
    return record.request_number


def status(mcp: Running, number: str) -> RequestStatus:
    record = mcp.container.ticketing.get(number)
    assert record is not None
    return record.status


class TestClearDecisions:
    def test_a_multi_item_decision_keeps_each_items_outcome(
        self, graph: DecisionGraph, mcp: Running
    ) -> None:
        number = submit(mcp, PRIYA, "dg-multi", "monitor_and_dock")

        graph.start(number)

        record = mcp.container.ticketing.get(number)
        assert record is not None and record.decision is not None and record.request is not None
        view = mcp.call("check_policy", {"request_number": number}).structured_content
        assert isinstance(view, dict)
        assert [
            (row.outcome.value, list(row.clauses), [r.value for r in row.reasons])
            for row in record.decision.lines
        ] == [(line["outcome"], line["clauses"], line["reasons"]) for line in view["lines"]]
        assert len(record.decision.lines) == len(record.request.lines) == 2

    def test_an_approval_is_written_back_and_recorded(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger
    ) -> None:
        number = submit(mcp, PRIYA, "dg-approve", "monitor")

        run = graph.start(number)

        assert (run.status, run.waiting_for_review, run.finished) == ("approved", False, True)
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.decision is not None
        assert record.status is S.APPROVED and "EQ-3.1" in record.decision.clauses
        [entry] = ledger.for_request(number)
        draft = entry.draft
        assert (draft.event, draft.actor, draft.final, draft.status) == (
            "decision",
            AGENT,
            "approve",
            "approved",
        )
        assert draft.pipeline == "rules_first" and draft.trace_id == record.decision.trace_id

    def test_a_denial_waits_for_sign_off_in_the_review_queue(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger
    ) -> None:
        number = submit(mcp, MARCUS, "dg-deny", "laptop")

        run = graph.start(number)

        assert (run.status, run.waiting_for_review, run.finished) == (
            "awaiting_signoff",
            True,
            False,
        )
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.assigned_to == REVIEW_QUEUE
        [entry] = ledger.for_request(number)
        assert (entry.draft.proposed, entry.draft.final) == ("deny", "deny")
        assert graph.state(number).waiting_for_review


class TestReview:
    def test_a_sign_off_finishes_the_run(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger
    ) -> None:
        number = submit(mcp, MARCUS, "dg-signoff", "laptop")
        graph.start(number)

        run = graph.resume(number, ReviewAction(DANA, "sign_off", "No faults logged."))

        assert (run.status, run.finished, run.waiting_for_review) == ("denied", True, False)
        assert status(mcp, number) is S.DENIED
        decision, signoff = ledger.for_request(number)
        assert decision.draft.event == "decision"
        assert (signoff.draft.event, signoff.draft.actor, signoff.draft.final) == (
            "signoff",
            DANA,
            "deny",
        )
        assert signoff.draft.override_reason == "No faults logged."
        assert not verify_chain(ledger.entries())

    def test_overturning_a_denial_is_an_override(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger
    ) -> None:
        number = submit(mcp, MARCUS, "dg-overturn", "laptop")
        graph.start(number)

        run = graph.resume(number, ReviewAction(TOM, "approve", "Fault confirmed by phone."))

        assert run.status == "approved" and status(mcp, number) is S.APPROVED
        override = ledger.for_request(number)[-1].draft
        assert (override.event, override.actor, override.proposed, override.final) == (
            "override",
            TOM,
            "deny",
            "approve",
        )

    def test_a_refused_reviewer_leaves_the_run_waiting(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger
    ) -> None:
        number = submit(mcp, MARCUS, "dg-refused", "laptop")
        graph.start(number)

        with pytest.raises(ToolCallError) as caught:
            graph.resume(number, ReviewAction(PRIYA, "sign_off", "I approve myself."))

        assert caught.value.code == "forbidden"
        assert graph.state(number).waiting_for_review
        assert len(ledger.for_request(number)) == 1
        run = graph.resume(number, ReviewAction(DANA, "sign_off", "Checked."))
        assert run.status == "denied"
        assert ledger.for_request(number)[-1].draft.actor == DANA

    def test_a_run_that_is_not_waiting_cannot_be_reviewed(
        self, graph: DecisionGraph, mcp: Running
    ) -> None:
        number = submit(mcp, PRIYA, "dg-not-waiting", "monitor")
        graph.start(number)

        with pytest.raises(ToolCallError) as caught:
            graph.resume(number, ReviewAction(DANA, "deny", "No."))

        assert caught.value.code == "conflict"


class TestIdempotency:
    def test_starting_twice_decides_once(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger, tools: Any
    ) -> None:
        number = submit(mcp, PRIYA, "dg-twice", "monitor")
        graph.start(number)
        calls = len(tools.calls)

        again = graph.start(number)

        assert again.status == "approved" and len(tools.calls) == calls
        assert len(ledger.for_request(number)) == 1

    def test_the_same_review_twice_records_once(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger
    ) -> None:
        number = submit(mcp, MARCUS, "dg-review-twice", "laptop")
        graph.start(number)
        review = ReviewAction(DANA, "sign_off", "Checked.")
        graph.resume(number, review)

        again = graph.resume(number, review)

        assert again.status == "denied" and len(ledger.for_request(number)) == 2

    def test_a_failed_write_back_resumes_where_it_stopped(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger, tools: Any
    ) -> None:
        number = submit(mcp, PRIYA, "dg-retry", "monitor")
        tools.failures["record_decision"] = 1

        with pytest.raises(ToolCallError):
            graph.start(number)
        assert not graph.state(number).finished

        run = graph.start(number)

        assert run.status == "approved"
        assert tools.calls.count("check_policy") == 1  # the decision wasn't re-made
        assert len(ledger.for_request(number)) == 1


class TestPrivateCase:
    def test_a_sensitive_request_is_handed_off_without_the_engine(
        self, graph: DecisionGraph, mcp: Running, ledger: InMemoryDecisionLedger, tools: Any
    ) -> None:
        number = submit(mcp, LENA, "dg-private", "private")

        run = graph.start(number)

        assert (run.status, run.waiting_for_review) == ("escalated", True)
        assert "check_policy" not in tools.calls
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.decision is not None
        assert record.decision.clauses == ("EQ-9.1",) and record.assigned_to == REVIEW_QUEUE
        [entry] = ledger.for_request(number)
        assert (entry.draft.event, entry.draft.pipeline) == ("handoff", "guarded_handoff")
        assert entry.draft.reasons == ("sensitive",)


class TestCheckpointer:
    def test_a_paused_run_survives_a_new_graph(
        self,
        mcp: Running,
        tools: CountingTools,
        reviewer_tools: Callable[[str], SyncTools],
        ledger: InMemoryDecisionLedger,
        tmp_path: Path,
    ) -> None:
        path = tmp_path / "checkpoints.db"
        number = submit(mcp, MARCUS, "dg-sqlite", "laptop")
        with sqlite_saver(path) as saver:
            make_graph(mcp, tools, reviewer_tools, ledger, saver).start(number)

        with sqlite_saver(path) as saver:
            later = make_graph(mcp, tools, reviewer_tools, ledger, saver)
            assert later.state(number).waiting_for_review
            run = later.resume(number, ReviewAction(DANA, "sign_off", "Checked."))

        assert run.status == "denied"


@contextmanager
def sqlite_saver(path: Path) -> Iterator[SqliteSaver]:
    conn = sqlite3.connect(path, check_same_thread=False)
    try:
        saver = SqliteSaver(conn)
        saver.setup()
        yield saver
    finally:
        conn.close()


class TestWorker:
    def test_a_decide_job_runs_the_graph(self, graph: DecisionGraph, mcp: Running) -> None:
        number = submit(mcp, PRIYA, "dg-worker", "monitor")
        queue = InMemoryWorkQueue(mcp.container.clock, RetryPolicy(3, 1, 10))
        queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
        worker = Worker(
            queue=queue,
            handlers={DECIDE: decide_handler(graph)},
            owner="w1",
            lease_for=timedelta(seconds=60),
            concurrency=1,
        )

        job = worker.run_once()

        assert job is not None
        done = queue.by_key(decide_key(number))
        assert done is not None and done.state is JobState.DONE
        assert status(mcp, number) is S.APPROVED


class TestSpans:
    def test_one_trace_per_run_with_a_span_per_step(
        self, graph: DecisionGraph, mcp: Running, spans: InMemorySpanExporter
    ) -> None:
        number = submit(mcp, PRIYA, "dg-spans", "monitor")
        spans.clear()

        graph.start(number)

        finished = spans.get_finished_spans()
        [root] = [s for s in finished if s.name == "decision.run"]
        trace_id = root.context.trace_id
        in_trace = [s for s in finished if s.context.trace_id == trace_id]
        names = {s.name for s in in_trace}
        assert {"decision.decide", "decision.write_back"} <= names
        assert any("record_decision" in s.name for s in in_trace)  # MCP client and server
        for step in ("decision.decide", "decision.write_back"):
            [span] = [s for s in in_trace if s.name == step]
            assert span.parent is not None
            assert (span.attributes or {}).get("kestrel.request_number") == number
            assert (span.attributes or {}).get("openinference.span.kind") == "CHAIN"
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.decision is not None
        assert record.decision.trace_id == format(trace_id, "032x")

    def test_a_private_case_traces_no_content(
        self, graph: DecisionGraph, mcp: Running, spans: InMemorySpanExporter
    ) -> None:
        number = submit(mcp, LENA, "dg-private-spans", "private")
        spans.clear()

        graph.start(number)

        for span in spans.get_finished_spans():
            attributes = {str(v) for v in (span.attributes or {}).values()}
            assert not any("Private case" in a for a in attributes), span.name
