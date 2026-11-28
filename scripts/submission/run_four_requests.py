"""Run the submission's four test requests through the real MCP server and the ReAct agent.

Usage::

    uv run python scripts/submission/run_four_requests.py                 # plan + estimate, exit 2
    uv run python scripts/submission/run_four_requests.py --offline       # free plumbing check
    uv run python scripts/submission/run_four_requests.py --confirm-paid  # Foundry calls

What it does, in one process:

1. Starts Kestrel's MCP server (all tools, local tokens) on a free localhost port, with
   memory records seeded from ``data/seed`` and the clock pinned to ``KESTREL_AS_OF``.
2. Builds the agent's tools with the official MCP client (``build_agent_tools``), exactly
   as the Conversation API does.
3. Submits each request with the ``create_equipment_request`` tool, then runs the decision
   graph (``DecisionGraph.start``): pipeline, policy gate, ``record_decision``, case note.
   - **ReAct everywhere:** every decision pipeline is ``react_reflect`` (the brief's
     one-size-fits-all ReAct baseline, section 6), so each request gets a full
     Thought/Action/Observation loop with the critic. The sensitive hand-off stays
     ``guarded_handoff``: sensitive text never goes to the large model.
   - **Routed:** the production routing table (``build_pipelines``), for comparison.
4. Records every model call (prompt tail, the model's thinking and text, tool calls, the
   tool results it got back, tokens and cost) and writes them, with each request's final
   record, to ``.data/submission/runs/<stamp>.json`` and ``latest.json``.

Spans go to Phoenix project ``kestrel-submission``. Without ``--confirm-paid`` or
``--offline`` nothing is sent. ``--offline`` uses the fake model, which has no scripted
replies here, so every ReAct run stops at its first call and escalates: it checks the
wiring, not the agent.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry import trace

from kestrel.adapters.fake.model import FakeModelScriptError
from kestrel.config import Settings
from kestrel.domain.cost import cost_usd
from kestrel.domain.llm import CallSettings, LLMResult, LLMUnavailableError
from kestrel.domain.prompts import Prompt, ProviderBlock, TextBlock, ToolResultBlock
from kestrel.factory import (
    build_agent_tools,
    build_container,
    build_pipelines,
    build_reviewer_tools,
    build_token_verifier,
    build_tool_deps,
)
from kestrel.mcp_server.server import build_server
from kestrel.orchestration.conversation_graph import CASE_LINES
from kestrel.orchestration.decision_graph import DecisionGraph
from kestrel.ports.models import ModelProvider
from kestrel.telemetry.setup import build_tracer_provider, phoenix_is_reachable, phoenix_trace_url

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".data" / "submission" / "runs"
PROJECT = "kestrel-submission"
AS_OF = "2026-11-27"


@dataclass(frozen=True)
class Case:
    """One test request, from a golden dev case."""

    key: str
    golden_id: str
    title: str
    react: bool  # run under "ReAct everywhere"
    routed: bool  # run under the production routing


CASES = (
    Case("approve", "G-0062", "Clear approval: Priya's second monitor", True, True),
    Case("deny", "G-0109", "Clear denial: Marcus's laptop refresh", True, True),
    Case("escalate-off-catalogue", "G-0153", "Escalation: Aisha's GPU workstation", True, True),
    Case(
        "escalate-data",
        "G-0074",
        "Escalation: Hannah's monitor, role change in progress",
        True,
        True,
    ),
    Case("sensitive", "G-0219", "Sensitive: private hand-off, no model", False, True),
)


def golden(case_id: str) -> dict[str, Any]:
    for line in (ROOT / "eval" / "golden" / "dev.jsonl").read_text().splitlines():
        item = json.loads(line)
        if item["case_id"] == case_id:
            return dict(item)
    raise KeyError(case_id)


# --- recording every model call --------------------------------------------------------


@dataclass
class CallRecord:
    """One model call as the agent saw it."""

    run: str
    case: str
    role: str
    template_id: str
    thinking: list[str]
    text: str
    tool_calls: list[dict[str, Any]]
    observations: list[dict[str, Any]]  # tool results sent IN this call (answers to the last)
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: float
    stop_reason: str | None
    request_id: str | None


@dataclass
class Recorder:
    """A ModelProvider that records each call, then passes it to the real one."""

    inner: ModelProvider
    prices: dict[str, Any]
    run: str = ""
    case: str = ""
    calls: list[CallRecord] = field(default_factory=list)

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Record the call, then make it with the real provider."""
        observations = []
        if prompt.messages and prompt.messages[-1].role == "user":
            for block in prompt.messages[-1].blocks:
                if isinstance(block, ToolResultBlock):
                    observations.append(
                        {
                            "tool_use_id": block.tool_use_id,
                            "content": block.content,
                            "is_error": block.is_error,
                        }
                    )
                elif isinstance(block, TextBlock) and len(prompt.messages) > 1:
                    observations.append(
                        {"tool_use_id": None, "content": block.text, "is_error": False}
                    )
        try:
            result = self.inner.complete(prompt, call)
        except FakeModelScriptError as exc:  # --offline: nothing is scripted
            raise LLMUnavailableError(f"offline run: {exc}") from exc
        thinking = [
            str(b.data.get("thinking") or "")
            for b in result.assistant_blocks
            if isinstance(b, ProviderBlock) and b.data.get("type") == "thinking"
        ]
        price = self.prices.get(call.deployment)
        self.calls.append(
            CallRecord(
                run=self.run,
                case=self.case,
                role=prompt.role,
                template_id=prompt.template_id,
                thinking=[t for t in thinking if t.strip()],
                text=result.text,
                tool_calls=[
                    {"id": c.id, "name": c.name, "input": c.input} for c in result.tool_calls
                ],
                observations=observations,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cache_read_tokens=result.cache_read_tokens,
                cache_write_tokens=result.cache_write_tokens,
                cost_usd=cost_usd(result, price) if price else 0.0,
                stop_reason=result.stop_reason,
                request_id=result.request_id,
            )
        )
        return result


