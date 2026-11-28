"""The system-of-record and policy tools (brief section 4.4), scoped by conversation or request.

Rules every tool follows:

- **Scope.** Conversation tools take a ``conversation_id`` and resolve its employee from the
  binding; request tools take a ``request_number`` and use the request's employee. No tool
  takes an employee ID. Another employee's request or asset gets the same ``not_found``
  answer as one that doesn't exist, so nothing can be probed.
- **Roles.** Read tools need ``Tools.Read``; write tools need ``Decisions.Write``. A token
  without the role gets a ``forbidden`` tool error and no data.
- **Records.** Read tools use a read-only view (``mode=ro`` on SQLite); write tools can
  change requests only (brief section 4.6, layer 4).
- **Errors** are tool errors whose text starts with a code in brackets: ``[not_found]``,
  ``[unknown_conversation]``, ``[forbidden]``, ``[invalid_argument]`` or ``[conflict]``. A
  crash shows only the SDK's generic "Error executing tool", never a stack trace.
- **Tracing.** The SDK's server span (joined to the caller's trace through ``_meta``) gets
  OpenInference tool attributes, and a ``records.read`` or ``records.write`` child span wraps
  the record access. Arguments and results are recorded as content unless the caller marks
  the call sensitive (``_meta["kestrel/sensitive"]``) or the request is a sensitive one.

This module deliberately has no ``from __future__ import annotations``: the SDK reads the
tool signatures at runtime to build their schemas.
"""

import json
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Literal, TypeVar, cast

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase
from mcp_types import ToolAnnotations
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict
from pydantic import ValidationError as PydanticValidationError

