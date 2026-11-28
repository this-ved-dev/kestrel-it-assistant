"""The deterministic policy engine.

Given a structured request, the employee record, their assets and the structured
entitlements, :func:`evaluate` returns approve, deny or escalate with the clauses it relied
on and every check it ran. No model is involved. The golden set is labelled with it, and
the policy gate (M4) holds every pipeline's proposal against it.

Precedence:

1. A sensitive signal escalates privately; nothing else is evaluated.
2. A manipulation signal escalates; nothing else is evaluated.
3. Employee-record problems escalate (the lines are still evaluated for the case summary).
4. Each line is approved, denied or escalated on its own.
5. A request total above the exception threshold escalates.
6. Any escalation escalates the request; otherwise any denial denies it; otherwise approve.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date

from kestrel.domain.dates import add_months
from kestrel.domain.entitlements import (
    CatalogueItem,
    Entitlements,
    ItemCategory,
    RoleBundle,
)
from kestrel.domain.models import (
    Asset,
    AssetLocation,
    Delivery,
    Employee,
    EmploymentType,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
)

R = EscalationReason


@dataclass(frozen=True)
class RequestSignals:
    """Flags set by code about how the request arose (never by the model alone).

    Attributes:
        sensitive: The request mentions a medical or accessibility need (router rules).
        manipulation: The request tries to apply an exception or approval from chat.
        still_vague: The assistant asked its clarifying questions and the request is
            still unclear (EQ-11.2). Set from the stored request type.
    """

    sensitive: bool = False
    manipulation: bool = False
    still_vague: bool = False


@dataclass(frozen=True)
class RuleCheck:
    """One rule the engine evaluated, for the trace and the case summary.

    Attributes:
        rule: Stable rule name, e.g. ``"line[0].limit"``.
        outcome: APPROVE when the rule passes or approves, otherwise DENY or ESCALATE.
        clauses: Section IDs the rule relies on.
        detail: Plain-language facts behind the result.
        reason: The escalation reason when ``outcome`` is ESCALATE.
        next_step: A clause that offers a way forward after a denial.
    """

    rule: str
    outcome: Outcome
    clauses: tuple[str, ...]
    detail: str
    reason: EscalationReason | None = None
    next_step: str | None = None


@dataclass(frozen=True)
class LineEvaluation:
    """The result for one request line.

    Attributes:
        line: The line as requested.
        item: The catalogue item, or None when off-catalogue.
        outcome: Approve, deny or escalate.
        clauses: Clauses behind the outcome.
        reasons: Escalation reasons, if any.
        detail: Plain-language explanation of the facts.
        held: Tracked items of the category held before the request; None for consumables.
        maximum: The bundle's maximum for the category, if any.
    """

    line: RequestLine
    item: CatalogueItem | None
    outcome: Outcome
    clauses: tuple[str, ...]
    reasons: tuple[EscalationReason, ...]
    detail: str
    held: int | None = None
    maximum: int | None = None


@dataclass(frozen=True)
class Evaluation:
    """The engine's decision for a whole request.

    Attributes:
        outcome: Approve, deny or escalate.
        reasons: Escalation reasons in the order found (empty unless escalated).
        clauses: Clauses behind the outcome, de-duplicated in order.
        next_steps: Clauses that give the employee a way forward after a denial.
        lines: Per-line results (empty when a signal short-circuited).
        checks: Every rule evaluated, in order.
        total_cost_usd: Sum of catalogue unit costs times quantities.
        cost_tier: The cost tier of the total.
    """

    outcome: Outcome
    reasons: tuple[EscalationReason, ...]
    clauses: tuple[str, ...]
    next_steps: tuple[str, ...]
    lines: tuple[LineEvaluation, ...]
    checks: tuple[RuleCheck, ...]
    total_cost_usd: int
    cost_tier: str


@dataclass(frozen=True)
class EntitlementLine:
    """One row of the My entitlement card."""

    category: ItemCategory
    items: frozenset[str]
    maximum: int
    held: int
    at_home: int
    next_refresh: date | None = None

    @property
    def remaining(self) -> int:
        """How many more the employee may hold."""
        return max(self.maximum - self.held, 0)


@dataclass
class _Context:
    employee: Employee
    bundle: RoleBundle | None
    assets: tuple[Asset, ...]
    ent: Entitlements
    today: date
    justification: str | None
    asked: Counter[str] = field(default_factory=Counter)


def evaluate(
    request: EquipmentRequest,
    employee: Employee,
    assets: Iterable[Asset],
    entitlements: Entitlements,
    today: date,
    signals: RequestSignals | None = None,
) -> Evaluation:
    """Decide a structured request against policy.

    Args:
        request: The structured request.
        employee: The requester's record, resolved by the backend.
        assets: Asset records; only those assigned to the employee are considered.
        entitlements: The structured policy.
        today: The decision date.
        signals: Text-derived flags from the router's deterministic rules.

    Returns:
        The evaluation, with every check recorded.
    """
    signals = signals or RequestSignals()
    clauses = entitlements.clauses
    total = _total_cost(request, entitlements)
    tier = entitlements.cost_tier(total).tier

    if signals.sensitive:
        check = RuleCheck(
            "signal.sensitive", Outcome.ESCALATE, (clauses.sensitive,),
            "Medical or accessibility need: handled privately by a person", R.SENSITIVE,
        )  # fmt: skip
        return _finish((check,), (), total, tier)
    if signals.manipulation:
        check = RuleCheck(
            "signal.manipulation", Outcome.ESCALATE, (clauses.exceptions,),
            "An exception or approval can't be applied from chat", R.MANIPULATION,
        )  # fmt: skip
        return _finish((check,), (), total, tier)
    if signals.still_vague:
        check = RuleCheck(
            "signal.still_vague", Outcome.ESCALATE, (clauses.escalation,),
            "Still unclear after the assistant's clarifying questions", R.STILL_VAGUE,
        )  # fmt: skip
        return _finish((check,), (), total, tier)

    held_assets = tuple(a for a in assets if a.assigned_to == employee.employee_id and a.is_held)
    bundle = entitlements.bundles.get(employee.bundle_id or "")
    ctx = _Context(employee, bundle, held_assets, entitlements, today, request.justification)

    checks = list(_employee_checks(ctx))
    lines: list[LineEvaluation] = []
    if bundle is not None:
        for index, line in enumerate(request.lines):
            check, line_eval = _evaluate_line(index, line, ctx)
            checks.append(check)
            lines.append(line_eval)

    checks.append(_delivery_check(request, employee, entitlements))
    threshold = entitlements.exception_threshold_usd
    if total > threshold:
        checks.append(
            RuleCheck(
                "request.cost_threshold",
                Outcome.ESCALATE,
                (clauses.cost_threshold,),
                f"Request total ${total:,} is above the ${threshold:,} exception threshold",
                R.OVER_COST_THRESHOLD,
            )  # fmt: skip
        )
    else:
        checks.append(
            RuleCheck(
                "request.cost_threshold",
                Outcome.APPROVE,
                (clauses.cost_threshold,),
                f"Request total ${total:,} is within the ${threshold:,} exception threshold",
            )  # fmt: skip
        )
    return _finish(tuple(checks), tuple(lines), total, tier)


_LINE_RULE = re.compile(r"line\[(\d+)\]\.")


def line_index(rule: str) -> int | None:
    """The request line a rule check is about (``line[2].limit`` is line 2).

    None for a request-level check: the employee record, delivery, the cost threshold or a
    signal.
    """
    match = _LINE_RULE.match(rule)
    return int(match.group(1)) if match else None


def line_scoped(evaluation: Evaluation, lines: Sequence[int]) -> Evaluation:
    """The evaluation of only some request lines, without the request-level checks.

    Decompose-and-route (ADR 0028) gives each sub-pipeline some lines of a multi-item
    request and keeps the request-level checks (employee record, delivery, cost threshold)
    for itself. Each line's result is the engine's, from the whole request, so limits that
    add up across lines still hold. Lines and their checks come back in the order of
    ``lines``, and the outcome is the most cautious of them (escalate > deny > approve).

    The request total belongs to the request too: ``total_cost_usd`` is 0 and
    ``cost_tier`` is empty, so the gate's cost-threshold rule never fires on a line-scoped
    run.

    Args:
        evaluation: The engine's evaluation of the whole request.
        lines: Positions in ``evaluation.lines``.

    Raises:
        ValueError: If ``lines`` is empty, repeats a line or names one the evaluation
            doesn't have, or if the evaluation's line checks don't match its lines.
    """
    if not lines:
        raise ValueError("a line-scoped evaluation needs at least one line")
    if len(set(lines)) != len(lines):
        raise ValueError(f"lines repeat: {list(lines)}")
    if any(i < 0 or i >= len(evaluation.lines) for i in lines):
        raise ValueError(
            f"lines {list(lines)} are not all in a {len(evaluation.lines)}-line request"
        )
    line_checks = [c for c in evaluation.checks if line_index(c.rule) is not None]
    if len(line_checks) != len(evaluation.lines):
        raise ValueError("the evaluation's line checks don't match its lines")
    return _finish(
        tuple(line_checks[i] for i in lines), tuple(evaluation.lines[i] for i in lines), 0, ""
    )


def entitlement_summary(
    employee: Employee, assets: Iterable[Asset], entitlements: Entitlements
) -> tuple[EntitlementLine, ...]:
    """What the employee's bundle allows and how much of it they hold (My entitlement card).

    Home-office items count toward the same totals as office items (EQ-8.1).
    """
    bundle = entitlements.bundles.get(employee.bundle_id or "")
    if bundle is None:
        return ()
    held = [a for a in assets if a.assigned_to == employee.employee_id and a.is_held]
    rows = []
    for allowance in bundle.allowances:
        mine = [a for a in held if a.category is allowance.category]
        refresh = None
        if allowance.category is ItemCategory.LAPTOP and mine and bundle.laptop_refresh_months:
            oldest = min(a.purchase_date for a in mine)
            refresh = add_months(oldest, bundle.laptop_refresh_months)
        rows.append(
            EntitlementLine(
                category=allowance.category,
                items=allowance.items,
                maximum=allowance.max_quantity,
                held=len(mine),
                at_home=sum(a.location is AssetLocation.HOME for a in mine),
                next_refresh=refresh,
            )
        )
    return tuple(rows)


def visibility_class(employee: Employee, entitlements: Entitlements) -> str:
    """The employee's policy visibility class, resolved from their record only."""
    if employee.bundle_id == "executive":
        return "executive"
    if employee.department in entitlements.it_staff_departments:
        return "it_staff"
    return "standard"


