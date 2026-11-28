"""Request records: what the ticketing system stores about each request (brief section 4.4).

A request record carries the decision, the cited clauses, the strategy and pipeline that
produced it, and the trace ID, so every decision can be found in the trace store (ADR 0037).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from kestrel.domain.models import EquipmentRequest, EscalationReason, Outcome, RequestType


class RequestStatus(StrEnum):
    """Where a request is. The employee sees it on "My requests" and in status checks."""

    RECEIVED = "received"
    CHECKING_POLICY = "checking_policy"
    APPROVED = "approved"
    AWAITING_SIGNOFF = "awaiting_signoff"
    DENIED = "denied"
    ESCALATED = "escalated"
    CLOSED = "closed"


class RequestKind(StrEnum):
    """An equipment request, or a diagnostic ticket for a suspected fault."""

    EQUIPMENT = "equipment"
    DIAGNOSTIC = "diagnostic"


class UnknownRequestError(LookupError):
    """No request has this number."""


class RequestStateError(RuntimeError):
    """The request is no longer in a state this write may change."""


@dataclass(frozen=True)
class ReviewFlag:
    """A request flagged for a human reviewer.

    Attributes:
        reason: Why, in plain words.
        at: When it was flagged.
        by: ``agent`` when the model called the tool, ``code`` when the gate required it.
    """

    reason: str
    at: datetime
    by: str


@dataclass(frozen=True)
class Step:
    """One step of a decision run, as "Show steps" lists it.

    Attributes:
        kind: ``tool``, ``reflection`` or ``gate``.
        thought: The model's short "Thought:" line. Never a prompt or a thinking block.
        action: The tool called, or what was checked.
        arguments: The tool's arguments.
        observation: What came back, as plain text.
        by: ``agent``, or ``code`` for a step the code took itself.
    """

    kind: str
    thought: str = ""
    action: str = ""
    arguments: Mapping[str, object] = field(default_factory=dict)
    observation: str = ""
    by: str = "agent"


@dataclass(frozen=True)
class NewRequest:
    """What the caller supplies to open a request.

    Attributes:
        employee_id: Whose request it is (resolved by the backend, never by the model).
        conversation_id: The conversation it came from.
        summary: One line for lists, e.g. "Second monitor".
        idempotency_key: Retried submits with the same key return the same request.
        request_type: The routed request type.
        request: The structured request, or None for a diagnostic ticket.
        kind: Equipment request or diagnostic ticket.
        asset_tag: The asset a diagnostic ticket is about.
        request_text: What the employee wrote, once it has passed the guard.
        private: A sensitive case: no free text is stored anywhere on it.

    Raises:
        ValueError: If a private request carries free text.
    """

    employee_id: str
    conversation_id: str
    summary: str
    idempotency_key: str
    request_type: RequestType
    request: EquipmentRequest | None
    kind: RequestKind = RequestKind.EQUIPMENT
    asset_tag: str | None = None
    request_text: str | None = None
    private: bool = False

    def __post_init__(self) -> None:
        if not self.private:
            return
        request = self.request
        free_text = self.request_text is not None or (
            request is not None
            and (
                request.justification is not None or any(line.description for line in request.lines)
            )
        )
        if free_text:
            raise ValueError("a private request stores no free text")


@dataclass(frozen=True)
class LineDecision:
    """The outcome for one line of a request (a row of the Multi-item outcome card).

    Row ``i`` is the request's line ``i``; the request's own lines say what the item is.

    Attributes:
        outcome: Approve, deny or escalate.
        clauses: Clauses behind the line's outcome.
        reasons: Escalation reasons, if the line escalates.
    """

    outcome: Outcome
    clauses: tuple[str, ...]
    reasons: tuple[EscalationReason, ...] = ()


@dataclass(frozen=True)
class DecisionRecord:
    """The decision written back to a request.

    Attributes:
        outcome: Approve, deny or escalate.
        status: The status the request moves to (see :func:`status_for`).
        clauses: Cited section IDs.
        reasons: Escalation reasons, empty unless escalated.
        pipeline: The pipeline that proposed the decision, e.g. ``"rules_first"``.
        strategy: The routing strategy, e.g. ``"rules-first"``.
        trace_id: The OpenTelemetry trace ID (32 hex characters), if traced.
        explanation: Plain-text explanation shown to the employee.
        lines: One row per request line, in order. Empty when the pipeline decided the
            request as a whole, and for decisions stored before rows existed.
    """

    outcome: Outcome
    status: RequestStatus
    clauses: tuple[str, ...]
    reasons: tuple[EscalationReason, ...]
    pipeline: str
    strategy: str
    trace_id: str | None
    explanation: str
    lines: tuple[LineDecision, ...] = ()


@dataclass(frozen=True)
class WorkNote:
    """A note on a request, by the system or a reviewer."""

    at: datetime
    author: str
    text: str


@dataclass(frozen=True)
class RequestRecord:
    """One request as the ticketing system holds it. Adapters return immutable snapshots."""

    request_number: str
    employee_id: str
    conversation_id: str
    kind: RequestKind
    request_type: RequestType
    summary: str
    idempotency_key: str
    created_at: datetime
    status: RequestStatus
    request: EquipmentRequest | None
    asset_tag: str | None = None
    decision: DecisionRecord | None = None
    decided_at: datetime | None = None
    assigned_to: str | None = None
    work_notes: tuple[WorkNote, ...] = ()
    request_text: str | None = None
    private: bool = False
    flag: ReviewFlag | None = None
    steps: tuple[Step, ...] = ()
    run_started_at: datetime | None = None
    run_finished_at: datetime | None = None

    @classmethod
    def open(cls, new: NewRequest, request_number: str, at: datetime) -> RequestRecord:
        """A freshly received request."""
        return cls(
            request_number=request_number,
            employee_id=new.employee_id,
            conversation_id=new.conversation_id,
            kind=new.kind,
            request_type=new.request_type,
            summary=new.summary,
            idempotency_key=new.idempotency_key,
            created_at=at,
            status=RequestStatus.RECEIVED,
            request=new.request,
            asset_tag=new.asset_tag,
            request_text=new.request_text,
            private=new.private,
        )

    def decided(self, decision: DecisionRecord, at: datetime) -> RequestRecord:
        """This record with the decision written back."""
        return replace(self, decision=decision, decided_at=at, status=decision.status)

    def noted(self, note: WorkNote) -> RequestRecord:
        """This record with one more work note."""
        return replace(self, work_notes=(*self.work_notes, note))


def format_request_number(sequence: int) -> str:
    """``REQ-000001`` for sequence 1.

    Raises:
        ValueError: If ``sequence`` is not positive.
    """
    if sequence < 1:
        raise ValueError(f"request sequence must be positive, got {sequence}")
    return f"REQ-{sequence:06d}"


def status_for(outcome: Outcome, *, signoff_required: bool) -> RequestStatus:
    """The status a decision moves a request to.

    Raises:
        ValueError: For ANSWER and CLARIFY, which are not decisions.
    """
    if outcome is Outcome.APPROVE:
        return RequestStatus.APPROVED
    if outcome is Outcome.DENY:
        return RequestStatus.AWAITING_SIGNOFF if signoff_required else RequestStatus.DENIED
    if outcome is Outcome.ESCALATE:
        return RequestStatus.ESCALATED
    raise ValueError(f"{outcome} is not a decision")


REVIEW_ACTIONS = ("sign_off", "approve", "deny")


def review_outcome(status: RequestStatus, action: str) -> Outcome:
    """The outcome a reviewer's action gives a request in ``status``.

    - Awaiting sign-off: ``sign_off`` confirms the denial; ``approve`` overturns it.
    - Escalated: ``approve`` or ``deny``.

    Raises:
        ValueError: For an action that doesn't apply to the status (``sign_off`` on an
            escalation), or an unknown action.
        LookupError: For a status a reviewer can't act on.
    """
    if action not in REVIEW_ACTIONS:
        raise ValueError(f"unknown review action {action!r}")
    if status is RequestStatus.AWAITING_SIGNOFF:
        return Outcome.DENY if action in ("sign_off", "deny") else Outcome.APPROVE
    if status is RequestStatus.ESCALATED:
        if action == "sign_off":
            raise ValueError("an escalation is decided (approve or deny), not signed off")
        return Outcome.APPROVE if action == "approve" else Outcome.DENY
    raise LookupError(f"a request that is {status.value} is not waiting for a reviewer")


_FINAL = {RequestStatus.APPROVED: Outcome.APPROVE, RequestStatus.DENIED: Outcome.DENY}


def row_outcomes(decision: DecisionRecord, status: RequestStatus) -> tuple[Outcome, ...]:
    """Each row's outcome now that the request is in ``status``.

    Before any review the rows stand, and confirming a denial (awaiting sign-off, then
    denied) keeps them. A reviewer acts on the whole request, so any other reviewer
    decision applies to every row: no row contradicts the request's final status.
    """
    rows = tuple(row.outcome for row in decision.lines)
    confirmed = decision.status is RequestStatus.AWAITING_SIGNOFF and status is RequestStatus.DENIED
    if status is decision.status or confirmed or status not in _FINAL:
        return rows
    return tuple(_FINAL[status] for _ in rows)
