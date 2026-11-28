"""The four tools as plain Python: employee facts, role limits, eligibility and escalation.

Each method is unit-tested on its own, then registered as an MCP tool by
:mod:`kestrel.mcp_server.equipment`, which adds authentication and scope. Nothing here
knows about MCP: a failure is a :class:`ToolFailure` with a code and a safe message.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from kestrel.domain.dates import whole_months_between
from kestrel.domain.eligibility import evaluate_for, hypothetical_request, matching_line
from kestrel.domain.entitlements import CatalogueItem, Entitlements
from kestrel.domain.models import Employee, EquipmentRequest, FaultStatus, RequestType
from kestrel.domain.requests import RequestRecord, RequestStateError, UnknownRequestError
from kestrel.ports.clock import Clock
from kestrel.ports.records import EntitlementCatalog, ReadRecords, RecordAccess
from kestrel.ports.runs import RunStore

REVIEW_QUEUE = "IT Equipment Review"
MAX_REASON = 500
MAX_ITEM = 200


class ToolFailure(Exception):
    """A tool couldn't do what was asked.

    Attributes:
        code: ``not_found``, ``invalid_argument`` or ``conflict``.
        message: Safe to show: it never holds a stack trace or another employee's data.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Equipment(_View):
    """One asset record on file."""

    asset_tag: str
    item_id: str
    category: str
    model: str
    purchase_date: date
    warranty_end: date
    state: str
    location: str
    confirmed_faults: list[str]


class EmployeeInfo(_View):
    """What ``get_employee_info`` returns."""

    employee_id: str
    name: str
    title: str
    role: str | None
    role_name: str | None
    pending_role: str | None
    department: str | None
    office: str
    work_arrangement: str
    employment_type: str
    status: str
    hire_date: date
    tenure_months: int
    equipment: list[Equipment]


class Item(_View):
    """A catalogue item."""

    item_id: str
    name: str
    cost_usd: int


class AllowanceView(_View):
    """How many items of one category a role may hold."""

    category: str
    maximum: int
    items: list[Item]


class PolicyLimits(_View):
    """What ``get_policy_limits`` returns."""

    role: str
    role_name: str
    clause: str
    allowances: list[AllowanceView]
    laptop_refresh_months: int | None
    refresh_clause: str
    consumables: list[Item]
    consumable_max_per_request: int
    exception_threshold_usd: int


class Check(_View):
    """One rule the engine evaluated."""

    rule: str
    outcome: str
    clauses: list[str]
    detail: str


class Eligibility(_View):
    """What ``check_request_eligibility`` returns.

    ``basis`` is ``request`` when the stored request was evaluated, and ``hypothetical``
    when one new unit with no reason was.
    """

    item: str
    item_name: str
    basis: str
    quantity: int
    replacement: bool
    outcome: str
    within_policy: bool
    reasons: list[str]
    clauses: list[str]
    next_steps: list[str]
    total_cost_usd: int
    checks: list[Check]
    as_of: date


class ReviewTicket(_View):
    """What ``flag_for_human_review`` returns."""

    request: str
    status: str
    queue: str
    reason: str
    flagged_at: datetime
    already_flagged: bool


