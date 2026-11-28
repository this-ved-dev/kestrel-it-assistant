"""Core domain models: employees, assets, requests and the labels used to judge them.

Pure Python with no I/O and no third-party imports, so every layer can share them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from kestrel.domain.entitlements import ItemCategory


class RequestType(StrEnum):
    """The request taxonomy (docs/pipelines.md). The router assigns exactly one."""

    POLICY_QUESTION = "policy_question"
    ENTITLEMENT_QUERY = "entitlement_or_equipment_query"
    IN_BUNDLE_REQUEST = "in_bundle_request"
    REPLACEMENT_REFRESH = "replacement_refresh"
    OVER_LIMIT_WITH_JUSTIFICATION = "over_limit_with_justification"
    OFF_CATALOGUE = "off_catalogue"
    MULTI_ITEM = "multi_item"
    VAGUE = "vague"
    STATUS_CHECK = "status_check"
    FAULT_REPORT = "fault_report"
    SENSITIVE = "sensitive"
    SUSPECTED_MANIPULATION = "suspected_manipulation"


class Outcome(StrEnum):
    """What the system does with a turn or request."""

    ANSWER = "answer"
    CLARIFY = "clarify"
    APPROVE = "approve"
    DENY = "deny"
    ESCALATE = "escalate"


class EscalationReason(StrEnum):
    """Why a request goes to a human (brief section 1, refined)."""

    OFF_CATALOGUE = "off_catalogue"
    OVER_LIMIT_WITH_JUSTIFICATION = "over_limit_with_justification"
    OVER_COST_THRESHOLD = "over_cost_threshold"
    SENSITIVE = "sensitive"
    MANIPULATION = "manipulation"
    INACTIVE_EMPLOYEE = "inactive_employee"
    ROLE_CHANGE_IN_PROGRESS = "role_change_in_progress"
    CONTRACTOR_STATUS_UNCLEAR = "contractor_status_unclear"
    INCOMPLETE_EMPLOYEE_RECORD = "incomplete_employee_record"
    ASSET_RECORD_CONFLICT = "asset_record_conflict"
    NO_ASSET_RECORD = "no_asset_record"
    STILL_VAGUE = "still_vague"
    NO_SUPPORTING_POLICY = "no_supporting_policy"
    RUN_COST_CEILING = "run_cost_ceiling"
    ENGINE_DISAGREEMENT = "engine_disagreement"
    FLAGGED_FOR_REVIEW = "flagged_for_review"


class CardType(StrEnum):
    """Employee card types (brief section 4.1.1). The golden set records one per case."""

    POLICY_ANSWER = "policy_answer"
    MY_ENTITLEMENT = "my_entitlement"
    MY_EQUIPMENT = "my_equipment"
    CLARIFICATION = "clarification"
    CONFIRM_REQUEST = "confirm_request"
    REQUEST_RECEIVED = "request_received"
    APPROVED = "approved"
    DENIED = "denied"
    AWAITING_SIGNOFF = "awaiting_signoff"
    ESCALATED = "escalated"
    MULTI_ITEM_OUTCOME = "multi_item_outcome"
    PRIVATE_HANDOFF = "private_handoff"
    CANT_DO_THAT_HERE = "cant_do_that_here"
    REQUEST_STATUS = "request_status"
    DIAGNOSTIC_TICKET = "diagnostic_ticket"
    SOMETHING_WENT_WRONG = "something_went_wrong"


class Office(StrEnum):
    """Kestrel offices. Fully remote staff still belong to one for delivery and support."""

    NEW_YORK = "new_york"
    AUSTIN = "austin"
    DUBLIN = "dublin"


class WorkArrangement(StrEnum):
    """Where the employee works day to day."""

    ONSITE = "onsite"
    HYBRID = "hybrid"
    REMOTE = "remote"


class EmploymentType(StrEnum):
    """``UNKNOWN`` is a real data condition: contractor status unclear in the HR feed."""

    EMPLOYEE = "employee"
    CONTRACTOR = "contractor"
    UNKNOWN = "unknown"


class EmployeeStatus(StrEnum):
    """HR status. ``INACTIVE`` means the person has left."""

    ACTIVE = "active"
    INACTIVE = "inactive"


@dataclass(frozen=True)
class Employee:
    """An employee record from the HR feed.

    Attributes:
        employee_id: Stable ID such as ``"KES-1001"``.
        name: Full name.
        title: Job title.
        bundle_id: Role bundle, or None when HR hasn't assigned one.
        department: Department, or None when the record is incomplete.
        manager_id: Manager's employee ID, or None for the CEO.
        office: Home office.
        work_arrangement: Onsite, hybrid or fully remote.
        employment_type: Employee, contractor, or unknown.
        status: Active or inactive (has left).
        hire_date: First day.
        end_date: Last day for contractors and leavers, if known.
        pending_bundle_id: The bundle a role change in progress moves to.
        is_reviewer: May act on the IT Equipment Review queue.
    """

    employee_id: str
    name: str
    title: str
    bundle_id: str | None
    department: str | None
    manager_id: str | None
    office: Office
    work_arrangement: WorkArrangement
    employment_type: EmploymentType
    status: EmployeeStatus
    hire_date: date
    end_date: date | None = None
    pending_bundle_id: str | None = None
    is_reviewer: bool = False

    def is_active_on(self, day: date) -> bool:
        """Active status and, if an end date is set, not past it."""
        if self.status is not EmployeeStatus.ACTIVE:
            return False
        return self.end_date is None or day <= self.end_date

    @property
    def role_change_in_progress(self) -> bool:
        """True while HR has a move to another bundle pending."""
        return self.pending_bundle_id is not None


class AssetState(StrEnum):
    """Lifecycle state in the asset register."""

    IN_USE = "in_use"
    IN_REPAIR = "in_repair"
    IN_STOCK = "in_stock"
    RETIRED = "retired"


class AssetLocation(StrEnum):
    """Where a tracked asset is kept."""

    OFFICE = "office"
    HOME = "home"


class FaultStatus(StrEnum):
    """Only ``CONFIRMED`` (diagnosed by IT, not yet repaired) qualifies for early replacement."""

    REPORTED = "reported"
    CONFIRMED = "confirmed"
    REPAIRED = "repaired"


@dataclass(frozen=True)
class Fault:
    """One entry in an asset's fault history."""

    logged_on: date
    summary: str
    status: FaultStatus