from kestrel.domain.models import (
    Asset,
    Delivery,
    Employee,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.policy_engine import (
    Evaluation,
    RequestSignals,
    entitlement_summary,
    evaluate,
    visibility_class,
)
from kestrel.domain.requests import (
    DecisionRecord,
    LineDecision,
    NewRequest,
    RequestKind,
    RequestRecord,
    RequestStatus,
    UnknownRequestError,
    review_outcome,
    status_for,
)
from kestrel.mcp_server.auth import READ_ROLE, REVIEW_ROLE, WRITE_ROLE
from kestrel.mcp_server.schemas import (
    AssetTag,
    AssetView,
    Clause,
    ConversationId,
    DecisionOutcome,
    DecisionView,
    EmployeeProfile,
    EntitlementRow,
    EntitlementView,
    EquipmentList,
    FaultView,
    IdempotencyKey,
    LineCheck,
    LineIndex,
    LineInput,
    LineOutcome,
    LineView,
    PassageView,
    PolicyCheck,
    PolicyQuery,
    PolicySearchResult,
    Queue,
    RequestContext,
    RequestDetail,
    RequestList,
    RequestNumber,
    RequestRecordView,
    RequestSummary,
    ReviewAction,
    ReviewNote,
    RuleCheckView,
    Summary,
    WorkNoteView,
)
from kestrel.ports.clock import Clock
from kestrel.ports.records import EntitlementCatalog, ReadRecords, RecordAccess, WriteRecords
from kestrel.ports.retrieval import PolicyRetriever
from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, content_allowed, sensitive_content
from kestrel.telemetry.setup import correlate

READ_TOOLS = (
    "get_my_profile",
    "get_my_entitlements",
    "list_my_equipment",
    "list_my_requests",
    "get_my_request",
    "search_policy",
    "get_request_context",
    "check_policy",
)
WRITE_TOOLS = (
    "create_equipment_request",
    "create_diagnostic_ticket",
    "create_ticket_for_request",
    "mark_checking_policy",
    "record_decision",
    "add_work_note",
    "assign_request",
    "record_review",
)
TOOL_NAMES = READ_TOOLS + WRITE_TOOLS
# The role each tool needs. record_review is a person's action: the token's subject is the
# reviewer, so the agent's own tokens (Decisions.Write) can't sign anything off.
TOOL_ROLES: dict[str, str] = {
    **dict.fromkeys(READ_TOOLS, READ_ROLE),
    **dict.fromkeys(WRITE_TOOLS, WRITE_ROLE),
    "record_review": REVIEW_ROLE,
}
SENSITIVE_META_KEY = "kestrel/sensitive"

_tracer = trace.get_tracer(__name__)
_T = TypeVar("_T")


@dataclass(frozen=True)
class ToolDeps:
    """What the tools need, wired by the factory.

    Attributes:
        records: Opens read-only and request-writing views per call.
        retriever: Policy search; it builds the access filter from the HR record itself.
        entitlements: The structured entitlement data.
        clock: "Today", for warranty checks.
        profiles: Retrieval profile names ``search_policy`` accepts.
        signoff_required: Denials wait for human sign-off (brief section 4.5).
    """

    records: RecordAccess
    retriever: PolicyRetriever
    entitlements: EntitlementCatalog
    clock: Clock
    profiles: tuple[str, ...]
    signoff_required: bool = True


class _CallState:
    """Per-call state the work function can update."""

    def __init__(self) -> None:
        self.redact = False


class CodedToolError(ToolError):
    """A tool error whose text starts with ``[code]``; the code also goes on the span."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code


def _error(code: str, message: str) -> CodedToolError:
    return CodedToolError(code, message)


@dataclass
class KestrelTools:
    """The tool functions. Each public method is one MCP tool."""

    deps: ToolDeps

    # --- conversation-scoped reads ---------------------------------------------------------

    def get_my_profile(self, conversation_id: ConversationId, ctx: Context) -> EmployeeProfile:
        """The conversation's employee: name, title, role bundle, office and status.

        Also work arrangement and employment type. Use it to personalise answers; it never
        contains IDs.
        """
        return self._read(
            ctx,
            "get_my_profile",
            {"conversation_id": conversation_id},
            lambda r, _s: self._profile(self._employee_of(r, conversation_id)),
            conversation_id=conversation_id,
        )

    def get_my_entitlements(self, conversation_id: ConversationId, ctx: Context) -> EntitlementView:
        """What the employee's role bundle allows, per category, and how much they hold.

        Counts include items at home, and the laptop row has the next refresh date.
        """

        def work(r: ReadRecords, _s: _CallState) -> EntitlementView:
            employee = self._employee_of(r, conversation_id)
            return self._entitlements(employee, r.inventory.assets_of(employee.employee_id))

        return self._read(
            ctx,
            "get_my_entitlements",
            {"conversation_id": conversation_id},
            work,
            conversation_id=conversation_id,
        )

    def list_my_equipment(self, conversation_id: ConversationId, ctx: Context) -> EquipmentList:
        """Every asset assigned to the conversation's employee.

        Each has its model, state, location, purchase date, warranty and fault history.
        """

        def work(r: ReadRecords, _s: _CallState) -> EquipmentList:
            employee = self._employee_of(r, conversation_id)
            return EquipmentList(
                assets=[self._asset(a) for a in r.inventory.assets_of(employee.employee_id)]
            )

        return self._read(
            ctx,
            "list_my_equipment",
            {"conversation_id": conversation_id},
            work,
            conversation_id=conversation_id,
        )

    def list_my_requests(self, conversation_id: ConversationId, ctx: Context) -> RequestList:
        """The employee's requests and diagnostic tickets, newest first, with their status.

        Use it for "what's happening with my request".
        """

        def work(r: ReadRecords, _s: _CallState) -> RequestList:
            employee = self._employee_of(r, conversation_id)
            mine = r.requests.list_for_employee(employee.employee_id)
            return RequestList(requests=[self._summary(rec) for rec in mine])

        return self._read(
            ctx,
            "list_my_requests",
            {"conversation_id": conversation_id},
            work,
            conversation_id=conversation_id,
        )

    def get_my_request(
        self, conversation_id: ConversationId, request_number: RequestNumber, ctx: Context
    ) -> RequestDetail:
        """One of the employee's own requests in full.

        Items, delivery, status and the decision with its cited clauses. Someone else's
        request is reported as not found.
        """

        def work(r: ReadRecords, state: _CallState) -> RequestDetail:
            employee = self._employee_of(r, conversation_id)
            record = r.requests.get(request_number)
            if record is None or record.employee_id != employee.employee_id:
                raise _error("not_found", f"No request {request_number} for this conversation.")
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            return RequestDetail(**self._detail_fields(record))

        return self._read(
            ctx,
            "get_my_request",
            {"conversation_id": conversation_id, "request_number": request_number},
            work,
            conversation_id=conversation_id,
            request_number=request_number,
        )

    def search_policy(
        self,
        conversation_id: ConversationId,
        query: PolicyQuery,
        profile: str,
        ctx: Context,
    ) -> PolicySearchResult:
        """Search the IT Equipment Standard for passages the employee may see.

        ``supported`` is false when nothing scores high enough to answer from: then say the
        policy doesn't cover it rather than answering. Profiles: ``policy_all`` (the whole
        standard), ``policy_for_role`` (their bundle's sections) and ``catalog``.
        """

        def work(r: ReadRecords, _s: _CallState) -> PolicySearchResult:
            employee = self._employee_of(r, conversation_id)
            found = self.deps.retriever.retrieve(query, employee.employee_id, profile)
            return PolicySearchResult(
                supported=found.supported,
                reason=found.reason,
                access_class=found.access_class,
                passages=[
                    PassageView(
                        rank=i,
                        section_code=c.chunk.section_code,
                        section_title=c.chunk.metadata.get("section_title", ""),
                        document_title=c.chunk.metadata.get("title", ""),
                        text=c.chunk.text,
                        rerank_score=c.rerank_score,
                    )
                    for i, c in enumerate(found.passages, start=1)
                ],
            )

        return self._read(
            ctx,
            "search_policy",
            {"conversation_id": conversation_id, "query": query, "profile": profile},
            work,
            conversation_id=conversation_id,
        )

    # --- request-scoped read ---------------------------------------------------------------

    def get_request_context(self, request_number: RequestNumber, ctx: Context) -> RequestContext:
        """For a decision run: the request with its work notes, and its requester's records.

        The requester's profile, entitlements and equipment come from the request record.
        """

        def work(r: ReadRecords, state: _CallState) -> RequestContext:
            record = self._request(r.requests.get(request_number), request_number)
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            employee = r.directory.get(record.employee_id)
            if employee is None:
                raise _error("not_found", f"No employee record for request {request_number}.")
            assets = r.inventory.assets_of(employee.employee_id)
            return RequestContext(
                request=self._record_view(record),
                employee=self._profile(employee),
                entitlements=self._entitlements(employee, assets),
                equipment=[self._asset(a) for a in assets],
            )

        return self._read(
            ctx,
            "get_request_context",
            {"request_number": request_number},
            work,
            request_number=request_number,
        )

    def check_policy(self, request_number: RequestNumber, ctx: Context) -> PolicyCheck:
        """For a decision run: the deterministic policy engine's evaluation of the request.

        It runs here, on the requester's full records (serial numbers, end dates and so on),
        and changes nothing. The policy gate is applied by the caller.
        """

        def work(r: ReadRecords, state: _CallState) -> PolicyCheck:
            record = self._request(r.requests.get(request_number), request_number)
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            if record.request is None:
                raise _error("invalid_argument", f"Request {request_number} has no items.")
            employee = r.directory.get(record.employee_id)
            if employee is None:
                raise _error("not_found", f"No employee record for request {request_number}.")
            evaluation = evaluate(
                record.request,
                employee,
                r.inventory.assets_of(employee.employee_id),
                self.deps.entitlements.entitlements(),
                self.deps.clock.now().date(),
                RequestSignals(still_vague=record.request_type is RequestType.VAGUE),
            )
            return policy_check_view(evaluation)

        return self._read(
            ctx,
            "check_policy",
            {"request_number": request_number},
            work,
            request_number=request_number,
        )

    # --- writes ----------------------------------------------------------------------------

    def create_equipment_request(
        self,
        conversation_id: ConversationId,
        summary: Summary,
        idempotency_key: IdempotencyKey,
        request_type: RequestType,
        lines: list[LineInput],
        delivery: Delivery,
        ctx: Context,
        justification: str | None = None,
    ) -> RequestSummary:
        """Open an equipment request for the conversation's employee, in "received" status.

        Retrying with the same idempotency key returns the same request.
        """

        def work(w: WriteRecords, state: _CallState) -> RequestSummary:
            state.redact = state.redact or request_type is RequestType.SENSITIVE
            employee = self._employee_of(w, conversation_id)
            try:
                request = EquipmentRequest(
                    employee_id=employee.employee_id,
                    lines=tuple(
                        RequestLine(
                            item_id=line.item_id,
                            quantity=line.quantity,
                            replacement=line.replacement,
                            description=line.description,
                            replaces_asset_tag=line.replaces_asset_tag,
                        )
                        for line in lines
                    ),
                    delivery=delivery,
                    justification=justification,
                )
            except ValueError as exc:
                raise _error("invalid_argument", str(exc)) from exc
            record = w.ticketing.create(
                NewRequest(
                    employee_id=employee.employee_id,
                    conversation_id=conversation_id,
                    summary=summary,
                    idempotency_key=idempotency_key,
                    request_type=request_type,
                    request=request,
                )
            )
            return self._summary(self._own(record, employee, conversation_id))

        return self._write(
            ctx,
            "create_equipment_request",
            {
                "conversation_id": conversation_id,
                "summary": summary,
                "idempotency_key": idempotency_key,
                "request_type": request_type.value,
                "lines": [line.model_dump() for line in lines],
                "delivery": delivery.value,
                "justification": justification,
            },
            work,
            conversation_id=conversation_id,
        )

    def create_diagnostic_ticket(
        self,
        conversation_id: ConversationId,
        asset_tag: AssetTag,
        summary: Summary,
        idempotency_key: IdempotencyKey,
        ctx: Context,
    ) -> RequestSummary:
        """Open a diagnostic ticket for a suspected fault on one of the employee's assets.

        Someone else's asset is reported as not found.
        """

        def work(w: WriteRecords, _s: _CallState) -> RequestSummary:
            employee = self._employee_of(w, conversation_id)
            asset = w.inventory.get(asset_tag)
            if asset is None or asset.assigned_to != employee.employee_id:
                raise _error("not_found", f"No asset {asset_tag} for this conversation.")
            record = w.ticketing.create(
                NewRequest(
                    employee_id=employee.employee_id,
                    conversation_id=conversation_id,
                    summary=summary,
                    idempotency_key=idempotency_key,
                    request_type=RequestType.FAULT_REPORT,
                    request=None,
                    kind=RequestKind.DIAGNOSTIC,
                    asset_tag=asset_tag,
                )
            )
            return self._summary(self._own(record, employee, conversation_id))

        return self._write(
            ctx,
            "create_diagnostic_ticket",
            {
                "conversation_id": conversation_id,
                "asset_tag": asset_tag,
                "summary": summary,
                "idempotency_key": idempotency_key,
            },
            work,
            conversation_id=conversation_id,
        )

    def create_ticket_for_request(
        self,
        conversation_id: ConversationId,
        request_number: RequestNumber,
        ctx: Context,
        line: LineIndex | None = None,
    ) -> RequestSummary:
        """Open a diagnostic ticket for the device behind one of the employee's requests.

        The device is the asset a request line replaces, or else the employee's own asset
        in that line's category. ``line`` picks the line; by default it's the first with
        a device. Opening it again returns the same ticket. Someone else's request is
        reported as not found.
        """

        def work(w: WriteRecords, state: _CallState) -> RequestSummary:
            employee = self._employee_of(w, conversation_id)
            record = w.ticketing.get(request_number)
            if record is None or record.employee_id != employee.employee_id:
                raise _error("not_found", f"No request {request_number} for this conversation.")
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            lines = record.request.lines if record.request is not None else ()
            if line is not None and line >= len(lines):
                raise _error("invalid_argument", f"Request {request_number} has no line {line}.")
            held = sorted(
                (a for a in w.inventory.assets_of(employee.employee_id) if a.is_held),
                key=lambda a: a.asset_tag,
            )
            chosen = [lines[line]] if line is not None else list(lines)
            asset = next((a for x in chosen if (a := self._device_for(x, held))), None)
            if asset is None:
                raise _error(
                    "invalid_argument", f"Request {request_number} has no device of yours to check."
                )
            ticket = w.ticketing.create(
                NewRequest(
                    employee_id=employee.employee_id,
                    conversation_id=conversation_id,
                    summary=f"Diagnostic for {request_number}: {asset.model}"[:200],
                    idempotency_key=f"diagnostic:{request_number}:{asset.asset_tag}",
                    request_type=RequestType.FAULT_REPORT,
                    request=None,
                    kind=RequestKind.DIAGNOSTIC,
                    asset_tag=asset.asset_tag,
                )
            )
            if ticket.employee_id != employee.employee_id:
                raise _error("conflict", "That ticket key is already used by another request.")
            return self._summary(ticket)

        return self._write(
            ctx,
            "create_ticket_for_request",
            {"conversation_id": conversation_id, "request_number": request_number, "line": line},
            work,
            conversation_id=conversation_id,
            request_number=request_number,
        )

    def mark_checking_policy(self, request_number: RequestNumber, ctx: Context) -> RequestSummary:
        """Move a received request to "checking policy" when a decision run picks it up.

        Doing it again is a no-op; a decided request can't move back.
        """

        def work(w: WriteRecords, _s: _CallState) -> RequestSummary:
            record = self._request(w.ticketing.get(request_number), request_number)
            if record.status is RequestStatus.RECEIVED:
                record = w.ticketing.set_status(request_number, RequestStatus.CHECKING_POLICY)
            elif record.status is not RequestStatus.CHECKING_POLICY:
                raise _error("conflict", f"Request {request_number} is already decided.")
            return self._summary(record)

        return self._write(
            ctx,
            "mark_checking_policy",
            {"request_number": request_number},
            work,
            request_number=request_number,
        )

    def record_decision(
        self,
        request_number: RequestNumber,
        outcome: DecisionOutcome,
        clauses: list[Clause],
        reasons: list[EscalationReason],
        pipeline: str,
        strategy: str,
        explanation: str,
        ctx: Context,
        lines: list[LineOutcome] | None = None,
    ) -> RequestDetail:
        """Write the policy gate's final decision back to the request.

        The status follows the outcome (a denial waits for sign-off while that is required).
        The trace ID is taken from this call's trace. Recording the same decision again is a
        no-op. ``lines`` gives each request line's own outcome, in order (a multi-item
        request's rows); when given, there is one per line.
        """
        rows = lines or []

        def work(w: WriteRecords, state: _CallState) -> RequestDetail:
            record = self._request(w.ticketing.get(request_number), request_number)
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            decided = Outcome(outcome)
            if decided is Outcome.ESCALATE and not reasons:
                raise _error("invalid_argument", "An escalation needs at least one reason.")
            if decided is not Outcome.ESCALATE and reasons:
                raise _error("invalid_argument", "Only an escalation has reasons.")
            line_count = len(record.request.lines) if record.request else 0
            if rows and len(rows) != line_count:
                raise _error(
                    "invalid_argument",
                    f"Give one line outcome per request line ({line_count}), not {len(rows)}.",
                )
            if record.decision is not None:
                same = (
                    record.decision.outcome is decided
                    and record.decision.clauses == tuple(clauses)
                    and record.decision.reasons == tuple(reasons)
                )
                if not same:
                    raise _error("conflict", f"Request {request_number} is already decided.")
                return RequestDetail(**self._detail_fields(record))
            context = trace.get_current_span().get_span_context()
            decision = DecisionRecord(
                outcome=decided,
                status=status_for(decided, signoff_required=self.deps.signoff_required),
                clauses=tuple(clauses),
                reasons=tuple(reasons),
                pipeline=pipeline,
                strategy=strategy,
                trace_id=format(context.trace_id, "032x") if context.is_valid else None,
                explanation=explanation,
                lines=tuple(
                    LineDecision(Outcome(row.outcome), tuple(row.clauses), tuple(row.reasons))
                    for row in rows
                ),
            )
            return RequestDetail(
                **self._detail_fields(w.ticketing.record_decision(request_number, decision))
            )

        return self._write(
            ctx,
            "record_decision",
            {
                "request_number": request_number,
                "outcome": outcome,
                "clauses": clauses,
                "reasons": [r.value for r in reasons],
                "pipeline": pipeline,
                "strategy": strategy,
                "explanation": explanation,
                "lines": [row.model_dump(mode="json") for row in rows],
            },
            work,
            request_number=request_number,
        )

    def add_work_note(
        self, request_number: RequestNumber, text: str, ctx: Context
    ) -> RequestSummary:
        """Append a work note to the request, signed with the calling token's subject."""

        def work(w: WriteRecords, state: _CallState) -> RequestSummary:
            record = self._request(w.ticketing.get(request_number), request_number)
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            token = get_access_token()
            author = token.subject if token and token.subject else "unknown"
            return self._summary(w.ticketing.add_work_note(request_number, author, text))

        return self._write(
            ctx,
            "add_work_note",
            {"request_number": request_number, "text": text},
            work,
            request_number=request_number,
        )

    def assign_request(
        self, request_number: RequestNumber, queue: Queue, ctx: Context
    ) -> RequestSummary:
        """Assign the request to a review queue (today only "IT Equipment Review")."""

        def work(w: WriteRecords, _s: _CallState) -> RequestSummary:
            self._request(w.ticketing.get(request_number), request_number)
            return self._summary(w.ticketing.assign(request_number, queue))

        return self._write(
            ctx,
            "assign_request",
            {"request_number": request_number, "queue": queue},
            work,
            request_number=request_number,
        )

    def record_review(
        self, request_number: RequestNumber, action: ReviewAction, note: ReviewNote, ctx: Context
    ) -> RequestDetail:
        """A reviewer signs off a denial, overturns it, or decides an escalation.

        The reviewer is this token's subject: an active reviewer who didn't make the
        request. Awaiting sign-off: ``sign_off`` (denied) or ``approve``. Escalated:
        ``approve`` or ``deny``. Repeating the same review is a no-op.
        """

        def work(w: WriteRecords, state: _CallState) -> RequestDetail:
            record = self._request(w.ticketing.get(request_number), request_number)
            state.redact = state.redact or record.request_type is RequestType.SENSITIVE
            token = get_access_token()
            reviewer_id = token.subject if token and token.subject else ""
            reviewer = w.directory.get(reviewer_id)
            if (
                reviewer is None
                or not reviewer.is_reviewer
                or not reviewer.is_active_on(self.deps.clock.now().date())
            ):
                raise _error("forbidden", "Only an active reviewer can review requests.")
            if reviewer.employee_id == record.employee_id:
                raise _error("forbidden", "A reviewer can't review their own request.")
            previous = record.decision
            if previous is not None and previous.pipeline == "review":
                if previous.strategy == action:
                    return RequestDetail(**self._detail_fields(record))
                raise _error("conflict", f"Request {request_number} was already reviewed.")
            try:
                outcome = review_outcome(record.status, action)
            except LookupError as exc:
                raise _error("conflict", str(exc)) from exc
            except ValueError as exc:
                raise _error("invalid_argument", str(exc)) from exc
            clauses = previous.clauses if previous is not None else ()
            context = trace.get_current_span().get_span_context()
            decision = DecisionRecord(
                outcome=outcome,
                status=RequestStatus.APPROVED
                if outcome is Outcome.APPROVE
                else RequestStatus.DENIED,
                clauses=clauses,
                reasons=(),
                pipeline="review",
                strategy=action,
                trace_id=format(context.trace_id, "032x") if context.is_valid else None,
                explanation=_review_explanation(action, clauses),
            )
            w.ticketing.add_work_note(request_number, reviewer.employee_id, f"{action}: {note}")
            return RequestDetail(
                **self._detail_fields(w.ticketing.record_decision(request_number, decision))
            )

        return self._run(
            ctx,
            "record_review",
            REVIEW_ROLE,
            {"request_number": request_number, "action": action, "note": note},
            work,
            self.deps.records.writing,
            request_number=request_number,
        )

    # --- the runner ------------------------------------------------------------------------

    def _read(
        self,
        ctx: Context,
        tool: str,
        arguments: Mapping[str, Any],
        work: Callable[[ReadRecords, _CallState], _T],
        **scope: str,
    ) -> _T:
        return self._run(ctx, tool, READ_ROLE, arguments, work, self.deps.records.reading, **scope)

    def _write(
        self,
        ctx: Context,
        tool: str,
        arguments: Mapping[str, Any],
        work: Callable[[WriteRecords, _CallState], _T],
        **scope: str,
    ) -> _T:
        return self._run(ctx, tool, WRITE_ROLE, arguments, work, self.deps.records.writing, **scope)

    def _run(
        self,
        ctx: Context,
        tool: str,
        role: str,
        arguments: Mapping[str, Any],
        work: Callable[[Any, _CallState], _T],
        open_view: Callable[[], Any],
        *,
        conversation_id: str | None = None,
        request_number: str | None = None,
    ) -> _T:
        span = trace.get_current_span()
        span.set_attribute("openinference.span.kind", "TOOL")
        span.set_attribute("tool.name", tool)
        if conversation_id:
            span.set_attribute("session.id", conversation_id)
        if request_number:
            span.set_attribute("kestrel.request_number", request_number)
        token = get_access_token()
        if token is not None and token.subject:
            span.set_attribute("kestrel.mcp.client", token.subject)
        state = _CallState()
        state.redact = _flagged_sensitive(ctx) or not content_allowed()
        try:
            if token is None or role not in token.scopes:
                raise _error("forbidden", f"This tool needs the {role} role.")
            redaction = sensitive_content() if state.redact else nullcontext()
            kind = "records.write" if role == WRITE_ROLE else "records.read"
            with (
                correlate(conversation_id=conversation_id, request_number=request_number),
                redaction,
                _tracer.start_as_current_span(kind) as records_span,
            ):
                records_span.set_attribute("kestrel.records.operation", tool)
                with open_view() as view:
                    result = work(view, state)
        except CodedToolError as exc:
            span.set_attribute("kestrel.mcp.error_code", exc.code)
            raise
        except UnknownRequestError as exc:
            span.set_attribute("kestrel.mcp.error_code", "not_found")
            raise _error("not_found", str(exc)) from exc
        except (ValueError, PydanticValidationError) as exc:
            span.set_attribute("kestrel.mcp.error_code", "invalid_argument")
            raise _error("invalid_argument", str(exc)) from exc
        finally:
            _record_content(span, arguments, state.redact)
        if not state.redact and isinstance(result, BaseModel):
            span.set_attribute("output.value", result.model_dump_json())
            span.set_attribute("output.mime_type", "application/json")
        return result

    # --- helpers ---------------------------------------------------------------------------

    def _employee_of(self, records: ReadRecords | WriteRecords, conversation_id: str) -> Employee:
        employee_id = records.conversations.employee_of(conversation_id)
        employee = records.directory.get(employee_id) if employee_id else None
        if employee is None:
            raise _error(
                "unknown_conversation",
                f"Conversation {conversation_id} is not bound to an employee.",
            )
        return employee

    @staticmethod
    def _request(record: RequestRecord | None, request_number: str) -> RequestRecord:
        if record is None:
            raise _error("not_found", f"No request {request_number}.")
        return record

    @staticmethod
    def _own(record: RequestRecord, employee: Employee, conversation_id: str) -> RequestRecord:
        """The idempotency key matched another employee's or conversation's request."""
        if record.employee_id != employee.employee_id or record.conversation_id != conversation_id:
            raise _error("conflict", "That idempotency key is already used by another request.")
        return record

    def _device_for(self, line: RequestLine, held: list[Asset]) -> Asset | None:
        """The employee's asset a request line is about: the one it replaces, or its category's."""
        if line.replaces_asset_tag:
            return next((a for a in held if a.asset_tag == line.replaces_asset_tag), None)
        item = self.deps.entitlements.entitlements().catalogue.get(line.item_id or "")
        if item is None:
            return None
        return next((a for a in held if a.category is item.category), None)

    def _profile(self, employee: Employee) -> EmployeeProfile:
        ent = self.deps.entitlements.entitlements()
        bundle = ent.bundles.get(employee.bundle_id or "")
        return EmployeeProfile(
            name=employee.name,
            title=employee.title,
            department=employee.department,
            office=employee.office,
            work_arrangement=employee.work_arrangement,
            employment_type=employee.employment_type,
            status=employee.status,
            bundle_id=employee.bundle_id,
            bundle_name=bundle.name if bundle else None,
            pending_bundle_id=employee.pending_bundle_id,
            visibility_class=visibility_class(employee, ent),
        )

    def _entitlements(self, employee: Employee, assets: list[Asset]) -> EntitlementView:
        ent = self.deps.entitlements.entitlements()
        bundle = ent.bundles.get(employee.bundle_id or "")
        return EntitlementView(
            bundle_id=employee.bundle_id,
            bundle_name=bundle.name if bundle else None,
            bundle_clause=bundle.clause if bundle else None,
            exception_threshold_usd=ent.exception_threshold_usd,
            lines=[
                EntitlementRow(
                    category=row.category,
                    items=sorted(row.items),
                    maximum=row.maximum,
                    held=row.held,
                    remaining=row.remaining,
                    at_home=row.at_home,
                    next_refresh=row.next_refresh,
                )
                for row in entitlement_summary(employee, assets, ent)
            ],
        )

    def _asset(self, asset: Asset) -> AssetView:
        return AssetView(
            asset_tag=asset.asset_tag,
            item_id=asset.item_id,
            category=asset.category,
            model=asset.model,
            state=asset.state,
            location=asset.location,
            purchase_date=asset.purchase_date,
            warranty_end=asset.warranty_end,
            under_warranty=asset.under_warranty_on(self.deps.clock.now().date()),
            faults=[
                FaultView(logged_on=f.logged_on, summary=f.summary, status=f.status)
                for f in asset.faults
            ],
        )

    @staticmethod
    def _summary(record: RequestRecord) -> RequestSummary:
        return RequestSummary(**_summary_fields(record))

    @staticmethod
    def _detail_fields(record: RequestRecord) -> dict[str, Any]:
        request = record.request
        decision = record.decision
        return {
            **_summary_fields(record),
            "lines": [
                LineView(
                    item_id=line.item_id,
                    quantity=line.quantity,
                    replacement=line.replacement,
                    description=line.description,
                    replaces_asset_tag=line.replaces_asset_tag,
                )
                for line in (request.lines if request else ())
            ],
            "delivery": request.delivery if request else None,
            "justification": request.justification if request else None,
            "asset_tag": record.asset_tag,
            "decision": None
            if decision is None
            else DecisionView(
                outcome=decision.outcome.value,
                status=decision.status,
                clauses=list(decision.clauses),
                reasons=list(decision.reasons),
                pipeline=decision.pipeline,
                strategy=decision.strategy,
                trace_id=decision.trace_id,
                explanation=decision.explanation,
                lines=[
                    LineOutcome.model_validate(
                        {
                            "outcome": row.outcome.value,
                            "clauses": list(row.clauses),
                            "reasons": list(row.reasons),
                        }
                    )
                    for row in decision.lines
                ],
            ),
        }

    def _record_view(self, record: RequestRecord) -> RequestRecordView:
        return RequestRecordView(
            **self._detail_fields(record),
            work_notes=[
                WorkNoteView(at=n.at, author=n.author, text=n.text) for n in record.work_notes
            ],
        )


def _summary_fields(record: RequestRecord) -> dict[str, Any]:
    return {
        "request_number": record.request_number,
        "summary": record.summary,
        "kind": record.kind,
        "request_type": record.request_type,
        "status": record.status,
        "created_at": record.created_at,
        "decided_at": record.decided_at,
        "assigned_to": record.assigned_to,
    }


def _flagged_sensitive(ctx: Context) -> bool:
    try:
        meta = ctx.request_context.meta
    except (AttributeError, ValueError, LookupError):
        return False
    return bool(meta and isinstance(meta, Mapping) and meta.get(SENSITIVE_META_KEY) is True)


def _record_content(span: trace.Span, arguments: Mapping[str, Any], redact: bool) -> None:
    if redact:
        span.set_attribute(REDACTED_ATTRIBUTE, True)
        return
    span.set_attribute("input.value", json.dumps(arguments, sort_keys=True, default=str))
    span.set_attribute("input.mime_type", "application/json")


def _review_explanation(action: str, clauses: tuple[str, ...]) -> str:
    cited = ", ".join(clauses)
    if action == "sign_off":
        return f"A reviewer confirmed this can't be approved under {cited}."
    if action == "approve":
        return "A reviewer approved this request."
    return (
        f"A reviewer declined this request under {cited}."
        if cited
        else "A reviewer declined this request."
    )


def policy_check_view(evaluation: Evaluation) -> PolicyCheck:
    """The engine's evaluation as ``check_policy`` returns it: lossless for the gate."""
    return PolicyCheck(
        outcome=evaluation.outcome,
        reasons=list(evaluation.reasons),
        clauses=list(evaluation.clauses),
        next_steps=list(evaluation.next_steps),
        total_cost_usd=evaluation.total_cost_usd,
        cost_tier=evaluation.cost_tier,
        lines=[
            LineCheck(
                item_id=le.line.item_id,
                quantity=le.line.quantity,
                replacement=le.line.replacement,
                description=le.line.description,
                replaces_asset_tag=le.line.replaces_asset_tag,
                in_catalogue=le.item is not None,
                outcome=le.outcome,
                clauses=list(le.clauses),
                reasons=list(le.reasons),
                detail=le.detail,
                held=le.held,
                maximum=le.maximum,
            )
            for le in evaluation.lines
        ],
        checks=[
            RuleCheckView(
                rule=c.rule,
                outcome=c.outcome,
                clauses=list(c.clauses),
                detail=c.detail,
                reason=c.reason,
                next_step=c.next_step,
            )
            for c in evaluation.checks
        ],
    )


def build_tools(deps: ToolDeps) -> list[Tool]:
    """Every tool, with strict argument schemas and read-only hints."""
    tools = KestrelTools(deps)
    functions: dict[str, Callable[..., Any]] = {name: getattr(tools, name) for name in TOOL_NAMES}
    functions["search_policy"] = _search_policy(tools, deps.profiles)
    built = []
    for name in TOOL_NAMES:
        read_only = name in READ_TOOLS
        tool = Tool.from_function(
            functions[name],
            name=name,
            annotations=ToolAnnotations(
                read_only_hint=read_only,
                destructive_hint=False,
                idempotent_hint=name != "add_work_note",
                open_world_hint=False,
            ),
            structured_output=True,
        )
        built.append(_strict(tool))
    return built


def _search_policy(tools: KestrelTools, profiles: tuple[str, ...]) -> Callable[..., Any]:
    """``search_policy`` with this deployment's profile names as an enum in its schema."""

    def search_policy(
        conversation_id: ConversationId, query: PolicyQuery, profile: str, ctx: Context
    ) -> PolicySearchResult:
        return tools.search_policy(conversation_id, query, profile, ctx)

    search_policy.__doc__ = KestrelTools.search_policy.__doc__
    search_policy.__annotations__["profile"] = Literal[profiles]
    return search_policy


def _strict(tool: Tool) -> Tool:
    """Forbid arguments the tool doesn't declare (the SDK's default ignores them)."""
    base = tool.fn_metadata.arg_model
    config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    strict = cast("type[ArgModelBase]", type(base.__name__, (base,), {"model_config": config}))
    tool.fn_metadata.arg_model = strict
    tool.parameters = strict.model_json_schema(by_alias=True)
    return tool
