"""The denial sign-off flag (brief section 4.5; ADR 0021) with the flag off, end to end.

One flag in ``config/app.yaml`` feeds both places that act on it: the gate's limits and
the MCP server's ``record_decision`` (``test_wiring`` checks they agree). With it off, a
denial is final at once: no review queue, no pause.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.memory.ledger import InMemoryDecisionLedger
from kestrel.api.cards import card_for_request
from kestrel.config import Settings
from kestrel.domain.models import CardType
from kestrel.domain.requests import RequestStatus
from kestrel.factory import (
    build_agent_tools,
    build_container,
    build_pipelines,
    build_reviewer_tools,
    build_tool_deps,
)
from kestrel.mcp_server.demo import seed_demo
from kestrel.orchestration.decision_graph import DecisionGraph
from kestrel.orchestration.pipelines.guarded_handoff import GuardedHandoffPipeline
from kestrel.orchestration.pipelines.rules_first import RulesFirstPipeline
from tests.live_mcp import ENVIRON, OFFLINE, Running, serving
from tests.orchestration.test_decision_graph import MARCUS, submit

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def flag_off(
    tmp_path_factory: pytest.TempPathFactory, spans: InMemorySpanExporter
) -> Iterator[Running]:
    settings = Settings.from_env(
        {"KESTREL_DATA_DIR": str(tmp_path_factory.mktemp("flag-off")), **OFFLINE}, ROOT
    )
    with build_container(settings, environ={}) as container:
        demo = seed_demo(container.conversations, container.ticketing)
        deps = replace(build_tool_deps(container), signoff_required=False)
        with serving(container, deps, demo) as running:
            yield running


def test_with_the_flag_off_a_denial_is_final(flag_off: Running) -> None:
    container = flag_off.container
    entitlements = container.entitlements.entitlements()
    limits = replace(container.app.gate_limits(entitlements), signoff_required=False)
    tools = build_agent_tools(flag_off.url, ENVIRON)
    ledger = InMemoryDecisionLedger()
    graph = DecisionGraph(
        tools=tools,
        reviewer_tools=build_reviewer_tools(flag_off.url, ENVIRON),
        pipelines={
            **build_pipelines(container, tools),  # every pipeline the graph needs
            "rules_first": RulesFirstPipeline(
                tools=tools, entitlements=entitlements, limits=limits
            ),
            "guarded_handoff": GuardedHandoffPipeline(entitlements.clauses),
        },
        ledger=ledger,
        clock=container.clock,
        checkpointer=InMemorySaver(),
    )
    number = submit(flag_off, MARCUS, "flag-off-laptop", "laptop")

    run = graph.start(number)

    assert (run.status, run.finished, run.waiting_for_review) == ("denied", True, False)
    record = container.ticketing.get(number)
    assert record is not None and record.status is RequestStatus.DENIED
    assert record.assigned_to is None
    [entry] = ledger.for_request(number)
    assert (entry.draft.final, entry.draft.status) == ("deny", "denied")
    detail = {
        "request_number": number,
        "summary": record.summary,
        "request_type": record.request_type.value,
        "status": record.status.value,
        "decision": {
            "clauses": list(record.decision.clauses) if record.decision else [],
            "explanation": record.decision.explanation if record.decision else "",
            "trace_id": None,
        },
    }
    card = card_for_request(detail, run.next_steps, "http://127.0.0.1:6006", review_within="x")
    assert card.type is CardType.DENIED and card.next_steps == ["EQ-4.2"]
    assert "reviewer" not in card.text
