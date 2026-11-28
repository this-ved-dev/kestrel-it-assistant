"""The Conversation API (FastAPI). Authorisation layers 1 and 2 of brief section 4.6 (ADR 0020).

- **Every route needs the UI's client token** (``kestrel.api.auth``). Otherwise it's 401.
- **The employee is asserted once.** ``POST /v1/conversations`` binds a new conversation
  to the employee the UI picked. Turns, Submit and request views carry no employee ID
  (extra fields are refused), and the API resolves the employee from the binding.
- **Reviewers** start a reviewer session, which is refused (403) unless the person is
  an active reviewer. Their review resumes the paused decision run, and the MCP server
  checks the reviewer again.
- **Read pages** (M6):
  - My requests lists the bound employee's requests with their cards, through
    ``list_my_requests`` and ``get_my_request``, so the MCP server scopes them.
  - The Review queue lists requests waiting for a reviewer, with work notes as plain
    text. A private case shows only the employee's contact details.
  - The Policy page serves the sections the bound employee may see
    (``kestrel.api.policy``). A restricted section answers exactly like a missing one.
- **The request form** (``POST .../requests``) creates the same record the chat's Submit
  does, with the same tool, and queues its ``decide`` job. Its Submit is the confirmation.
  - The router's rules (sensitive, manipulation) run on its free text before anything
    is saved. A flagged form opens the conversation's case, exactly as a flagged chat
    turn does: a private one never stores or traces what the employee wrote.
  - Items must be in the employee's role bundle, resolved here from the HR record.
  - The type follows the lines: several is ``multi_item``, a replacement is
    ``replacement_refresh``, otherwise ``in_bundle_request``. No model is asked.
  - A replayed idempotency key returns the same request.
- **Card actions** (``POST .../actions``) carry the card's ``card_id``. The API refuses
  another employee's request (the same 404 as a missing one), a card a newer one has
  replaced (409 with the current card), and an action the card doesn't offer (422). The
  first result for an idempotency key is kept and returned again for a replay.

Every handler runs in a span (``api.<route>``) correlated with the conversation. The
spans of turns, submits, actions and reviews go to the trace store; read routes, which
the UI polls, are traced but never stored (``telemetry.store.not_stored``).

- **Activity** (ADR 0037): ``GET .../conversations/{id}/activity`` is the steps of the
  conversation's turns and of its requests' decision runs.
  ``GET .../conversations/{id}/requests/{number}/activity`` is one of the employee's
  requests, and ``GET .../reviewer-sessions/{id}/requests/{number}/activity`` one on the
  Review queue. A private request shows only "Handed off privately".
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

from kestrel.api.cards import (
    CARD_SCHEMA_VERSION,
    Card,
    CardAction,
    card_for_reply,
    card_for_request,
)
from kestrel.api.policy import PolicyLibrary, PolicySection
from kestrel.domain.activity import Run, SpanRecord, present
from kestrel.domain.models import CardType, Employee, Outcome, RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.queue import DECIDE, decide_key
from kestrel.domain.router_rules import apply_rules
from kestrel.orchestration.conversation_graph import (
    CASE_LINES,
    WRONG_TEXT,
    ConversationError,
    ConversationGraph,
    Reply,
)
from kestrel.orchestration.decision_graph import DecisionGraph, ReviewAction
from kestrel.orchestration.pipelines.guarded_handoff import guarded_handoff
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.clock import Clock
from kestrel.ports.queue import WorkQueue
from kestrel.ports.records import ConversationDirectory, EmployeeDirectory, EntitlementCatalog
from kestrel.ports.tools import ToolCallError
from kestrel.ports.traces import TraceStore
from kestrel.telemetry.redaction import sensitive_content
from kestrel.telemetry.setup import correlate
from kestrel.telemetry.store import not_stored

_STATUS_FOR_CODE = {"forbidden": 403, "conflict": 409, "invalid_argument": 422, "not_found": 404}
# What ``POST .../review`` accepts in each waiting status (``record_review``).
REVIEW_ACTIONS: Mapping[str, tuple[tuple[str, str], ...]] = {
    "awaiting_signoff": (("sign_off", "Confirm denial"), ("approve", "Overturn")),
    "escalated": (("approve", "Approve"), ("deny", "Deny")),
}
NO_SECTION = "no such policy section"  # the same for a missing and a restricted section
STALE_CARD = "This card is out of date"
# The card actions the server carries out. The others are the conversation's own routes
# (Submit) or the UI's (Edit, Cancel, Try again, reply chips).
SERVER_ACTIONS = frozenset({"view_request", "view_ticket", "open_diagnostic_ticket"})
_REPLAYS_KEPT = 10_000
_CASE_EMPLOYEE = ("title", "department", "office", "bundle_id", "bundle_name")
_CASE_ASSET = ("asset_tag", "item_id", "category", "model", "state", "location")


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartConversation(_Body):
    """The employee the UI's "sign in as" picker chose."""

    employee_id: str = Field(pattern=r"^KES-\d{4}$")