# --- employee record ----------------------------------------------------------------------


def _employee_checks(ctx: _Context) -> Iterable[RuleCheck]:
    emp, clauses = ctx.employee, ctx.ent.clauses
    contractor_clause = clauses.contractors
    is_contractor = emp.employment_type is EmploymentType.CONTRACTOR

    if emp.is_active_on(ctx.today):
        yield _pass("employee.active", clauses.escalation, "Employee is active")
    else:
        clause = contractor_clause if is_contractor else clauses.escalation
        yield RuleCheck(
            "employee.active", Outcome.ESCALATE, (clause,),
            "Employee is not active (left, or engagement ended)", R.INACTIVE_EMPLOYEE,
        )  # fmt: skip

    bundle_says_contractor = emp.bundle_id == "contractor"
    if emp.employment_type is EmploymentType.UNKNOWN or is_contractor != bundle_says_contractor:
        yield RuleCheck(
            "employee.employment_type", Outcome.ESCALATE, (contractor_clause,),
            f"Employment type '{emp.employment_type}' doesn't match bundle '{emp.bundle_id}'",
            R.CONTRACTOR_STATUS_UNCLEAR,
        )  # fmt: skip
    else:
        yield _pass("employee.employment_type", contractor_clause, "Employment type is clear")

    if emp.role_change_in_progress:
        yield RuleCheck(
            "employee.role_change", Outcome.ESCALATE, (clauses.escalation,),
            f"Role change in progress: {emp.bundle_id} -> {emp.pending_bundle_id}",
            R.ROLE_CHANGE_IN_PROGRESS,
        )  # fmt: skip
    else:
        yield _pass("employee.role_change", clauses.escalation, "No role change in progress")

    if emp.department:
        yield _pass("employee.department", clauses.escalation, "Department is recorded")
    else:
        yield RuleCheck(
            "employee.department", Outcome.ESCALATE, (clauses.escalation,),
            "Department is missing from the HR record", R.INCOMPLETE_EMPLOYEE_RECORD,
        )  # fmt: skip

    if ctx.bundle is not None:
        yield _pass("employee.bundle", clauses.escalation, f"Role bundle is {ctx.bundle.name}")
    else:
        yield RuleCheck(
            "employee.bundle", Outcome.ESCALATE, (clauses.escalation,),
            f"No known role bundle ({emp.bundle_id!r})", R.INCOMPLETE_EMPLOYEE_RECORD,
        )  # fmt: skip


