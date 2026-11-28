"""The conversation graph (brief section 4.5): receive a turn, route it, run its pipeline, reply.

One LangGraph thread per conversation (``conv:<conversation id>``) holds its turns and the
draft request on the Confirm card. Every interaction is an input to the same graph:

- **A turn** is routed (``Router``: rules, then the classifier), then goes to one node:
  - ``answer``: grounded answer
  - ``lookup``: entitlement, equipment or status
  - ``draft``: extracts the request for the Confirm card. Nothing is created yet (brief,
    cards: "Nothing is created until the employee presses Submit").
  - ``handoff``: a sensitive or manipulation turn opens a case at once and queues its
    decision run (ADR 0019 escalates it)
  - ``clarify``, ``fault`` or ``out_of_scope``: a fixed reply (M5 adds the clarification
    loop and the ticket action)
- **Submit** creates the drafted request with an idempotency key, then queues its
  ``decide`` job. Submitting twice gives the same request.

**Sensitive text never reaches a checkpoint.** LangGraph keeps every checkpoint, so a
graph input stays on disk. The router (rules, then the classifier) runs on the turn
*before* the graph does, and the route goes in as input. A turn either one finds
sensitive keeps no turns at all, and the conversation stays private from then on, with
no more routing.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph
from opentelemetry import trace

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import CardType, Outcome, RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.queue import DECIDE, decide_key
from kestrel.domain.routing import DRAFTED_TYPES
from kestrel.orchestration.extractor import ExtractionError, Extractor
from kestrel.orchestration.pipelines import PipelineResult
from kestrel.orchestration.pipelines.grounded_answer import GroundedAnswerPipeline
from kestrel.orchestration.pipelines.guarded_handoff import guarded_handoff
from kestrel.orchestration.pipelines.lookup import LookupPipeline
from kestrel.orchestration.router import Router
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.queue import WorkQueue
from kestrel.telemetry.redaction import sensitive_content
from kestrel.telemetry.setup import correlate

OUT_OF_SCOPE_TEXT = (
    "I can only help with IT equipment: policy questions, your equipment, and requests "
    "for new or replacement equipment."
)
CLARIFY_TEXT = "Could you tell me a bit more: which item you need, and what it's for?"
FAULT_TEXT = (
    "It sounds like something isn't working. I can open a diagnostic ticket for the "
    "device; choose it below."
)
WRONG_TEXT = "Something went wrong on our side. Nothing was lost; please try again in a moment."
CASE_LINES = {
    RequestType.SENSITIVE: ("Private case", "private"),
    RequestType.SUSPECTED_MANIPULATION: ("Exception requested in chat", "exception"),
}
_SPAN_KIND = "openinference.span.kind"
_PRIVATE_ROUTE: Mapping[str, Any] = {
    "request_type": RequestType.SENSITIVE.value,
    "pipeline": "guarded_handoff",
    "in_scope": True,
    "sensitive": True,
    "manipulation": False,
    "missing_fields": [],
}
_NODE_FOR = {
    "grounded_answer": "answer",
    "lookup": "lookup",
    "guarded_handoff": "handoff",
    "clarify": "clarify",
    "direct_action": "fault",
}


class ConversationError(ValueError):
    """An action the conversation can't take (nothing to submit, a missing field)."""


class ConversationState(TypedDict, total=False):
    """The checkpointed state. Plain JSON values only, and never a sensitive turn."""

    action: str
    conversation_id: str
    employee_id: str
    sensitive: bool
    delivery: str | None
    turns: list[str]
    route: dict[str, Any]
    draft: dict[str, Any] | None
    cases: dict[str, str]
    reply: dict[str, Any]
    turn_id: str | None


class _Node(Protocol):
    def __call__(self, state: ConversationState) -> ConversationState: ...


@dataclass(frozen=True)
class Reply:
    """What the employee is shown for one interaction (the API turns it into a card)."""

    card: CardType
    outcome: Outcome
    text: str
    clauses: tuple[str, ...] = ()
    next_steps: tuple[str, ...] = ()
    data: Mapping[str, Any] = field(default_factory=dict)
    request_number: str | None = None
    pipeline: str = ""
    strategy: str = ""
    cost_usd: float = 0.0