class TurnIn(_Body):
    """One employee turn. ``turn_id`` makes a resend safe."""

    turn_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=4000)


class SubmitIn(_Body):
    """Submit the Confirm card, choosing a delivery location if the card is missing one."""

    delivery: Literal["office", "home"] | None = None


class FormLine(_Body):
    """One item on the request form. Its description is the employee's own words."""

    item_id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Z0-9][A-Z0-9-]*$")
    quantity: int = Field(default=1, ge=1, le=10)
    replacement: bool = False
    description: str | None = Field(default=None, max_length=500)


class FormIn(_Body):
    """The request form. ``idempotency_key`` makes a resend safe."""

    idempotency_key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")
    lines: list[FormLine] = Field(min_length=1, max_length=5)
    justification: str | None = Field(default=None, max_length=500)
    delivery: Literal["office", "home"]


class ActionIn(_Body):
    """A card button: the card it's on, the action and its request.

    ``row`` is a Multi-item outcome row, for that row's own action.
    """

    card_id: str = Field(min_length=1, max_length=64)
    action_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z_]+$")
    request_number: str = Field(pattern=r"^REQ-\d{6}$")
    idempotency_key: str = Field(min_length=1, max_length=64)
    row: int | None = Field(default=None, ge=0, le=19)


class ReviewIn(_Body):
    """A reviewer's action and the reason the brief requires for every action."""

    action: Literal["sign_off", "approve", "deny"]
    note: str = Field(min_length=1, max_length=500)


class MyRequest(BaseModel):
    """One row of My requests: the request's current card and where to open it."""

    request_number: str
    kind: str
    created_at: str
    decided_at: str | None
    view_url: str
    card: Card


class MyRequests(BaseModel):
    """The bound employee's requests, newest first."""

    card_schema_version: str = CARD_SCHEMA_VERSION
    requests: list[MyRequest]


class WorkNote(BaseModel):
    """A work note. ``text`` is data (partly model-written): show it as plain text."""

    at: str
    author: str
    text: str
    format: Literal["text"] = "text"


class ReviewItem(BaseModel):
    """One request on the Review queue.

    ``review_kind`` names the reviewer card: ``case_summary``, ``denial_signoff`` or
    ``private_case``. A private case has only the employee's ID, name and office and the
    employee's private hand-off card: no summary, work notes, equipment or trace link.
    ``actions`` are what ``POST .../review`` accepts now: none on the reviewer's own
    request, or while the run isn't paused for review.
    """

    request_number: str
    status: str
    review_kind: Literal["case_summary", "denial_signoff", "private_case"]
    waiting_for_review: bool
    own_request: bool
    summary: str | None
    proposed_outcome: str | None
    employee: dict[str, Any]
    equipment: list[dict[str, Any]]
    card: Card
    work_notes: list[WorkNote]
    actions: list[CardAction]


class ReviewQueue(BaseModel):
    """Requests waiting for a reviewer, oldest first."""

    card_schema_version: str = CARD_SCHEMA_VERSION
    requests: list[ReviewItem]


class PolicySections(BaseModel):
    """The sections the bound employee may see, in document order."""

    sections: list[PolicySection]


class ActivityStep(BaseModel):
    """One step of a run (``domain.activity.Step``). Every text field is data: plain text."""

    kind: str
    title: str
    duration_ms: float
    ok: bool
    facts: list[tuple[str, str]]
    input: str | None
    output: str | None


class ActivityRun(BaseModel):
    """One run: a turn, a submit, a decision run or a review."""

    trace_id: str
    label: str
    started_ns: int
    duration_ms: float | None
    running: bool
    request_number: str | None
    private: bool
    steps: list[ActivityStep]


