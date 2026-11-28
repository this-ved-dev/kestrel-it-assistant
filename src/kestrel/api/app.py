"""The Conversation API (FastAPI). Authorisation layers 1 and 2 of brief section 4.6 (ADR 0020).

- **Every route needs the UI's client token** (``kestrel.api.auth``). Otherwise it's 401.
- **The employee is asserted once.** ``POST /v1/conversations`` binds a new conversation
  to the employee the UI picked. Turns, Submit and request views carry no employee ID
  (extra fields are refused), and the API resolves the employee from the binding.
- **Reviewers** start a reviewer session, which is refused (403) unless the person is
  an active reviewer. Their review resumes the paused decision run, and the MCP server
  checks the reviewer again.

Every handler runs in a span (``api.<route>``) correlated with the conversation, so a
turn's whole trace sits in that conversation's Phoenix session.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

from kestrel.api.cards import CARD_SCHEMA_VERSION, Card, card_for_reply, card_for_request
from kestrel.domain.models import CardType, Outcome
from kestrel.orchestration.conversation_graph import (
    WRONG_TEXT,
    ConversationError,
    ConversationGraph,
    Reply,
)
from kestrel.orchestration.decision_graph import DecisionGraph, ReviewAction
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.clock import Clock
from kestrel.ports.records import ConversationDirectory, EmployeeDirectory
from kestrel.ports.tools import ToolCallError
from kestrel.telemetry.setup import correlate

_STATUS_FOR_CODE = {"forbidden": 403, "conflict": 409, "invalid_argument": 422, "not_found": 404}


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


class ReviewIn(_Body):
    """A reviewer's action and the reason the brief requires for every action."""

    action: Literal["sign_off", "approve", "deny"]
    note: str = Field(min_length=1, max_length=500)


@dataclass(frozen=True)
class ApiDeps:
    """What the API needs; the factory builds it."""

    conversations: ConversationDirectory
    directory: EmployeeDirectory
    clock: Clock
    conversation: ConversationGraph
    decision: DecisionGraph
    tools: SyncTools
    verify_client: Callable[[str], str | None]
    phoenix_url: str
    review_within: str
    item_names: Mapping[str, str] = field(default_factory=dict)
    new_id: Callable[[], str] = field(default=lambda: uuid4().hex)


def create_app(deps: ApiDeps) -> FastAPI:
    """The FastAPI app."""
    tracer = trace.get_tracer(__name__)
    reviewer_sessions: dict[str, str] = {}  # process-local, like the UI session (M6)
    sessions_lock = threading.Lock()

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
    def span(name: str, conversation_id: str | None = None) -> Iterator[trace.Span]:
        with (
            correlate(conversation_id=conversation_id),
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

    def card(reply: Reply) -> dict[str, Any]:
        return card_for_reply(reply, deps.phoenix_url).model_dump(mode="json")

    def went_wrong() -> JSONResponse:
        reply = Reply(CardType.SOMETHING_WENT_WRONG, Outcome.CLARIFY, WRONG_TEXT)
        return JSONResponse(card(reply), status_code=503)

    @app.post("/v1/conversations", status_code=201)
    def start_conversation(body: StartConversation) -> dict[str, str]:
        if deps.directory.get(body.employee_id) is None:
            raise HTTPException(404, "no such employee")
        conversation_id = deps.new_id()
        with span("start", conversation_id):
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

    @app.get("/v1/conversations/{conversation_id}/requests/{request_number}")
    def view_request(conversation_id: str, request_number: str) -> dict[str, Any]:
        employee_of(conversation_id)
        with span("request", conversation_id):
            try:
                detail = deps.tools.call(
                    "get_my_request",
                    {"conversation_id": conversation_id, "request_number": request_number},
                    sensitive=True,  # the type isn't known until it returns
                )
            except ToolCallError as exc:
                raise HTTPException(
                    _STATUS_FOR_CODE.get(exc.code, 503), "request not found"
                ) from exc
            built: Card = card_for_request(
                detail,
                deps.decision.state(request_number).next_steps,
                deps.phoenix_url,
                review_within=deps.review_within,
                item_names=deps.item_names,
            )
        return built.model_dump(mode="json")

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

    @app.post("/v1/reviewer-sessions/{session_id}/requests/{request_number}/review")
    def review(session_id: str, request_number: str, body: ReviewIn) -> dict[str, Any]:
        with sessions_lock:
            reviewer_id = reviewer_sessions.get(session_id)
        if reviewer_id is None:
            raise HTTPException(404, "no such reviewer session")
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