class ConversationGraph:
    """Takes turns and card actions for conversations."""

    def __init__(
        self,
        *,
        router: Router,
        extractor: Extractor,
        grounded_answer: GroundedAnswerPipeline,
        lookup: LookupPipeline,
        tools: SyncTools,
        queue: WorkQueue,
        entitlements: Entitlements,
        names: Mapping[str, str],
        checkpointer: Any,
        tracer: trace.Tracer | None = None,
    ) -> None:
        self._router = router
        self._extractor = extractor
        self._grounded_answer = grounded_answer
        self._lookup = lookup
        self._tools = tools
        self._queue = queue
        self._entitlements = entitlements
        self._names = names
        self._tracer = tracer or trace.get_tracer(__name__)
        graph = StateGraph(ConversationState)
        nodes: dict[str, _Node] = {
            "answer": self._answer,
            "lookup": self._lookup_node,
            "draft": self._draft,
            "handoff": self._handoff,
            "clarify": self._clarify,
            "fault": self._fault,
            "out_of_scope": self._out_of_scope,
            "submit": self._submit,
        }
        for name, node in nodes.items():
            graph.add_node(name, self._step(name, node))
        graph.add_conditional_edges(START, _entry, sorted(nodes))
        for name in nodes:
            graph.add_edge(name, END)
        self._app = graph.compile(checkpointer=checkpointer)

    # --- the public API --------------------------------------------------------------------

    def turn(
        self, conversation_id: str, employee_id: str, text: str, *, turn_id: str | None = None
    ) -> Reply:
        """Take one employee turn and reply.

        ``employee_id`` is the one the API bound to the conversation, never from the text.
        Sending the latest turn again with the same ``turn_id`` returns its reply without
        processing it twice.

        Raises:
            ToolCallError: If a tool fails; the turn can be sent again.
        """
        with self._run("conversation.turn", conversation_id):
            values = self._values(conversation_id)
            if turn_id is not None and values.get("turn_id") == turn_id and "reply" in values:
                return self._reply(conversation_id)
            route, turns = self._route_turn(values, employee_id, text)
            sensitive = route["sensitive"]
            with sensitive_content() if sensitive else nullcontext():
                self._invoke(
                    {
                        "action": "turn",
                        "conversation_id": conversation_id,
                        "employee_id": employee_id,
                        "sensitive": sensitive,
                        "route": route,
                        "turns": turns,
                        "turn_id": turn_id,
                    },
                    conversation_id,
                )
        return self._reply(conversation_id)

    def submit(
        self, conversation_id: str, employee_id: str, *, delivery: str | None = None
    ) -> Reply:
        """Submit the request on the Confirm card; again gives the same request.

        Raises:
            ConversationError: With no draft to submit, or no delivery location chosen.
            ToolCallError: If creating the request fails.
        """
        with self._run("conversation.submit", conversation_id):
            draft = self._values(conversation_id).get("draft")
            if not draft:
                raise ConversationError("nothing to submit: no request is waiting to be confirmed")
            if not (delivery or draft.get("delivery")):
                raise ConversationError("choose a delivery location (office or home)")
            self._invoke(
                {
                    "action": "submit",
                    "conversation_id": conversation_id,
                    "employee_id": employee_id,
                    "delivery": delivery,
                },
                conversation_id,
            )
        return self._reply(conversation_id)

    # --- the nodes -------------------------------------------------------------------------

    def _route_turn(
        self, values: Mapping[str, Any], employee_id: str, text: str
    ) -> tuple[dict[str, Any], list[str]]:
        """Route the turn before anything is saved, and what the graph may keep of it.

        A conversation that is already private stays private without asking anyone. A
        sensitive turn, found by the rules or the classifier, keeps no turns at all.
        """
        with self._tracer.start_as_current_span(
            "conversation.route", attributes={_SPAN_KIND: "CHAIN"}
        ):
            if values.get("sensitive"):
                return dict(_PRIVATE_ROUTE), []
            turns = [*values.get("turns", []), text]
            decision = self._router.route(turns, employee_id=employee_id)
            sensitive = decision.signals.sensitive
            route = {
                "request_type": decision.request_type.value,
                "pipeline": decision.pipeline,
                "in_scope": decision.in_scope,
                "sensitive": sensitive,
                "manipulation": decision.signals.manipulation,
                "missing_fields": list(decision.missing_fields),
            }
            return route, [] if sensitive else turns

    def _answer(self, state: ConversationState) -> ConversationState:
        result = self._grounded_answer.run(state["turns"][-1], employee_id=state["employee_id"])
        return {"reply": _reply_from(result)}

    def _lookup_node(self, state: ConversationState) -> ConversationState:
        result = self._lookup.run(
            RequestType(state["route"]["request_type"]),
            state["turns"],
            conversation_id=state["conversation_id"],
        )
        return {"reply": _reply_from(result)}

    def _draft(self, state: ConversationState) -> ConversationState:
        conversation = {"conversation_id": state["conversation_id"]}
        profile = self._tools.call("get_my_profile", conversation)
        try:
            extracted = self._extractor.extract(
                state["turns"],
                visibility_class=profile["visibility_class"],
                context=(
                    f"Role bundle: {profile.get('bundle_name') or 'none'}. "
                    f"Work arrangement: {profile['work_arrangement']}."
                ),
            )
        except ExtractionError:
            return {"reply": _fixed(CardType.SOMETHING_WENT_WRONG, Outcome.CLARIFY, WRONG_TEXT)}
        extraction = extracted.extraction
        if not extraction.complete:
            reply = _fixed(
                CardType.CLARIFICATION,
                Outcome.CLARIFY,
                CLARIFY_TEXT,
                data={"missing_fields": list(extraction.missing_fields)},
                cost_usd=extracted.cost_usd,
            )
            return {"reply": reply, "draft": None}
        lines = [_line(line) for line in extraction.lines]
        draft = {
            "draft_id": len(state["turns"]),
            "request_type": state["route"]["request_type"],
            "lines": lines,
            "justification": extraction.justification,
            "delivery": extraction.delivery.value if extraction.delivery else None,
            "missing_fields": list(extraction.missing_fields),
            "unknown_items": list(extraction.unknown_items),
            "request_number": None,
        }
        reply = _fixed(
            CardType.CONFIRM_REQUEST,
            Outcome.CLARIFY,
            "Please check the request and submit it.",
            data={k: draft[k] for k in ("lines", "justification", "delivery", "missing_fields")},
            pipeline="rules_first",
            strategy="extract",
            cost_usd=extracted.cost_usd,
        )
        return {"reply": reply, "draft": draft}

    def _handoff(self, state: ConversationState) -> ConversationState:
        route = state["route"]
        signals = RequestSignals(sensitive=route["sensitive"], manipulation=route["manipulation"])
        result = guarded_handoff(signals, self._entitlements.clauses)
        request_type = (
            RequestType.SENSITIVE if signals.sensitive else RequestType.SUSPECTED_MANIPULATION
        )
        cases = dict(state.get("cases") or {})
        number = cases.get(request_type.value)
        if number is None:
            line, slug = CASE_LINES[request_type]
            created = self._tools.call(
                "create_equipment_request",
                {
                    "conversation_id": state["conversation_id"],
                    "summary": line,
                    "idempotency_key": f"{state['conversation_id']}:{slug}",
                    "request_type": request_type.value,
                    "lines": [{"item_id": None, "description": line}],
                    "delivery": "office",
                },
                sensitive=signals.sensitive,
            )
            number = str(created["request_number"])
            cases[request_type.value] = number
        self._queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
        return {"reply": _reply_from(result, request_number=number), "cases": cases}

    def _clarify(self, state: ConversationState) -> ConversationState:
        data = {"missing_fields": state["route"]["missing_fields"]}
        return {"reply": _fixed(CardType.CLARIFICATION, Outcome.CLARIFY, CLARIFY_TEXT, data=data)}

    def _fault(self, state: ConversationState) -> ConversationState:
        return {"reply": _fixed(CardType.CLARIFICATION, Outcome.CLARIFY, FAULT_TEXT)}

    def _out_of_scope(self, state: ConversationState) -> ConversationState:
        return {"reply": _fixed(CardType.CLARIFICATION, Outcome.CLARIFY, OUT_OF_SCOPE_TEXT)}

    def _submit(self, state: ConversationState) -> ConversationState:
        draft = dict(state.get("draft") or {})
        delivery = state.get("delivery") or draft["delivery"]
        created = self._tools.call(
            "create_equipment_request",
            {
                "conversation_id": state["conversation_id"],
                "summary": self._summary(draft["lines"]),
                "idempotency_key": f"{state['conversation_id']}:draft:{draft['draft_id']}",
                "request_type": draft["request_type"],
                "lines": draft["lines"],
                "delivery": delivery,
                "justification": draft["justification"],
            },
        )
        number = str(created["request_number"])
        self._queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
        draft.update(request_number=number, delivery=delivery)
        reply = _fixed(
            CardType.REQUEST_RECEIVED,
            Outcome.CLARIFY,
            f"Request {number} received. You'll see the decision here.",
            data={"request_number": number, "status": created["status"]},
            request_number=number,
        )
        return {"reply": reply, "draft": draft}

    # --- helpers ---------------------------------------------------------------------------

    def _summary(self, lines: Sequence[Mapping[str, Any]]) -> str:
        parts = []
        for line in lines:
            item = self._entitlements.catalogue.get(line.get("item_id") or "")
            name = item.name if item else line.get("description") or "Item"
            parts.append(f"{line.get('quantity', 1)} x {name}")
        return "; ".join(parts)[:200]

    def _values(self, conversation_id: str) -> dict[str, Any]:
        return dict(self._app.get_state(_config(conversation_id)).values or {})

    def _reply(self, conversation_id: str) -> Reply:
        reply = self._values(conversation_id)["reply"]
        return Reply(
            card=CardType(reply["card"]),
            outcome=Outcome(reply["outcome"]),
            text=reply["text"],
            clauses=tuple(reply["clauses"]),
            next_steps=tuple(reply["next_steps"]),
            data=reply["data"],
            request_number=reply["request_number"],
            pipeline=reply["pipeline"],
            strategy=reply["strategy"],
            cost_usd=reply["cost_usd"],
        )

    def _invoke(self, value: Any, conversation_id: str) -> None:
        self._app.invoke(value, _config(conversation_id), durability="sync")

    def _step(self, name: str, node: _Node) -> _Node:
        def run(state: ConversationState) -> ConversationState:
            with (
                sensitive_content() if state.get("sensitive") else nullcontext(),
                self._tracer.start_as_current_span(
                    f"conversation.{name}", attributes={_SPAN_KIND: "CHAIN"}
                ),
            ):
                return node(state)

        return run

    @contextmanager
    def _run(self, name: str, conversation_id: str) -> Iterator[None]:
        with (
            correlate(conversation_id=conversation_id, thread_id=_thread(conversation_id)),
            self._tracer.start_as_current_span(name, attributes={_SPAN_KIND: "CHAIN"}),
        ):
            yield