class Activity(BaseModel):
    """Runs, oldest first."""

    runs: list[ActivityRun]


@dataclass(frozen=True)
class OwnedRequest:
    """One of an employee's requests: where it came from, and whether it is private."""

    request_number: str
    conversation_id: str
    private: bool


@dataclass(frozen=True)
class QueuedRequest:
    """A request waiting for a reviewer, and whose it is."""

    request_number: str
    employee_id: str


@dataclass(frozen=True)
class ApiDeps:
    """What the API needs; the factory builds it.

    ``review_queue`` lists the requests waiting for a reviewer, oldest first.
    ``employee_names`` (every employee's name by ID) is for the router's rules, which spot
    a question about someone else.
    """

    conversations: ConversationDirectory
    directory: EmployeeDirectory
    clock: Clock
    conversation: ConversationGraph
    decision: DecisionGraph
    tools: SyncTools
    verify_client: Callable[[str], str | None]
    traces: TraceStore
    requests_of: Callable[[str], Sequence[OwnedRequest]]
    review_within: str
    review_queue: Callable[[], Sequence[QueuedRequest]]
    policy: PolicyLibrary
    queue: WorkQueue
    entitlements: EntitlementCatalog
    employee_names: Mapping[str, str]
    item_names: Mapping[str, str] = field(default_factory=dict)
    new_id: Callable[[], str] = field(default=lambda: uuid4().hex)