class EquipmentFunctions:
    """The four tools over the systems of record."""

    def __init__(
        self,
        records: RecordAccess,
        runs: RunStore,
        entitlements: EntitlementCatalog,
        clock: Clock,
    ) -> None:
        self._records = records
        self._runs = runs
        self._entitlements = entitlements
        self._clock = clock

    def get_employee_info(self, employee_id: str) -> EmployeeInfo:
        """The employee's role, tenure and the equipment on file."""
        ent = self._entitlements.entitlements()
        with self._records.reading() as view:
            employee = _employee(view, employee_id)
            assets = view.inventory.assets_of(employee_id)
        bundle = ent.bundles.get(employee.bundle_id or "")
        return EmployeeInfo(
            employee_id=employee.employee_id,
            name=employee.name,
            title=employee.title,
            role=employee.bundle_id,
            role_name=bundle.name if bundle else None,
            pending_role=employee.pending_bundle_id,
            department=employee.department,
            office=employee.office,
            work_arrangement=employee.work_arrangement,
            employment_type=employee.employment_type,
            status=employee.status,
            hire_date=employee.hire_date,
            tenure_months=whole_months_between(employee.hire_date, self._clock.today()),
            equipment=[
                Equipment(
                    asset_tag=a.asset_tag,
                    item_id=a.item_id,
                    category=a.category,
                    model=a.model,
                    purchase_date=a.purchase_date,
                    warranty_end=a.warranty_end,
                    state=a.state,
                    location=a.location,
                    confirmed_faults=[
                        f.summary for f in a.faults if f.status is FaultStatus.CONFIRMED
                    ],
                )
                for a in assets
            ],
        )

    def get_policy_limits(self, role: str) -> PolicyLimits:
        """What a role is eligible for, how many, and how often."""
        ent = self._entitlements.entitlements()
        bundle = ent.bundles.get(role)
        if bundle is None:
            raise ToolFailure("not_found", f"No role {role!r}.")
        return PolicyLimits(
            role=bundle.bundle_id,
            role_name=bundle.name,
            clause=bundle.clause,
            allowances=[
                AllowanceView(
                    category=a.category,
                    maximum=a.max_quantity,
                    items=_items(ent, a.items),
                )
                for a in bundle.allowances
            ],
            laptop_refresh_months=bundle.laptop_refresh_months,
            refresh_clause=bundle.refresh_clause,
            consumables=_items(ent, bundle.consumables),
            consumable_max_per_request=ent.consumable_max_per_request,
            exception_threshold_usd=ent.exception_threshold_usd,
        )

    def check_request_eligibility(
        self, employee_id: str, item: str, *, request_number: str | None = None
    ) -> Eligibility:
        """Whether a request for ``item`` falls within policy.

        Args:
            employee_id: Whose request.
            item: A catalogue ID, or a short name for something outside the catalogue.
            request_number: The run's request. When it is for ``item``, its quantity,
                reason and delivery are evaluated.
        """
        item = item.strip()
        if not item or len(item) > MAX_ITEM:
            raise ToolFailure("invalid_argument", f"item must be 1 to {MAX_ITEM} characters.")
        ent = self._entitlements.entitlements()
        with self._records.reading() as view:
            employee = _employee(view, employee_id)
            record = (
                None
                if request_number is None
                else _own_request(view.requests.get(request_number), employee_id, request_number)
            )
            assets = view.inventory.assets_of(employee_id)
        request: EquipmentRequest | None = record.request if record else None
        if record is not None and request is not None and matching_line(request, item, ent):
            basis, request_type = "request", record.request_type
        else:
            basis, request_type = "hypothetical", RequestType.IN_BUNDLE_REQUEST
            request = hypothetical_request(employee_id, item, ent)
        today = self._clock.today()
        result = evaluate_for(request, request_type, employee, assets, ent, today)
        line = request.lines[0]
        known = ent.catalogue.get(line.item_id or "")
        return Eligibility(
            item=item,
            item_name=known.name if known else (line.description or item),
            basis=basis,
            quantity=line.quantity,
            replacement=line.replacement,
            outcome=result.outcome,
            within_policy=result.outcome == "approve",
            reasons=list(result.reasons),
            clauses=list(result.clauses),
            next_steps=list(result.next_steps),
            total_cost_usd=result.total_cost_usd,
            checks=[
                Check(rule=c.rule, outcome=c.outcome, clauses=list(c.clauses), detail=c.detail)
                for c in result.checks
            ],
            as_of=today,
        )

    def flag_for_human_review(
        self, employee_id: str, request: str, reason: str, *, by: str = "agent"
    ) -> ReviewTicket:
        """Escalate the employee's request to a reviewer. Flagging again changes nothing.

        Args:
            employee_id: Whose request.
            request: The request number.
            reason: Why a person needs to look at it.
            by: ``agent``, or ``code`` when the policy gate required the flag.
        """
        reason = reason.strip()
        if not reason or len(reason) > MAX_REASON:
            raise ToolFailure("invalid_argument", f"reason must be 1 to {MAX_REASON} characters.")
        with self._records.reading() as view:
            _employee(view, employee_id)
            before = _own_request(view.requests.get(request), employee_id, request)
        try:
            record = self._runs.flag(request, reason, by=by)
        except UnknownRequestError as exc:
            raise ToolFailure("not_found", f"No request {request}.") from exc
        except RequestStateError as exc:
            raise ToolFailure("conflict", str(exc)) from exc
        assert record.flag is not None
        return ReviewTicket(
            request=record.request_number,
            status=record.status,
            queue=REVIEW_QUEUE,
            reason=record.flag.reason,
            flagged_at=record.flag.at,
            already_flagged=before.flag is not None,
        )


def _employee(view: ReadRecords, employee_id: str) -> Employee:
    employee = view.directory.get(employee_id)
    if employee is None:
        raise ToolFailure("not_found", f"No employee {employee_id!r}.")
    return employee


def _own_request(record: RequestRecord | None, employee_id: str, number: str) -> RequestRecord:
    # Someone else's request gets the same answer as one that doesn't exist.
    if record is None or record.employee_id != employee_id:
        raise ToolFailure("not_found", f"No request {number}.")
    return record


def _items(ent: Entitlements, ids: frozenset[str]) -> list[Item]:
    items: list[CatalogueItem] = [ent.catalogue[i] for i in sorted(ids) if i in ent.catalogue]
    return [Item(item_id=i.item_id, name=i.name, cost_usd=i.cost_usd) for i in items]
