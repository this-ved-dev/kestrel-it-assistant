"""Evaluating a stored request: the one path the eligibility tool and the policy gate share."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.models import (
    Asset,
    Delivery,
    Employee,
    EquipmentRequest,
    RequestLine,
    RequestType,
)
from kestrel.domain.policy_engine import Evaluation, RequestSignals, evaluate


def signals_for(request_type: RequestType) -> RequestSignals:
    """The guard's verdict, as stored on the request."""
    return RequestSignals(
        sensitive=request_type is RequestType.SENSITIVE,
        manipulation=request_type is RequestType.SUSPECTED_MANIPULATION,
    )


def matching_line(request: EquipmentRequest, item: str, ent: Entitlements) -> bool:
    """True if ``item`` names what the request asks for.

    A catalogue ID matches its own line. Anything outside the catalogue matches a request
    for something outside the catalogue.
    """
    line = request.lines[0]
    if line.item_id is None:
        return item not in ent.catalogue
    return item == line.item_id


def hypothetical_request(employee_id: str, item: str, ent: Entitlements) -> EquipmentRequest:
    """One new unit of ``item`` for an office, with no reason given."""
    line = RequestLine(item) if item in ent.catalogue else RequestLine(None, description=item)
    return EquipmentRequest(employee_id, (line,), Delivery.OFFICE)


def evaluate_for(
    request: EquipmentRequest,
    request_type: RequestType,
    employee: Employee,
    assets: Iterable[Asset],
    ent: Entitlements,
    today: date,
) -> Evaluation:
    """The engine's evaluation of a request with the signals its type carries."""
    return evaluate(request, employee, assets, ent, today, signals_for(request_type))
