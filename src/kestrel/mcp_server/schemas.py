"""Typed, strict tool inputs and outputs (brief section 4.4): every object forbids extra keys.

The MCP SDK derives each tool's JSON schemas from these models, so ``additionalProperties``
is ``false`` everywhere and the client sees exact types. No model has an employee ID: the
server resolves the employee from the conversation or the request, never from the caller.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from kestrel.domain.entitlements import ItemCategory
from kestrel.domain.models import (
    AssetLocation,
    AssetState,
    Delivery,
    EmployeeStatus,
    EmploymentType,
    EscalationReason,
    FaultStatus,
    Office,
    Outcome,
    RequestType,
    WorkArrangement,
)
from kestrel.domain.requests import RequestKind, RequestStatus

ConversationId = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="The conversation this call is for. The server resolves its employee.",
    ),
]
RequestNumber = Annotated[
    str, Field(pattern=r"^REQ-\d{6}$", description="A request number, e.g. REQ-000001.")
]
AssetTag = Annotated[
    str, Field(pattern=r"^[A-Z]{2,4}-\d{1,8}$", description="An asset tag, e.g. KA-0001.")
]
IdempotencyKey = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        description="Retrying with the same key returns the same request instead of a new one.",
    ),
]
Summary = Annotated[str, Field(min_length=1, max_length=200, description="One line for lists.")]
LineIndex = Annotated[
    int, Field(ge=0, le=19, description="A request line, by its position (0 is the first).")
]
Clause = Annotated[str, Field(pattern=r"^[A-Z]{2,4}-\d+(\.\d+)*$", description="e.g. EQ-3.1")]
PolicyQuery = Annotated[
    str, Field(min_length=1, max_length=500, description="The employee's question, verbatim.")
]
Queue = Literal["IT Equipment Review"]
DecisionOutcome = Literal["approve", "deny", "escalate"]
ReviewAction = Literal["sign_off", "approve", "deny"]
ReviewNote = Annotated[str, Field(min_length=1, max_length=500)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- inputs --------------------------------------------------------------------------------


class LineInput(_Strict):
    """One item in a new request."""

    item_id: str | None = Field(
        max_length=40, description="Catalogue ID, or null for something not in the catalogue."
    )
    quantity: int = Field(default=1, ge=1, le=10)
    replacement: bool = Field(default=False, description="Replaces an item they already hold.")
    description: str = Field(
        default="", max_length=500, description="Required when item_id is null."
    )
    replaces_asset_tag: str | None = Field(default=None, pattern=r"^[A-Z]{2,4}-\d{1,8}$")


class LineOutcome(_Strict):
    """One request line's outcome (row i is the request's line i)."""

    outcome: DecisionOutcome
    clauses: list[Clause] = Field(max_length=20)
    reasons: list[EscalationReason] = Field(default_factory=list, max_length=10)


# --- outputs -------------------------------------------------------------------------------


class EmployeeProfile(_Strict):
    """The employee's own HR record, as the assistant may use it."""

    name: str
    title: str
    department: str | None
    office: Office
    work_arrangement: WorkArrangement
    employment_type: EmploymentType
    status: EmployeeStatus
    bundle_id: str | None
    bundle_name: str | None
    pending_bundle_id: str | None
    visibility_class: str


class EntitlementRow(_Strict):
    """One category of the employee's bundle and how much of it they hold."""

    category: ItemCategory
    items: list[str]
    maximum: int
    held: int
    remaining: int
    at_home: int
    next_refresh: date | None


class EntitlementView(_Strict):
    """The My entitlement card's data."""

    bundle_id: str | None
    bundle_name: str | None
    bundle_clause: str | None
    exception_threshold_usd: int
    lines: list[EntitlementRow]


class FaultView(_Strict):
    """One fault-history entry."""

    logged_on: date
    summary: str
    status: FaultStatus


class AssetView(_Strict):
    """One asset assigned to the employee."""

    asset_tag: str
    item_id: str
    category: ItemCategory
    model: str
    state: AssetState
    location: AssetLocation
    purchase_date: date
    warranty_end: date
    under_warranty: bool
    faults: list[FaultView]


class EquipmentList(_Strict):
    """The My equipment card's data."""

    assets: list[AssetView]


class RequestSummary(_Strict):
    """A request as lists show it."""

    request_number: str
    summary: str
    kind: RequestKind
    request_type: RequestType
    status: RequestStatus
    created_at: datetime
    decided_at: datetime | None
    assigned_to: str | None


class RequestList(_Strict):
    """The employee's requests, newest first."""

    requests: list[RequestSummary]


class LineView(_Strict):
    """One requested item."""

    item_id: str | None
    quantity: int
    replacement: bool
    description: str
    replaces_asset_tag: str | None


class DecisionView(_Strict):
    """The decision written back to a request."""

    outcome: str
    status: RequestStatus
    clauses: list[str]
    reasons: list[EscalationReason]
    pipeline: str
    strategy: str
    trace_id: str | None
    explanation: str
    lines: list[LineOutcome] = Field(default_factory=list)


class RequestDetail(RequestSummary):
    """One request in full, as its employee may see it (no internal work notes)."""

    lines: list[LineView]
    delivery: Delivery | None
    justification: str | None
    asset_tag: str | None
    decision: DecisionView | None


class WorkNoteView(_Strict):
    """A work note on a request."""

    at: datetime
    author: str
    text: str


class RequestRecordView(RequestDetail):
    """One request with its work notes, for decision runs and reviewers."""

    work_notes: list[WorkNoteView]


class RequestContext(_Strict):
    """Everything a decision run needs about one request and its requester."""

    request: RequestRecordView
    employee: EmployeeProfile
    entitlements: EntitlementView
    equipment: list[AssetView]


class PassageView(_Strict):
    """One retrieved policy passage."""

    rank: int
    section_code: str
    section_title: str
    document_title: str
    text: str
    rerank_score: float | None


class PolicySearchResult(_Strict):
    """Passages the employee may see, and whether they support an answer."""

    supported: bool
    reason: str | None
    access_class: str | None
    passages: list[PassageView]


class LineCheck(_Strict):
    """The engine's result for one request line."""

    item_id: str | None
    quantity: int
    replacement: bool
    description: str
    replaces_asset_tag: str | None
    in_catalogue: bool
    outcome: Outcome
    clauses: list[str]
    reasons: list[EscalationReason]
    detail: str
    held: int | None
    maximum: int | None


class RuleCheckView(_Strict):
    """One rule the engine evaluated."""

    rule: str
    outcome: Outcome
    clauses: list[str]
    detail: str
    reason: EscalationReason | None
    next_step: str | None


class PolicyCheck(_Strict):
    """The deterministic engine's evaluation of one request, every rule included."""

    outcome: Outcome
    reasons: list[EscalationReason]
    clauses: list[str]
    next_steps: list[str]
    total_cost_usd: int
    cost_tier: str
    lines: list[LineCheck]
    checks: list[RuleCheckView]