def create_app(deps: ApiDeps) -> FastAPI:
    """The FastAPI app."""
    tracer = trace.get_tracer(__name__)
    reviewer_sessions: dict[str, str] = {}  # process-local, like the UI session (M6)
    sessions_lock = threading.Lock()
    # The first result for each (conversation, idempotency key), with the action it was for.
    # Process-local: after a restart a replay runs again, and every action is idempotent.
    replays: OrderedDict[tuple[str, str], tuple[str, dict[str, Any]]] = OrderedDict()

    def client(authorization: Annotated[str | None, Header()] = None) -> str:
        scheme, _, token = (authorization or "").partition(" ")
        found = deps.verify_client(token) if scheme.lower() == "bearer" and token else None
        if found is None:
            raise HTTPException(401, "a valid client token is required")
        return found

    app = FastAPI(
        title="Kestrel Conversation API",
        version=CARD_SCHEMA_VERSION,
        dependencies=[Depends(client)],
        # FastAPI's native telemetry is off. Its HTTP span starts from a fresh context
        # (the W3C propagator's default), so it can't carry the conversation's
        # correlation, and its logs record validation failures, which can echo the
        # employee's text. The api.<route> spans below are the roots instead.
        telemetry={"tracing": False, "operation_spans": False, "metrics": False, "logs": False},
    )

    @contextmanager
    def span(
        name: str,
        conversation_id: str | None = None,
        request_number: str | None = None,
        *,
        stored: bool = True,
    ) -> Iterator[trace.Span]:
        with (
            nullcontext() if stored else not_stored(),
            correlate(conversation_id=conversation_id, request_number=request_number),
            tracer.start_as_current_span(
                f"api.{name}",
                kind=trace.SpanKind.SERVER,
                attributes={"openinference.span.kind": "CHAIN"},
            ) as current,
        ):
            yield current

    def employee_of(conversation_id: str) -> str:
        employee_id = deps.conversations.employee_of(conversation_id)
        if employee_id is None:
            raise HTTPException(404, "no such conversation")
        return employee_id

    def employee_record(conversation_id: str) -> Employee:
        employee = deps.directory.get(employee_of(conversation_id))
        if employee is None:
            raise HTTPException(404, "no such conversation")
        return employee

    def session_reviewer(session_id: str) -> str:
        with sessions_lock:
            reviewer_id = reviewer_sessions.get(session_id)
        if reviewer_id is None:
            raise HTTPException(404, "no such reviewer session")
        return reviewer_id

    def card(reply: Reply) -> dict[str, Any]:
        return card_for_reply(reply).model_dump(mode="json")

    def request_card(conversation_id: str, request_number: str) -> Card:
        try:
            detail = deps.tools.call(
                "get_my_request",
                {"conversation_id": conversation_id, "request_number": request_number},
                sensitive=True,  # the type isn't known until it returns
            )
        except ToolCallError as exc:
            raise HTTPException(_STATUS_FOR_CODE.get(exc.code, 503), "request not found") from exc
        return card_for_request(
            detail,
            deps.decision.state(request_number).next_steps,
            review_within=deps.review_within,
            item_names=deps.item_names,
        )

    def review_item(queued: QueuedRequest, reviewer_id: str) -> ReviewItem | None:
        number = queued.request_number
        try:
            context = deps.tools.call(
                "get_request_context",
                {"request_number": number},
                sensitive=True,  # the requester's records, and the type isn't known yet
            )
        except ToolCallError as exc:
            if exc.code == "not_found":
                return None  # gone since it was listed
            raise HTTPException(503, "the review queue is unavailable") from exc
        request, person = context["request"], context["employee"]
        run = deps.decision.state(number)
        built = card_for_request(
            request,
            run.next_steps,
            review_within=deps.review_within,
            item_names=deps.item_names,
        )
        status = str(request["status"])
        own = queued.employee_id == reviewer_id
        common: dict[str, Any] = {
            "request_number": number,
            "status": status,
            "waiting_for_review": run.waiting_for_review,
            "own_request": own,
            "card": built,
            "actions": [
                CardAction(id=action, label=label)
                for action, label in REVIEW_ACTIONS.get(status, ())
                if run.waiting_for_review and not own
            ],
        }
        contact = {"employee_id": queued.employee_id, "name": person["name"]}
        if request["request_type"] == RequestType.SENSITIVE.value:
            # Only what's needed to contact the employee: nothing they wrote, no trace.
            return ReviewItem(
                **common,
                review_kind="private_case",
                summary=None,
                proposed_outcome=None,
                employee={**contact, "office": person["office"]},
                equipment=[],
                work_notes=[],
            )
        decision = request.get("decision") or {}
        return ReviewItem(
            **common,
            review_kind="denial_signoff" if status == "awaiting_signoff" else "case_summary",
            summary=request.get("summary"),
            proposed_outcome=decision.get("outcome"),
            employee={**contact, **{key: person[key] for key in _CASE_EMPLOYEE}},
            equipment=[
                {key: asset[key] for key in _CASE_ASSET} for asset in context.get("equipment") or []
            ],
            work_notes=[
                WorkNote(at=str(n["at"]), author=str(n["author"]), text=str(n["text"]))
                for n in request.get("work_notes") or []
            ],
        )

    def received(conversation_id: str, created: Mapping[str, Any]) -> dict[str, Any]:
        """The Request received card for a new request, or the current card on a replay."""
        number = str(created["request_number"])
        if created["status"] not in ("received", "checking_policy"):
            return request_card(conversation_id, number).model_dump(mode="json")
        return card(
            Reply(
                CardType.REQUEST_RECEIVED,
                Outcome.CLARIFY,
                f"Request {number} received. You'll see the decision here.",
                data={"request_number": number, "status": created["status"]},
                request_number=number,
            )
        )

    def form_case(conversation_id: str, body: FormIn, signals: RequestSignals) -> dict[str, Any]:
        """A flagged form opens the conversation's case, as a flagged chat turn does.

        The case keeps none of the form's text, only the fixed line for its kind.
        """
        request_type = (
            RequestType.SENSITIVE if signals.sensitive else RequestType.SUSPECTED_MANIPULATION
        )
        line, slug = CASE_LINES[request_type]
        created = deps.tools.call(
            "create_equipment_request",
            {
                "conversation_id": conversation_id,
                "summary": line,
                "idempotency_key": f"{conversation_id}:{slug}",
                "request_type": request_type.value,
                "lines": [{"item_id": None, "description": line}],
                "delivery": body.delivery,
            },
            sensitive=signals.sensitive,
        )
        number = str(created["request_number"])
        deps.queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
        result = guarded_handoff(signals, deps.entitlements.entitlements().clauses)
        return card(
            Reply(
                result.card,
                result.outcome,
                result.text,
                clauses=result.clauses,
                next_steps=result.next_steps,
                data=dict(result.data),
                request_number=number,
                pipeline=result.pipeline,
                strategy=result.strategy,
            )
        )

    def form_request(conversation_id: str, employee: Employee, body: FormIn) -> dict[str, Any]:
        """Check the items against the role bundle, then create the request and queue it."""
        ent = deps.entitlements.entitlements()
        bundle = ent.bundles.get(employee.bundle_id or "")
        refused = sorted(
            {
                line.item_id
                for line in body.lines
                if bundle is None or line.item_id not in ent.catalogue
                or not bundle.includes(line.item_id)
            }
        )  # fmt: skip
        if refused:
            raise HTTPException(422, f"not in your role's catalogue: {', '.join(refused)}")
        if len(body.lines) > 1:
            request_type = RequestType.MULTI_ITEM
        elif body.lines[0].replacement:
            request_type = RequestType.REPLACEMENT_REFRESH
        else:
            request_type = RequestType.IN_BUNDLE_REQUEST
        summary = "; ".join(
            f"{line.quantity} x {ent.catalogue[line.item_id].name}" for line in body.lines
        )
        created = deps.tools.call(
            "create_equipment_request",
            {
                "conversation_id": conversation_id,
                "summary": summary[:200],
                "idempotency_key": f"{conversation_id}:form:{body.idempotency_key}",
                "request_type": request_type.value,
                "lines": [
                    {
                        "item_id": line.item_id,
                        "quantity": line.quantity,
                        "replacement": line.replacement,
                        "description": line.description or "",
                    }
                    for line in body.lines
                ],
                "delivery": body.delivery,
                "justification": body.justification or None,
            },
        )
        number = str(created["request_number"])
        deps.queue.enqueue(DECIDE, decide_key(number), {"request_number": number})
        return received(conversation_id, created)

    def offers(current: Card, action: str, row: int | None) -> bool:
        if row is None:
            return action in {a.id for a in current.actions}
        rows = current.data.get("rows") or []
        return row < len(rows) and action in (rows[row].get("actions") or [])

    def carry_out(conversation_id: str, body: ActionIn, current: Card) -> dict[str, Any]:
        if body.action_id != "open_diagnostic_ticket":
            return current.model_dump(mode="json")  # view_request, view_ticket
        arguments: dict[str, Any] = {
            "conversation_id": conversation_id,
            "request_number": body.request_number,
        }
        if body.row is not None:
            arguments["line"] = body.row
        number = str(deps.tools.call("create_ticket_for_request", arguments)["request_number"])
        with correlate(request_number=number):
            return request_card(conversation_id, number).model_dump(mode="json")

    def went_wrong() -> JSONResponse:
        reply = Reply(CardType.SOMETHING_WENT_WRONG, Outcome.CLARIFY, WRONG_TEXT)
        return JSONResponse(card(reply), status_code=503)

    @app.post("/v1/conversations", status_code=201)
    def start_conversation(body: StartConversation) -> dict[str, str]:
        if deps.directory.get(body.employee_id) is None:
            raise HTTPException(404, "no such employee")
        conversation_id = deps.new_id()
        with span("start", conversation_id, stored=False):
            deps.conversations.bind(conversation_id, body.employee_id)
        return {"conversation_id": conversation_id, "card_schema_version": CARD_SCHEMA_VERSION}

    @app.post("/v1/conversations/{conversation_id}/turns", response_model=None)
    def take_turn(conversation_id: str, body: TurnIn) -> dict[str, Any] | JSONResponse:
        employee_id = employee_of(conversation_id)
        with span("turn", conversation_id):
            try:
                reply = deps.conversation.turn(
                    conversation_id, employee_id, body.text, turn_id=body.turn_id
                )
            except ToolCallError:
                return went_wrong()
        return card(reply)

    @app.post("/v1/conversations/{conversation_id}/submit", response_model=None)
    def submit(conversation_id: str, body: SubmitIn) -> dict[str, Any] | JSONResponse:
        employee_id = employee_of(conversation_id)
        with span("submit", conversation_id):
            try:
                reply = deps.conversation.submit(
                    conversation_id, employee_id, delivery=body.delivery
                )
            except ConversationError as exc:
                raise HTTPException(409, str(exc)) from exc
            except ToolCallError:
                return went_wrong()
        return card(reply)

    @app.post("/v1/conversations/{conversation_id}/requests", response_model=None)
    def submit_form(conversation_id: str, body: FormIn) -> dict[str, Any] | JSONResponse:
        employee = employee_record(conversation_id)
        with span("form", conversation_id) as current:
            current.set_attribute("kestrel.form.lines", len(body.lines))
            # The rules run before anything is saved, on the form's free text only.
            said = [body.justification, *(line.description for line in body.lines)]
            text = [t for t in said if t and t.strip()]
            rules = (
                apply_rules(text, requester_id=employee.employee_id, names=deps.employee_names)
                if text
                else None
            )
            signals = rules.signals if rules else RequestSignals()
            flagged = signals.sensitive or signals.manipulation
            current.set_attribute("kestrel.form.flagged", flagged)
            try:
                if flagged:
                    with sensitive_content() if signals.sensitive else nullcontext():
                        made = form_case(conversation_id, body, signals)
                else:
                    made = form_request(conversation_id, employee, body)
            except ToolCallError:
                return went_wrong()
            current.set_attribute("kestrel.request_number", str(made["request_number"]))
        return made

    @app.post("/v1/conversations/{conversation_id}/actions", response_model=None)
    def card_action(conversation_id: str, body: ActionIn) -> dict[str, Any] | JSONResponse:
        employee_of(conversation_id)
        asked = body.model_dump_json(exclude={"idempotency_key"})
        replay_key = (conversation_id, body.idempotency_key)
        with span("action", conversation_id, body.request_number) as current:
            current.set_attribute("card.action", body.action_id)
            with sessions_lock:
                seen = replays.get(replay_key)
            if seen is not None:
                if seen[0] != asked:
                    raise HTTPException(422, "that idempotency key was used for another action")
                return seen[1]  # a replay does nothing
            now = request_card(conversation_id, body.request_number)
            current.set_attribute("card.type", now.type.value)
            if body.card_id != now.card_id:
                content = {"detail": STALE_CARD, "card": now.model_dump(mode="json")}
                return JSONResponse(content, status_code=409)
            if body.action_id not in SERVER_ACTIONS or not offers(now, body.action_id, body.row):
                raise HTTPException(422, "this card doesn't offer that action")
            try:
                result = carry_out(conversation_id, body, now)
            except ToolCallError as exc:
                if exc.code == "invalid_argument":
                    raise HTTPException(422, "there's no device of yours to check") from exc
                return went_wrong()
            with sessions_lock:
                replays[replay_key] = (asked, result)
                while len(replays) > _REPLAYS_KEPT:
                    replays.popitem(last=False)
        return result

    @app.get("/v1/conversations/{conversation_id}/requests")
    def my_requests(conversation_id: str) -> MyRequests:
        employee_of(conversation_id)
        with span("requests", conversation_id, stored=False):
            try:
                listed = deps.tools.call(
                    "list_my_requests", {"conversation_id": conversation_id}, sensitive=True
                )
            except ToolCallError as exc:
                raise HTTPException(503, "requests are unavailable") from exc
            rows = []
            for summary in listed["requests"]:
                number = str(summary["request_number"])
                with correlate(request_number=number):
                    built = request_card(conversation_id, number)
                rows.append(
                    MyRequest(
                        request_number=number,
                        kind=str(summary["kind"]),
                        created_at=str(summary["created_at"]),
                        decided_at=summary.get("decided_at"),
                        view_url=f"/v1/conversations/{conversation_id}/requests/{number}",
                        card=built,
                    )
                )
        return MyRequests(requests=rows)

    @app.get("/v1/conversations/{conversation_id}/requests/{request_number}")
    def view_request(conversation_id: str, request_number: str) -> dict[str, Any]:
        employee_of(conversation_id)
        with span("request", conversation_id, stored=False):
            built = request_card(conversation_id, request_number)
        return built.model_dump(mode="json")

    @app.get("/v1/conversations/{conversation_id}/policy")
    def policy(conversation_id: str) -> PolicySections:
        employee = employee_record(conversation_id)
        with span("policy", conversation_id, stored=False):
            return PolicySections(sections=deps.policy.visible_to(employee))

    @app.get("/v1/conversations/{conversation_id}/policy/{section_id}")
    def policy_section(conversation_id: str, section_id: str) -> PolicySection:
        employee = employee_record(conversation_id)
        with span("policy_section", conversation_id, stored=False):
            found = deps.policy.section(employee, section_id)
        if found is None:
            raise HTTPException(404, NO_SECTION)
        return found

    @app.get("/v1/conversations/{conversation_id}/activity")
    def conversation_activity(conversation_id: str) -> Activity:
        owned = deps.requests_of(employee_of(conversation_id))
        spans = list(deps.traces.for_conversation(conversation_id))
        for request in owned:
            if request.conversation_id == conversation_id:
                spans += deps.traces.for_request(request.request_number)
        return _activity(present(_unique(spans), private=_private(owned)))

    @app.get("/v1/conversations/{conversation_id}/requests/{request_number}/activity")
    def request_activity(conversation_id: str, request_number: str) -> Activity:
        owned = deps.requests_of(employee_of(conversation_id))
        if request_number not in {r.request_number for r in owned}:
            raise HTTPException(404, "request not found")  # as for a missing one
        spans = deps.traces.for_request(request_number)
        return _activity(present(spans, private=_private(owned)))

    @app.post("/v1/reviewer-sessions", status_code=201)
    def start_reviewer_session(body: StartConversation) -> dict[str, str]:
        reviewer = deps.directory.get(body.employee_id)
        if reviewer is None:
            raise HTTPException(404, "no such employee")
        if not reviewer.is_reviewer or not reviewer.is_active_on(deps.clock.now().date()):
            raise HTTPException(403, "only an active reviewer can open the review queue")
        session_id = deps.new_id()
        with sessions_lock:
            reviewer_sessions[session_id] = reviewer.employee_id
        return {"session_id": session_id}

    def active_reviewer(session_id: str) -> Employee:
        reviewer = deps.directory.get(session_reviewer(session_id))
        if (
            reviewer is None
            or not reviewer.is_reviewer
            or not reviewer.is_active_on(deps.clock.now().date())
        ):
            raise HTTPException(403, "only an active reviewer can open the review queue")
        return reviewer

    @app.get("/v1/reviewer-sessions/{session_id}/queue")
    def review_queue(session_id: str) -> ReviewQueue:
        reviewer = active_reviewer(session_id)
        with span("review_queue", stored=False):
            items = []
            for queued in deps.review_queue():
                with correlate(request_number=queued.request_number):
                    item = review_item(queued, reviewer.employee_id)
                if item is not None:
                    items.append(item)
        return ReviewQueue(requests=items)

    @app.get("/v1/reviewer-sessions/{session_id}/requests/{request_number}/activity")
    def review_activity(session_id: str, request_number: str) -> Activity:
        active_reviewer(session_id)
        queued = next((q for q in deps.review_queue() if q.request_number == request_number), None)
        if queued is None:
            raise HTTPException(404, "request not found")
        owned = deps.requests_of(queued.employee_id)
        spans = deps.traces.for_request(request_number)
        return _activity(present(spans, private=_private(owned)))

    @app.post("/v1/reviewer-sessions/{session_id}/requests/{request_number}/review")
    def review(session_id: str, request_number: str, body: ReviewIn) -> dict[str, Any]:
        reviewer_id = session_reviewer(session_id)
        with span("review"):
            try:
                run = deps.decision.resume(
                    request_number, ReviewAction(reviewer_id, body.action, body.note)
                )
            except LookupError as exc:
                raise HTTPException(404, "no decision run for that request") from exc
            except ToolCallError as exc:
                raise HTTPException(_STATUS_FOR_CODE.get(exc.code, 503), exc.message) from exc
        return {
            "request_number": request_number,
            "status": run.status,
            "waiting_for_review": run.waiting_for_review,
            "finished": run.finished,
        }

    return app


def _unique(spans: Sequence[SpanRecord]) -> list[SpanRecord]:
    return list({s.span_id: s for s in spans}.values())


def _private(owned: Sequence[OwnedRequest]) -> frozenset[str]:
    return frozenset(r.request_number for r in owned if r.private)


def _activity(runs: Sequence[Run]) -> Activity:
    return Activity(
        runs=[
            ActivityRun(
                trace_id=r.trace_id,
                label=r.label,
                started_ns=r.started_ns,
                duration_ms=r.duration_ms,
                running=r.running,
                request_number=r.request_number,
                private=r.private,
                steps=[
                    ActivityStep(
                        kind=step.kind,
                        title=step.title,
                        duration_ms=step.duration_ms,
                        ok=step.ok,
                        facts=list(step.facts),
                        input=step.input,
                        output=step.output,
                    )
                    for step in r.steps
                ],
            )
            for r in runs
        ]
    )