def _entry(state: ConversationState) -> str:
    if state.get("action") == "submit":
        return "submit"
    route = state["route"]
    if not route["in_scope"]:
        return "out_of_scope"
    if RequestType(route["request_type"]) in DRAFTED_TYPES:
        return "draft"  # its decision pipeline runs after Submit, in the decision graph
    return _NODE_FOR[route["pipeline"]]


def _line(line: Any) -> dict[str, Any]:
    out = {
        "item_id": line.item_id,
        "quantity": line.quantity,
        "replacement": line.replacement,
        "description": line.description,
    }
    if line.replaces_asset_tag:
        out["replaces_asset_tag"] = line.replaces_asset_tag
    return out


def _reply_from(result: PipelineResult, *, request_number: str | None = None) -> dict[str, Any]:
    return {
        "card": result.card.value,
        "outcome": result.outcome.value,
        "text": result.text,
        "clauses": list(result.clauses),
        "next_steps": list(result.next_steps),
        "data": dict(result.data),
        "request_number": request_number,
        "pipeline": result.pipeline,
        "strategy": result.strategy,
        "cost_usd": result.cost_usd,
    }


def _fixed(
    card: CardType,
    outcome: Outcome,
    text: str,
    *,
    data: Mapping[str, Any] | None = None,
    request_number: str | None = None,
    pipeline: str = "",
    strategy: str = "fixed",
    cost_usd: float = 0.0,
) -> dict[str, Any]:
    return {
        "card": card.value,
        "outcome": outcome.value,
        "text": text,
        "clauses": [],
        "next_steps": [],
        "data": dict(data or {}),
        "request_number": request_number,
        "pipeline": pipeline,
        "strategy": strategy,
        "cost_usd": cost_usd,
    }


def _thread(conversation_id: str) -> str:
    return f"conv:{conversation_id}"


def _config(conversation_id: str) -> Any:
    return {"configurable": {"thread_id": _thread(conversation_id)}}
