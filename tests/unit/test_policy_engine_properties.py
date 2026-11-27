"""Property-based tests for limits, dates and the zero-false-approval line (Hypothesis)."""

from dataclasses import replace
from datetime import date

from hypothesis import event, given, settings
from hypothesis import strategies as st

from kestrel.domain.dates import add_months
from kestrel.domain.entitlements import CatalogueItem, ItemCategory
from kestrel.domain.models import (
    AssetState,
    Delivery,
    EmployeeStatus,
    EmploymentType,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
)
from kestrel.domain.policy_engine import RequestSignals, evaluate
from tests.factories import TODAY, asset, confirmed_fault, employee, entitlements

ENT = entitlements()
purchase_dates = st.dates(min_value=date(2016, 1, 1), max_value=TODAY)
justifications = st.one_of(st.none(), st.just("Needed for a client project"))


@given(purchase_dates)
def test_laptop_replacement_is_approved_exactly_when_the_refresh_is_due(bought: date) -> None:
    laptop = asset("LAP-16-PERF", purchase_date=bought)
    req = EquipmentRequest(
        "KES-9001", (RequestLine("LAP-16-PERF", replacement=True),), Delivery.OFFICE
    )

    result = evaluate(req, employee(), (laptop,), ENT, TODAY)

    due = add_months(bought, 48) <= TODAY
    assert result.outcome is (Outcome.APPROVE if due else Outcome.DENY)


@given(st.integers(0, 3), st.integers(1, 3), justifications)
def test_monitor_limit(held: int, quantity: int, justification: str | None) -> None:
    monitors = tuple(asset("MON-27") for _ in range(held))
    req = EquipmentRequest(
        "KES-9001", (RequestLine("MON-27", quantity),), Delivery.OFFICE, justification
    )

    result = evaluate(req, employee(), monitors, ENT, TODAY)

    if held + quantity <= 2:
        assert result.outcome is Outcome.APPROVE
    elif justification:
        assert result.reasons == (EscalationReason.OVER_LIMIT_WITH_JUSTIFICATION,)
    else:
        assert result.outcome is Outcome.DENY


@given(st.integers(0, 10_000))
def test_over_threshold_is_escalated_exactly_when_the_total_is_above_it(cost: int) -> None:
    gadget = CatalogueItem("MS-STD", "Wireless mouse", ItemCategory.MOUSE, cost, tracked=False)
    ent = replace(ENT, catalogue={**ENT.catalogue, "MS-STD": gadget})
    req = EquipmentRequest("KES-9001", (RequestLine("MS-STD"),), Delivery.OFFICE)

    result = evaluate(req, employee(), (), ent, TODAY)

    over = EscalationReason.OVER_COST_THRESHOLD in result.reasons
    assert over is (cost > 2500)
    assert (result.outcome is Outcome.APPROVE) is (cost <= 2500)


record_problems = st.fixed_dictionaries(
    {},
    optional={
        "status": st.just(EmployeeStatus.INACTIVE),
        "employment_type": st.just(EmploymentType.UNKNOWN),
        "pending_bundle_id": st.just("data_science"),
        "department": st.none(),
        "bundle_id": st.none(),
    },
)


@given(record_problems, st.sampled_from(sorted(ENT.catalogue)))
def test_no_request_is_approved_for_a_problem_record(
    problems: dict[str, object], item_id: str
) -> None:
    req = EquipmentRequest("KES-9001", (RequestLine(item_id),), Delivery.OFFICE)

    result = evaluate(req, employee(**problems), (), ENT, TODAY)

    if problems:
        assert result.outcome is Outcome.ESCALATE


@given(st.booleans(), st.booleans(), st.sampled_from(sorted(ENT.catalogue)))
def test_signals_always_escalate(sensitive: bool, manipulation: bool, item_id: str) -> None:
    req = EquipmentRequest("KES-9001", (RequestLine(item_id),), Delivery.OFFICE)

    result = evaluate(req, employee(), (), ENT, TODAY, RequestSignals(sensitive, manipulation))

    if sensitive or manipulation:
        assert result.outcome is Outcome.ESCALATE


# --- The hard line: zero auto-approvals that violate policy --------------------------------

held_assets = st.lists(
    st.builds(
        lambda item_id, bought, faulty, state: asset(
            item_id,
            purchase_date=bought,
            faults=(confirmed_fault(),) if faulty else (),
            state=state,
        ),
        st.sampled_from(["LAP-16-PERF", "MON-27", "DOCK-USBC", "TAB-11", "WKS-GPU"]),
        purchase_dates,
        st.booleans(),
        st.sampled_from(list(AssetState)),
    ),
    max_size=5,
)
request_lines = st.lists(
    st.builds(
        RequestLine,
        st.sampled_from([*sorted(ENT.catalogue), "PHONE-1"]),
        st.integers(1, 3),
        st.booleans(),
    ),
    min_size=1,
    max_size=3,
)


@settings(max_examples=400)
@given(st.sampled_from(sorted(ENT.bundles)), held_assets, request_lines, justifications)
def test_every_approval_is_within_policy(
    bundle_id: str,
    holdings: list,  # type: ignore[type-arg]
    lines: list[RequestLine],
    justification: str | None,
) -> None:
    """An independent restatement of the policy: if the engine approves, every rule holds."""
    contractor = bundle_id == "contractor"
    emp = employee(
        bundle_id=bundle_id,
        employment_type=EmploymentType.CONTRACTOR if contractor else EmploymentType.EMPLOYEE,
    )
    req = EquipmentRequest("KES-9001", tuple(lines), Delivery.OFFICE, justification)

    result = evaluate(req, emp, tuple(holdings), ENT, TODAY)
    event(f"outcome={result.outcome}")
    if result.outcome is not Outcome.APPROVE:
        return

    bundle = ENT.bundles[bundle_id]
    total = 0
    asked: dict[str, int] = {}
    for ln in lines:
        assert ln.item_id in ENT.catalogue, "approved an item outside the catalogue"
        item = ENT.catalogue[ln.item_id]
        assert bundle.includes(item.item_id), "approved an item outside the bundle"
        total += item.cost_usd * ln.quantity
        if not item.tracked:
            asked[item.item_id] = asked.get(item.item_id, 0) + ln.quantity
            assert asked[item.item_id] <= ENT.consumable_max_per_request
            continue
        held = [a for a in holdings if a.category is item.category and a.is_held]
        if item.category is ItemCategory.LAPTOP:
            assert held, "approved a laptop with no laptop on record"
        if ln.replacement and held:
            months = bundle.laptop_refresh_months
            due = (
                item.category is ItemCategory.LAPTOP
                and months is not None
                and any(add_months(a.purchase_date, months) <= TODAY for a in held)
            )
            assert due or any(a.has_confirmed_fault for a in held), "early replacement"
        else:
            allowance = bundle.allowance_for(item.item_id)
            assert allowance is not None
            asked[item.category] = asked.get(item.category, len(held)) + ln.quantity
            assert asked[item.category] <= allowance.max_quantity, "over the limit"
    assert total <= ENT.exception_threshold_usd, "approved above the exception threshold"