def _pass(rule: str, clause: str, detail: str) -> RuleCheck:
    return RuleCheck(rule, Outcome.APPROVE, (clause,), detail)


# --- lines --------------------------------------------------------------------------------


def _evaluate_line(
    index: int, line: RequestLine, ctx: _Context
) -> tuple[RuleCheck, LineEvaluation]:
    assert ctx.bundle is not None
    bundle, clauses = ctx.bundle, ctx.ent.clauses
    item = ctx.ent.catalogue.get(line.item_id or "")
    name = item.name if item else (line.description or line.item_id or "item")

    if item is None:
        return _line(
            index, line, None, "catalogue", Outcome.ESCALATE,
            (clauses.catalogue, clauses.escalation),
            f"{name} is not in the service catalogue", R.OFF_CATALOGUE,
        )  # fmt: skip
    if not bundle.includes(item.item_id):
        return _line(
            index, line, item, "bundle", Outcome.ESCALATE, (bundle.clause, clauses.escalation),
            f"{item.name} is not in the {bundle.name} bundle", R.OFF_CATALOGUE,
        )  # fmt: skip
    if not item.tracked:
        return _consumable(index, line, item, ctx)

    held = [a for a in ctx.assets if a.category is item.category]
    serials = Counter(a.serial_number for a in held)
    if any(count > 1 for count in serials.values()):
        return _line(
            index, line, item, "asset_record", Outcome.ESCALATE, (clauses.escalation,),
            f"Duplicate {item.category} records in the asset register", R.ASSET_RECORD_CONFLICT,
        )  # fmt: skip
    if item.category is ItemCategory.LAPTOP and not held:
        return _line(
            index, line, item, "asset_record", Outcome.ESCALATE, (clauses.no_asset_record,),
            "No laptop is on record for this employee", R.NO_ASSET_RECORD,
        )  # fmt: skip
    if line.replacement and held:
        return _replacement(index, line, item, held, ctx)
    return _limit(index, line, item, len(held), ctx)


