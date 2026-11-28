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
  - ``clarify``: the clarification loop. The clarifier asks, and the next turn is routed
    again with every turn so far. After ``max_questions`` questions (an incomplete
    extraction counts as one), a still-vague turn opens a case for a reviewer (EQ-11.2).
  - ``fault`` or ``out_of_scope``: a fixed reply (M5 adds the ticket action)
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
from kestrel.orchestration.clarifier import Clarifier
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
STILL_VAGUE_TEXT = (
    "I still can't tell what you need, so I've passed this to the IT Equipment Review "
    "team. A reviewer will look at it and get in touch."
)
CHIP_SOMETHING_ELSE = "Something else"
FAULT_TEXT = (
    "It sounds like something isn't working. I can open a diagnostic ticket for the "
    "device; choose it below."
)
WRONG_TEXT = "Something went wrong on our side. Nothing was lost; please try again in a moment."
CASE_LINES = {
    RequestType.SENSITIVE: ("Private case", "private"),
    RequestType.SUSPECTED_MANIPULATION: ("Exception requested in chat", "exception"),
    RequestType.VAGUE: ("Request still unclear after clarification", "unclear"),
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
    clarifications: int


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
        clarifier: Clarifier,
        tools: SyncTools,
        queue: WorkQueue,
        entitlements: Entitlements,
        names: Mapping[str, str],
        checkpointer: Any,
        max_questions: int = 2,
        review_within: str = "2 working days",
        tracer: trace.Tracer | None = None,
    ) -> None:
        if max_questions < 1:
            raise ValueError("max_questions must be at least 1")
        self._router = router
        self._clarifier = clarifier
        self._max_questions = max_questions
        self._review_within = review_within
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
        equipment = self._tools.call("list_my_equipment", conversation)
        try:
            extracted = self._extractor.extract(
                state["turns"],
                visibility_class=profile["visibility_class"],
                context=(
                    f"Role bundle: {profile.get('bundle_name') or 'none'}. "
                    f"Work arrangement: {profile['work_arrangement']}. "
                    f"Current equipment: {_equipment(equipment['assets'])}."
                ),
            )
        except ExtractionError:
            return {"reply": _fixed(CardType.SOMETHING_WENT_WRONG, Outcome.CLARIFY, WRONG_TEXT)}
        extraction = extracted.extraction
        if not extraction.complete:
            asked = self._ask(state, extraction.missing_fields, spent=extracted.cost_usd)
            return {**asked, "draft": None}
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
        return {"reply": reply, "draft": draft, "clarifications": 0}

    def _handoff(self, state: ConversationState) -> ConversationState:
        route = state["route"]
        signals = RequestSignals(sensitive=route["sensitive"], manipulation=route["manipulation"])
        result = guarded_handoff(signals, self._entitlements.clauses)
        request_type = (
            RequestType.SENSITIVE if signals.sensitive else RequestType.SUSPECTED_MANIPULATION
        )
        # A private case never repeats what the employee wrote, even to the reviewer here.
        number, cases = self._open_case(state, request_type, CASE_LINES[request_type][0])
        return {"reply": _reply_from(result, request_number=number), "cases": cases}

    def _clarify(self, state: ConversationState) -> ConversationState:
        return self._ask(state, state["route"]["missing_fields"])

    def _ask(
        self, state: ConversationState, missing: Sequence[str], *, spent: float = 0.0
    ) -> ConversationState:
        """Ask the next clarifying question, or hand a still-vague request to a reviewer."""
        asked = state.get("clarifications", 0)
        if asked >= self._max_questions:
            return self._still_vague(state, asked, spent)
        conversation = {"conversation_id": state["conversation_id"]}
        view = self._tools.call("get_my_entitlements", conversation)
        items = self._role_items(view)
        question = self._clarifier.ask(
            state["turns"],
            items=[item["name"] for item in items],
            missing_fields=missing,
            question=asked + 1,
            of=self._max_questions,
        )
        data = {
            "missing_fields": list(missing),
            "question": asked + 1,
            "of": self._max_questions,
            "chips": _chips(view),
            "items": items,
        }
        reply = _fixed(
            CardType.CLARIFICATION,
            Outcome.CLARIFY,
            question.text,
            data=data,
            pipeline="clarify",
            strategy="fixed" if question.fallback else "clarifier",
            cost_usd=spent + question.cost_usd,
        )
        return {"reply": reply, "clarifications": asked + 1}

    def _still_vague(self, state: ConversationState, asked: int, spent: float) -> ConversationState:
        said = " / ".join(state["turns"])
        description = f"Still unclear after {asked} clarifying questions. They wrote: {said}"
        number, cases = self._open_case(state, RequestType.VAGUE, description[:500].rstrip())
        reply = _fixed(
            CardType.ESCALATED,
            Outcome.ESCALATE,
            STILL_VAGUE_TEXT,
            clauses=(self._entitlements.clauses.escalation,),
            data={"reasons": ["still_vague"], "review_within": self._review_within},
            request_number=number,
            pipeline="clarify",
            strategy="still_vague",
            cost_usd=spent,
        )
        return {"reply": reply, "cases": cases, "clarifications": 0}

    def _open_case(
        self, state: ConversationState, request_type: RequestType, description: str
    ) -> tuple[str, dict[str, str]]:
        """The conversation's case of this type (created once), with its decision queued."""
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
                    "lines": [{"item_id": None, "description": description}],
                    "delivery": "office",
                },
                sensitive=request_type is RequestType.SENSITIVE,
            )
            number = str(created["request_number"])
            cases[request_type.value] = number
        self._queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
        return number, cases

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

    def _role_items(self, view: Mapping[str, Any]) -> list[dict[str, str]]:
        """The item picker: the catalogue items the employee's role bundle includes."""
        items: dict[str, str] = {}
        for row in view.get("lines", []):
            for item_id in row["items"]:
                item = self._entitlements.catalogue.get(item_id)
                if item is not None:
                    items.setdefault(item_id, item.name)
        return [{"item_id": i, "name": n} for i, n in items.items()]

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


def _chips(view: Mapping[str, Any]) -> list[str]:
    """Quick replies for the Clarification card, from what the role includes and holds."""
    rows = {row["category"]: row for row in view.get("lines", [])}
    chips = []
    if rows.get("laptop", {}).get("held"):
        chips.append("My laptop is slow or faulty")
    if rows.get("monitor", {}).get("remaining"):
        chips.append("An extra monitor")
    return [*chips, CHIP_SOMETHING_ELSE]


def _fixed(
    card: CardType,
    outcome: Outcome,
    text: str,
    *,
    clauses: Sequence[str] = (),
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
        "clauses": list(clauses),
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


def _equipment(assets: list[dict[str, Any]]) -> str:
    """The employee's assets for the extractor's request context (ADR 0035), or "none"."""
    if not assets:
        return "none"
    parts = []
    for a in assets:
        faults = f", {len(a['faults'])} fault(s) on record" if a["faults"] else ""
        parts.append(
            f"{a['asset_tag']} {a['item_id']} ({a['model']}, bought {a['purchase_date']}, "
            f"{a['state']}{faults})"
        )
    return "; ".join(parts)