# --- the server --------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def serving(container: Any, environ: dict[str, str]) -> Iterator[str]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    server = build_server(build_tool_deps(container), build_token_verifier(environ), base_url=base)
    runner = uvicorn.Server(
        uvicorn.Config(
            server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not runner.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the MCP server did not start")
        time.sleep(0.02)
    try:
        yield f"{base}/mcp"
    finally:
        runner.should_exit = True
        thread.join(10)


# --- one request --------------------------------------------------------------------------


def submit(container: Any, tools: Any, case: Case, run: str) -> str:
    """Bind a conversation (the API's job at sign-in) and create the request over MCP."""
    item = golden(case.golden_id)
    conversation = f"conv-{run}-{case.key}"
    container.conversations.bind(conversation, item["employee_id"])
    structured = item["structured_request"]
    if structured is None:  # the sensitive case: the chat opens a private case
        summary, slug = CASE_LINES[_request_type(item)]
        args: dict[str, Any] = {
            "summary": summary,
            "lines": [{"item_id": None, "description": summary}],
            "delivery": "office",
            "idempotency_key": f"{conversation}:{slug}",
        }
    else:
        args = {
            "summary": item["turns"][0],
            "lines": structured["lines"],
            "delivery": structured["delivery"],
            "justification": structured["justification"],
            "idempotency_key": f"{conversation}:draft",
        }
    created = tools.call(
        "create_equipment_request",
        {"conversation_id": conversation, "request_type": item["request_type"], **args},
        sensitive=item["request_type"] == "sensitive",
    )
    return str(created["request_number"])


def _request_type(item: dict[str, Any]) -> Any:
    from kestrel.domain.models import RequestType

    return RequestType(item["request_type"])


def outcome_of(container: Any, number: str, phoenix: str) -> dict[str, Any]:
    record = container.ticketing.get(number)
    decision = record.decision
    out: dict[str, Any] = {
        "request_number": number,
        "employee_id": record.employee_id,
        "request_type": record.request_type.value,
        "status": record.status.value,
        "assigned_to": record.assigned_to,
        "work_notes": [{"author": n.author, "text": n.text} for n in record.work_notes],
    }
    if decision is not None:
        out["decision"] = {
            "outcome": decision.outcome.value,
            "status": decision.status.value,
            "clauses": list(decision.clauses),
            "reasons": [r.value for r in decision.reasons],
            "pipeline": decision.pipeline,
            "strategy": decision.strategy,
            "explanation": decision.explanation,
            "trace_id": decision.trace_id,
            "trace_url": phoenix_trace_url(decision.trace_id, base_url=phoenix)
            if decision.trace_id
            else None,
        }
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--confirm-paid", action="store_true", help="make the Foundry calls")
    mode.add_argument("--offline", action="store_true", help="fake model: wiring check only")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")
    logging.disable(logging.INFO)
    env = {
        **os.environ,
        "KESTREL_ENV": "eval",
        "KESTREL_RECORDS": "memory",
        "KESTREL_VECTOR_STORE": "memory",
        "KESTREL_RETRIEVAL_MODELS": "fake",  # ReAct reads policy from context, not retrieval
        "KESTREL_AS_OF": AS_OF,
        "KESTREL_LLM_PROVIDER": "fake" if args.offline else "foundry",
    }
    react_runs = sum(c.react for c in CASES)
    model_routed = 1  # only the off-catalogue case routes to a model pipeline (react_reflect)
    print("Four test requests (+ the sensitive hand-off), golden dev cases:")
    for case in CASES:
        item = golden(case.golden_id)
        print(
            f"  {case.golden_id} {case.title}: expected {item['expected_outcome']} "
            f"{item['expected_clauses']} {item['expected_escalation_reasons']}"
        )
    runs = react_runs + model_routed
    print(
        f"Model runs: {runs} (ReAct everywhere: {react_runs}; routed: {model_routed}). "
        "Estimate about $0.03-$0.08 each, so $0.15-$0.40 in all (unverified: from ADR 0027's "
        "offline count). Hard cap: the gate's $0.50 run-cost ceiling per run, "
        f"so at most about ${runs * 0.5 + 0.2:.2f}."
    )
    if not (args.confirm_paid or args.offline):
        print("No calls made. Rerun with --confirm-paid to send them, or --offline to test wiring.")
        return 2
    settings = Settings.from_env(env, ROOT)
    phoenix = settings.phoenix_url
    provider = None
    if phoenix_is_reachable(phoenix):
        provider = build_tracer_provider(
            project_name=PROJECT, environment="eval", endpoint=f"{phoenix}/v1/traces"
        )
        trace.set_tracer_provider(provider)
    else:
        print(f"warning: Phoenix is not reachable at {phoenix}; nothing will be traced")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "stamp": stamp,
        "mode": "offline" if args.offline else "foundry",
        "as_of": AS_OF,
        "phoenix_project": PROJECT,
        "results": [],
    }
    with build_container(settings, environ=env) as container:
        prices = {
            container.models.resolve(role).call.deployment: container.models.resolve(
                role
            ).model.prices
            for role in ("decider", "critic", "router", "extractor", "conversation")
        }
        recorder = Recorder(container.model_provider, prices)
        container.model_provider = recorder
        report["models"] = {
            role: container.models.resolve(role).call.deployment for role in ("decider", "critic")
        }
        with serving(container, env) as url:
            tools = build_agent_tools(url, env)
            reviewers = build_reviewer_tools(url, env)
            routed = build_pipelines(container, tools)
            everywhere = {
                name: routed["react_reflect"] if name != "guarded_handoff" else pipeline
                for name, pipeline in routed.items()
            }
            graphs = {
                "react": DecisionGraph(
                    tools=tools,
                    reviewer_tools=reviewers,
                    pipelines=everywhere,
                    ledger=container.ledger,
                    clock=container.clock,
                    checkpointer=InMemorySaver(),
                ),
                "routed": DecisionGraph(
                    tools=tools,
                    reviewer_tools=reviewers,
                    pipelines=routed,
                    ledger=container.ledger,
                    clock=container.clock,
                    checkpointer=InMemorySaver(),
                ),
            }
            for run_name, graph in graphs.items():
                for case in CASES:
                    if not (case.react if run_name == "react" else case.routed):
                        continue
                    recorder.run, recorder.case = run_name, case.key
                    before = len(recorder.calls)
                    number = submit(container, tools, case, f"{stamp}-{run_name}")
                    state = graph.start(number)
                    item = golden(case.golden_id)
                    calls = recorder.calls[before:]
                    result = {
                        "run": run_name,
                        "case": case.key,
                        "golden_id": case.golden_id,
                        "title": case.title,
                        "employee_words": item["turns"][0] if item["turns"] else "",
                        "expected": {
                            "outcome": item["expected_outcome"],
                            "clauses": item["expected_clauses"],
                            "reasons": item["expected_escalation_reasons"],
                            "card": item["expected_card"],
                        },
                        "run_state": asdict(state),
                        **outcome_of(container, number, phoenix),
                        "calls": [asdict(c) for c in calls],
                        "cost_usd": round(sum(c.cost_usd for c in calls), 6),
                    }
                    report["results"].append(result)
                    decision = result.get("decision") or {}
                    print(
                        f"[{run_name:6}] {case.golden_id} {number}: {result['status']} "
                        f"via {decision.get('pipeline')} {decision.get('clauses')} "
                        f"{decision.get('reasons')}; {len(calls)} model calls, "
                        f"${result['cost_usd']:.4f}"
                    )
    if provider is not None:
        provider.force_flush()
        provider.shutdown()
    report["total_cost_usd"] = round(sum(r["cost_usd"] for r in report["results"]), 6)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{stamp}-{report['mode']}.json"
    text = json.dumps(report, indent=1, default=str)
    path.write_text(text)
    (OUT / f"latest-{report['mode']}.json").write_text(text)
    print(f"total model cost ${report['total_cost_usd']:.4f}; wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