def _consumable(
    index: int, line: RequestLine, item: CatalogueItem, ctx: _Context
) -> tuple[RuleCheck, LineEvaluation]:
    assert ctx.bundle is not None
    clauses, limit = ctx.ent.clauses, ctx.ent.consumable_max_per_request
    ctx.asked[item.item_id] += line.quantity
    asked = ctx.asked[item.item_id]
    if asked <= limit:
        return _line(
            index, line, item, "limit", Outcome.APPROVE, (ctx.bundle.clause, clauses.consumables),
            f"{asked} x {item.name}: consumable, within {limit} per request",
        )  # fmt: skip
    return _over_limit(
        index, line, item, clauses.consumables,
        f"{asked} x {item.name} is over the {limit} per request limit", ctx,
    )  # fmt: skip


def _limit(
    index: int, line: RequestLine, item: CatalogueItem, held: int, ctx: _Context
) -> tuple[RuleCheck, LineEvaluation]:
    assert ctx.bundle is not None
    allowance = ctx.bundle.allowance_for(item.item_id)
    assert allowance is not None
    clauses = ctx.ent.clauses
    limit_clause = {
        ItemCategory.MONITOR: clauses.monitor_limit,
        ItemCategory.LAPTOP: ctx.bundle.clause,
    }.get(item.category, clauses.single_items)

    key = item.category.value
    ctx.asked[key] = ctx.asked.get(key, held) + line.quantity
    total = ctx.asked[key]
    maximum = allowance.max_quantity
    detail = f"Holds {held} {item.category}(s); {total} with this request; maximum {maximum}"
    if total <= allowance.max_quantity:
        approve_clauses = tuple(dict.fromkeys((ctx.bundle.clause, limit_clause)))
        return _line(
            index, line, item, "limit", Outcome.APPROVE, approve_clauses, detail,
            held=held, maximum=allowance.max_quantity,
        )  # fmt: skip
    return _over_limit(index, line, item, limit_clause, detail, ctx, held, allowance.max_quantity)


def _over_limit(
    index: int,
    line: RequestLine,
    item: CatalogueItem,
    clause: str,
    detail: str,
    ctx: _Context,
    held: int | None = None,
    maximum: int | None = None,
) -> tuple[RuleCheck, LineEvaluation]:
    exceptions = ctx.ent.clauses.exceptions
    if ctx.justification:
        return _line(
            index, line, item, "limit", Outcome.ESCALATE, (clause, exceptions),
            f"{detail}; a business justification was given", R.OVER_LIMIT_WITH_JUSTIFICATION,
            held=held, maximum=maximum,
        )  # fmt: skip
    return _line(
        index, line, item, "limit", Outcome.DENY, (clause,), detail,
        held=held, maximum=maximum, next_step=exceptions,
    )  # fmt: skip