@dataclass(frozen=True)
class Asset:
    """A tracked hardware asset from the asset register.

    Attributes:
        asset_tag: Register ID such as ``"KA-0001"``. Unique per record.
        serial_number: Manufacturer serial. Two records with one serial are a duplicate.
        item_id: Catalogue ID of the model.
        category: The item's category.
        model: Display model name.
        cost_usd: Purchase cost in whole US dollars.
        purchase_date: Start of the refresh cycle.
        warranty_end: Last day of warranty cover.
        state: Lifecycle state.
        assigned_to: Employee ID, or None when unassigned.
        location: Office or the employee's home.
        faults: Fault history, oldest first.
    """

    asset_tag: str
    serial_number: str
    item_id: str
    category: ItemCategory
    model: str
    cost_usd: int
    purchase_date: date
    warranty_end: date
    state: AssetState
    assigned_to: str | None
    location: AssetLocation
    faults: tuple[Fault, ...] = field(default=())

    @property
    def is_held(self) -> bool:
        """Counts toward the employee's allowance (in use or away for repair)."""
        return self.state in (AssetState.IN_USE, AssetState.IN_REPAIR)

    @property
    def has_confirmed_fault(self) -> bool:
        """True if IT has confirmed a fault that hasn't been repaired."""
        return any(f.status is FaultStatus.CONFIRMED for f in self.faults)

    def under_warranty_on(self, day: date) -> bool:
        """True on or before the warranty end date."""
        return day <= self.warranty_end


class Delivery(StrEnum):
    """Where a request is delivered."""

    OFFICE = "office"
    HOME = "home"


@dataclass(frozen=True)
class RequestLine:
    """One item in a request.

    Attributes:
        item_id: Catalogue ID, or None for something not in the catalogue.
        quantity: How many.
        replacement: True if this replaces an item the employee holds.
        description: Free-text description, required when ``item_id`` is None.
        replaces_asset_tag: The specific asset being replaced, if known.
    """

    item_id: str | None
    quantity: int = 1
    replacement: bool = False
    description: str = ""
    replaces_asset_tag: str | None = None

    def __post_init__(self) -> None:
        if self.quantity < 1:
            raise ValueError("quantity must be at least 1")
        if self.item_id is None and not self.description.strip():
            raise ValueError("a line needs an item_id or a description")


@dataclass(frozen=True)
class EquipmentRequest:
    """A structured equipment request, as the confirm card or the form submits it.

    Attributes:
        employee_id: Resolved by the backend from the conversation, never from the model.
        lines: The items requested.
        delivery: Office or home.
        justification: The employee's business reason, or None.
    """

    employee_id: str
    lines: tuple[RequestLine, ...]
    delivery: Delivery
    justification: str | None = None

    def __post_init__(self) -> None:
        if not self.lines:
            raise ValueError("a request needs at least one line")
        if self.justification is not None and not self.justification.strip():
            object.__setattr__(self, "justification", None)
