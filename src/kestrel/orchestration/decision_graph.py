"""The decision graph (brief section 4.5): decide a request, write it back, pause for a reviewer.

One LangGraph thread per request (``decide:<request number>``, the queue key too):

1. **decide**: read the request and run the decision pipeline for its type
   (``domain.routing.decision_pipeline``): the guarded hand-off for a sensitive or
   manipulation request (no engine, no model), otherwise its routed pipeline, which applies
   the policy gate. A result that proposes approve or deny without the gate is refused
   before anything is written (:class:`UngatedDecisionError`).
2. **write_back**: ``record_decision``. An escalation or a denial awaiting sign-off is
   assigned to the review queue. Then one ledger row: ``decision``, or ``handoff``.
3. **note_case**: when the run stops for a reviewer and the pipeline gave a case summary
   (not for a private case), one work note with why a reviewer is needed, the suggested
   next step and the clauses. It's its own step, so a retry neither repeats nor loses it.
4. **await_review**: only for those two statuses. ``interrupt()`` pauses the run, and the
   checkpointer keeps it across restarts.

A reviewer's action goes through :meth:`DecisionGraph.resume`. It calls ``record_review``
with the reviewer's own token **first**, so the server checks the reviewer and the
transition before anything is resumed. LangGraph keeps a resume value even when the node
fails after it, so resuming with an action the server would refuse would leave the run
stuck on that value. The resumed node only appends the ``signoff`` or ``override`` row.

Every step is idempotent. ``record_decision`` and ``record_review`` treat a repeat as a
no-op, and the ledger gets at most one decision row and one review row per request. A
failed step resumes from that step (``invoke(None)``), so the decision isn't remade.

Node spans are written here, not by an instrumentor. They carry no graph state, because
the state holds the employee's records.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from opentelemetry import trace

from kestrel.domain.gate import GateResult
from kestrel.domain.ledger import LedgerDraft, LedgerEntry
from kestrel.domain.models import Outcome, RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.queue import decide_key
from kestrel.domain.requests import RequestStatus
from kestrel.domain.routing import decision_pipeline
from kestrel.orchestration.pipelines import DecisionPipeline, PipelineResult
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.clock import Clock
from kestrel.ports.ledger import DecisionLedger
from kestrel.telemetry.redaction import sensitive_content
from kestrel.telemetry.setup import correlate
from kestrel.worker.worker import Handler

AGENT = "kestrel-agent"
REVIEW_QUEUE = "IT Equipment Review"
WAITING = frozenset({RequestStatus.AWAITING_SIGNOFF.value, RequestStatus.ESCALATED.value})
_DECISION_EVENTS = frozenset({"decision", "handoff"})
_REVIEW_EVENTS = frozenset({"signoff", "override"})
_NO_TRACE = "0" * 32
_SPAN_KIND = "openinference.span.kind"

type ReviewerTools = Callable[[str], SyncTools]
"""Tools that call MCP as one reviewer (a ``Reviews.Write`` token for that subject)."""


class UngatedDecisionError(RuntimeError):
    """A pipeline proposed approve or deny without applying the policy gate (a bug)."""


class DecisionState(TypedDict, total=False):
    """The graph's checkpointed state. Plain JSON values only."""

    request_number: str
    request_type: str
    sensitive: bool
    result: dict[str, Any]
    status: str
    trace_id: str
    review: dict[str, Any]


class _Node(Protocol):
    """A graph node, as LangGraph's overloads expect it (the parameter is named ``state``)."""

    def __call__(self, state: DecisionState) -> DecisionState: ...


@dataclass(frozen=True)
class ReviewAction:
    """A reviewer's action on a paused run.

    Attributes:
        reviewer_id: The reviewer's employee ID. The API checks it is the signed-in
            reviewer, and the server checks again.
        action: ``sign_off``, ``approve`` or ``deny``.
        note: The reviewer's reason, written to the work notes and the ledger.
    """

    reviewer_id: str
    action: str
    note: str


@dataclass(frozen=True)
class RunState:
    """Where a request's decision run stands.

    Attributes:
        request_number: The request.
        status: The request status the run last wrote, or None before write-back.
        waiting_for_review: Paused for a reviewer.
        finished: Nothing left to do.
        next_steps: Clauses that offer a way forward after a denial (from the gate).
    """

    request_number: str
    status: str | None
    waiting_for_review: bool
    finished: bool
    next_steps: tuple[str, ...] = ()