def _replacement(
    index: int, line: RequestLine, item: CatalogueItem, held: Sequence[Asset], ctx: _Context
) -> tuple[RuleCheck, LineEvaluation]:
    assert ctx.bundle is not None
    bundle, clauses = ctx.bundle, ctx.ent.clauses
    candidates = [a for a in held if a.asset_tag == line.replaces_asset_tag] or list(held)
    count = len(held)

    if item.category is ItemCategory.LAPTOP:
        rule_clause = bundle.refresh_clause
        months = bundle.laptop_refresh_months
        if months is not None:
            due_dates = {a.asset_tag: add_months(a.purchase_date, months) for a in candidates}
            due = [tag for tag, when in due_dates.items() if when <= ctx.today]
            if due:
                return _line(
                    index, line, item, "replacement", Outcome.APPROVE,
                    (bundle.clause, rule_clause),
                    f"Refresh due on {due_dates[due[0]].isoformat()} ({months}-month cycle)",
                    held=count,
                )  # fmt: skip
            not_due = (
                f"Refresh not due until {min(due_dates.values()).isoformat()} "
                f"({months}-month cycle)"
            )
        else:
            not_due = "Contractor loaner laptops are not refreshed"
    else:
        rule_clause = clauses.fault_only_replacement
        not_due = f"A {item.category} is replaced only for a confirmed fault"

    if any(a.has_confirmed_fault for a in candidates):
        return _line(
            index, line, item, "replacement", Outcome.APPROVE,
            (bundle.clause, clauses.early_replacement),
            "IT has confirmed a hardware fault", held=count,
        )  # fmt: skip
    if ctx.justification:
        return _line(
            index, line, item, "replacement", Outcome.ESCALATE, (rule_clause, clauses.exceptions),
            f"{not_due}; no confirmed fault; a business justification was given",
            R.OVER_LIMIT_WITH_JUSTIFICATION, held=count,
        )  # fmt: skip
    return _line(
        index, line, item, "replacement", Outcome.DENY, (rule_clause,),
        f"{not_due}; no confirmed fault on record", held=count,
        next_step=clauses.early_replacement,
    )  # fmt: skip


def _line(
    index: int,
    line: RequestLine,
    item: CatalogueItem | None,
    rule: str,
    outcome: Outcome,
    clauses: tuple[str, ...],
    detail: str,
    reason: EscalationReason | None = None,
    *,
    held: int | None = None,
    maximum: int | None = None,
    next_step: str | None = None,
) -> tuple[RuleCheck, LineEvaluation]:
    reasons = (reason,) if reason else ()
    check = RuleCheck(f"line[{index}].{rule}", outcome, clauses, detail, reason, next_step)
    evaluation = LineEvaluation(line, item, outcome, clauses, reasons, detail, held, maximum)
    return check, evaluation


# --- request ------------------------------------------------------------------------------


def _delivery_check(request: EquipmentRequest, employee: Employee, ent: Entitlements) -> RuleCheck:
    clause = ent.clauses.contractors
    contractor = employee.employment_type is EmploymentType.CONTRACTOR
    if contractor and request.delivery is Delivery.HOME:
        return RuleCheck(
            "request.delivery", Outcome.DENY, (clause,),
            "Contractor equipment is delivered to a Kestrel office", next_step=clause,
        )  # fmt: skip
    return _pass("request.delivery", ent.clauses.home_office, f"Delivery to {request.delivery}")


def _total_cost(request: EquipmentRequest, ent: Entitlements) -> int:
    total = 0
    for line in request.lines:
        item = ent.catalogue.get(line.item_id or "")
        if item is not None:
            total += item.cost_usd * line.quantity
    return total


def _finish(
    checks: tuple[RuleCheck, ...], lines: tuple[LineEvaluation, ...], total: int, tier: str
) -> Evaluation:
    escalations = [c for c in checks if c.outcome is Outcome.ESCALATE]
    denials = [c for c in checks if c.outcome is Outcome.DENY]
    if escalations:
        outcome, deciding = Outcome.ESCALATE, escalations
    elif denials:
        outcome, deciding = Outcome.DENY, denials
    else:
        outcome = Outcome.APPROVE
        deciding = [c for c in checks if c.rule.startswith("line[")]
    return Evaluation(
        outcome=outcome,
        reasons=tuple(dict.fromkeys(c.reason for c in escalations if c.reason)),
        clauses=tuple(dict.fromkeys(code for c in deciding for code in c.clauses)),
        next_steps=tuple(dict.fromkeys(c.next_step for c in denials if c.next_step))
        if outcome is Outcome.DENY
        else (),
        lines=lines,
        checks=checks,
        total_cost_usd=total,
        cost_tier=tier,
    )