class DecisionGraph:
    """Runs and resumes decision runs."""

    def __init__(
        self,
        *,
        tools: SyncTools,
        reviewer_tools: ReviewerTools,
        pipelines: Mapping[str, DecisionPipeline],
        ledger: DecisionLedger,
        clock: Clock,
        checkpointer: Any,
        tracer: trace.Tracer | None = None,
    ) -> None:
        self._tools = tools
        self._reviewer_tools = reviewer_tools
        needed = {decision_pipeline(t) for t in RequestType}
        missing = sorted(needed - set(pipelines))
        if missing:
            raise ValueError(f"no decision pipeline registered for: {', '.join(missing)}")
        self._pipelines = dict(pipelines)
        self._ledger = ledger
        self._clock = clock
        self._tracer = tracer or trace.get_tracer(__name__)
        graph = StateGraph(DecisionState)
        graph.add_node("decide", self._step("decide", self._decide))
        graph.add_node("write_back", self._step("write_back", self._write_back))
        graph.add_node("note_case", self._step("note_case", self._note_case))
        graph.add_node("await_review", self._step("await_review", self._await_review))
        graph.add_edge(START, "decide")
        graph.add_edge("decide", "write_back")
        graph.add_conditional_edges(
            "write_back", _after_write_back, ["note_case", "await_review", END]
        )
        graph.add_edge("note_case", "await_review")
        graph.add_edge("await_review", END)
        self._app = graph.compile(checkpointer=checkpointer)

    # --- the public API --------------------------------------------------------------------

    def start(self, request_number: str) -> RunState:
        """Run the request's decision, or carry on a run that stopped on an error.

        A run that is paused or finished is left as it is.

        Raises:
            ToolCallError: If a tool fails; calling again resumes from the failed step.
        """
        with self._run("decision.run", request_number):
            snapshot = self._app.get_state(_config(request_number))
            if not snapshot.values:
                self._invoke({"request_number": request_number}, request_number)
            elif snapshot.next and not _waiting(snapshot):
                self._invoke(None, request_number)
        return self.state(request_number)

    def resume(self, request_number: str, review: ReviewAction) -> RunState:
        """Apply a reviewer's action, then resume the paused run.

        Raises:
            LookupError: If the request has no decision run.
            ToolCallError: If the server refuses the review (``forbidden``, ``conflict``,
                ``invalid_argument``). The run is left as it was.
        """
        with self._run("decision.resume", request_number):
            snapshot = self._app.get_state(_config(request_number))
            if not snapshot.values:
                raise LookupError(f"no decision run for {request_number}")
            sensitive = bool(snapshot.values.get("sensitive"))
            with sensitive_content() if sensitive else nullcontext():
                detail = self._reviewer_tools(review.reviewer_id).call(
                    "record_review",
                    {
                        "request_number": request_number,
                        "action": review.action,
                        "note": review.note,
                    },
                    sensitive=sensitive,
                )
            decision = detail.get("decision") or {}
            reviewed = {
                "reviewer_id": review.reviewer_id,
                "action": review.action,
                "note": review.note,
                "status": detail["status"],
                "outcome": decision.get("outcome"),
                "trace_id": decision.get("trace_id"),
            }
            if _waiting(snapshot):
                self._invoke(Command(resume=reviewed), request_number)
            elif snapshot.next:
                self._invoke(None, request_number)  # a review step that failed after resuming
        return self.state(request_number)

    def state(self, request_number: str) -> RunState:
        """The run's current state (an empty one if it never started)."""
        snapshot = self._app.get_state(_config(request_number))
        values = snapshot.values or {}
        review = values.get("review") or {}
        return RunState(
            request_number=request_number,
            status=review.get("status") or values.get("status"),
            waiting_for_review=_waiting(snapshot),
            finished=bool(values) and not snapshot.next,
            next_steps=tuple((values.get("result") or {}).get("next_steps") or ()),
        )

    # --- the nodes -------------------------------------------------------------------------

    def _decide(self, state: DecisionState) -> DecisionState:
        number = state["request_number"]
        # Content off: the type isn't known until this returns, and the context is the
        # requester's records, so the client span never holds it (the server's span is
        # redacted for sensitive requests by the server itself).
        context = self._tools.call(
            "get_request_context", {"request_number": number}, sensitive=True
        )
        request_type = RequestType(context["request"]["request_type"])
        signals = RequestSignals(
            sensitive=request_type is RequestType.SENSITIVE,
            manipulation=request_type is RequestType.SUSPECTED_MANIPULATION,
        )
        name = decision_pipeline(request_type)
        result = self._pipelines[name].run(number, signals=signals)
        if result.gate is None:
            if result.outcome is not Outcome.ESCALATE:
                raise UngatedDecisionError(
                    f"{name} proposed {result.outcome.value} without the policy gate"
                )
            if any(row.outcome is not Outcome.ESCALATE for row in result.lines):
                raise UngatedDecisionError(f"{name} gave line outcomes without the policy gate")
            decided = _result(result, proposed=result.outcome, status=RequestStatus.ESCALATED)
        else:
            gate = result.gate
            self._tracer.start_span("policy_gate", attributes=_gate_attributes(gate)).end()
            decided = _result(
                result,
                proposed=gate.proposed.outcome,
                status=gate.status,
                rules_fired=[r.name for r in gate.rules if r.fired],
                override_reason=gate.override_reason,
            )
        return {
            "request_type": request_type.value,
            "sensitive": signals.sensitive,
            "result": decided,
        }

    def _write_back(self, state: DecisionState) -> DecisionState:
        number, result = state["request_number"], state["result"]
        sensitive = bool(state.get("sensitive"))
        detail = self._tools.call(
            "record_decision",
            {
                "request_number": number,
                "outcome": result["outcome"],
                "clauses": result["clauses"],
                "reasons": result["reasons"],
                "pipeline": result["pipeline"],
                "strategy": result["strategy"],
                "explanation": result["text"],
                "lines": result.get("lines", []),
            },
            sensitive=sensitive,
        )
        if detail["status"] in WAITING:
            self._tools.call(
                "assign_request",
                {"request_number": number, "queue": REVIEW_QUEUE},
                sensitive=sensitive,
            )
        trace_id = (detail.get("decision") or {}).get("trace_id") or _current_trace_id()
        self._append_once(
            LedgerDraft(
                event="handoff" if result["pipeline"] == "guarded_handoff" else "decision",
                request_number=number,
                trace_id=trace_id,
                recorded_at=self._clock.now(),
                actor=AGENT,
                pipeline=result["pipeline"],
                strategy=result["strategy"],
                proposed=result["proposed"],
                final=result["outcome"],
                status=detail["status"],
                clauses=tuple(result["clauses"]),
                reasons=tuple(result["reasons"]),
                rules_fired=tuple(result["rules_fired"]),
                override_reason=result["override_reason"],
                prompt_versions=(),
                run_cost_usd=result["cost_usd"],
            )
        )
        return {"status": detail["status"], "trace_id": trace_id}

    def _note_case(self, state: DecisionState) -> DecisionState:
        result = state["result"]
        summary = result["case_summary"]
        text = "\n".join(
            (
                "Case summary",
                f"Why a reviewer is needed: {summary['why']}",
                f"Suggested next step: {summary['next_step']}",
                f"Clauses: {', '.join(result['clauses'])}",
            )
        )
        self._tools.call("add_work_note", {"request_number": state["request_number"], "text": text})
        return {"status": state["status"]}

    def _await_review(self, state: DecisionState) -> DecisionState:
        number, result = state["request_number"], state["result"]
        review: dict[str, Any] = interrupt({"request_number": number, "status": state["status"]})
        same = review["outcome"] == result["outcome"]
        self._append_once(
            LedgerDraft(
                event="signoff" if same else "override",
                request_number=number,
                trace_id=review["trace_id"] or _current_trace_id(),
                recorded_at=self._clock.now(),
                actor=review["reviewer_id"],
                pipeline="review",
                strategy=review["action"],
                proposed=result["outcome"],
                final=review["outcome"],
                status=review["status"],
                clauses=tuple(result["clauses"]),
                reasons=(),
                rules_fired=(),
                override_reason=review["note"],
                prompt_versions=(),
                run_cost_usd=0.0,
            )
        )
        return {"review": review}

    # --- helpers ---------------------------------------------------------------------------

    def _append_once(self, draft: LedgerDraft) -> LedgerEntry:
        """Append unless the request already has a row of this kind (a retried step)."""
        group = _DECISION_EVENTS if draft.event in _DECISION_EVENTS else _REVIEW_EVENTS
        for entry in self._ledger.for_request(draft.request_number):
            if entry.draft.event in group:
                return entry
        return self._ledger.append(draft)

    def _invoke(self, value: Any, request_number: str) -> None:
        self._app.invoke(value, _config(request_number), durability="sync")

    def _step(self, name: str, node: _Node) -> _Node:
        def run(state: DecisionState) -> DecisionState:
            sensitive = bool(state.get("sensitive"))
            with (
                sensitive_content() if sensitive else nullcontext(),
                self._tracer.start_as_current_span(
                    f"decision.{name}",
                    attributes={_SPAN_KIND: "CHAIN"},
                    record_exception=name != "await_review",  # interrupt() raises to pause
                    set_status_on_exception=name != "await_review",
                ),
            ):
                return node(state)

        return run

    @contextmanager
    def _run(self, name: str, request_number: str) -> Iterator[None]:
        key = decide_key(request_number)
        with (
            correlate(request_number=request_number, thread_id=key),
            self._tracer.start_as_current_span(name, attributes={_SPAN_KIND: "CHAIN"}),
        ):
            yield


def _gate_attributes(gate: GateResult) -> dict[str, str | list[str]]:
    """What the gate decided, for the Activity panel: rule names and outcomes only."""
    attributes: dict[str, str | list[str]] = {
        _SPAN_KIND: "CHAIN",
        "kestrel.gate.proposed": gate.proposed.outcome.value,
        "kestrel.gate.engine_outcome": gate.engine_outcome.value,
        "kestrel.gate.final": gate.final.value,
        "kestrel.gate.status": gate.status.value,
        "kestrel.gate.rules_fired": [r.name for r in gate.rules if r.fired],
        "kestrel.gate.rules_passed": [r.name for r in gate.rules if not r.fired],
        "kestrel.gate.clauses": list(gate.clauses),
    }
    if gate.override_reason:
        attributes["kestrel.gate.override_reason"] = gate.override_reason
    return attributes


def decide_handler(graph: DecisionGraph) -> Handler:
    """The worker handler for ``decide`` jobs."""

    def handle(job: Any) -> None:
        graph.start(job.payload["request_number"])

    return handle


def _result(
    result: PipelineResult,
    *,
    proposed: Outcome,
    status: RequestStatus,
    rules_fired: list[str] | None = None,
    override_reason: str | None = None,
) -> dict[str, Any]:
    return {
        "pipeline": result.pipeline,
        "strategy": result.strategy,
        "outcome": result.outcome.value,
        "proposed": proposed.value,
        "status": status.value,
        "card": result.card.value,
        "clauses": list(result.clauses),
        "reasons": [r.value for r in result.reasons],
        "next_steps": list(result.next_steps),
        "text": result.text,
        "rules_fired": rules_fired or [],
        "override_reason": override_reason,
        "cost_usd": result.cost_usd,
        "lines": [
            {
                "outcome": row.outcome.value,
                "clauses": list(row.clauses),
                "reasons": [r.value for r in row.reasons],
            }
            for row in result.lines or (result.gate.lines if result.gate else ())
        ],
        "case_summary": (
            {"why": result.case_summary.why, "next_step": result.case_summary.next_step}
            if result.case_summary
            else None
        ),
    }


def _after_write_back(state: DecisionState) -> str:
    if state["status"] not in WAITING:
        return END
    if state["result"].get("case_summary") and not state.get("sensitive"):
        return "note_case"
    return "await_review"


def _config(request_number: str) -> Any:
    return {"configurable": {"thread_id": decide_key(request_number)}}


def _waiting(snapshot: Any) -> bool:
    """Paused at an interrupt that hasn't been resumed (a failed resume has an error)."""
    return any(task.interrupts and task.error is None for task in snapshot.tasks)


def _current_trace_id() -> str:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else _NO_TRACE
