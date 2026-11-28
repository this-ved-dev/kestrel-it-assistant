"""The engine's evaluation survives the trip through ``check_policy`` exactly.

The graph rebuilds an ``Evaluation`` from the tool's JSON and hands it to the gate, so a
lossy view would let the gate see a different decision from the one the engine made.
"""

from __future__ import annotations

import json

import pytest

from kestrel.domain.models import EmployeeStatus
from kestrel.domain.policy_engine import Evaluation, RequestSignals, evaluate
from kestrel.mcp_server.tools import policy_check_view
from kestrel.orchestration.policy_check import PolicyCheckError, evaluation_from_view
from tests.factories import TODAY, asset, confirmed_fault, employee, entitlements, line, request

ENT = entitlements()


def through_json(evaluation: Evaluation) -> Evaluation:
    wire = json.loads(policy_check_view(evaluation).model_dump_json())
    return evaluation_from_view(wire, ENT)


CASES = {
    "approve": (request(line("MON-27")), {}, [asset("LAP-16-PERF"), asset("MON-27")]),
    "deny_refresh": (request(line("LAP-16-PERF", replacement=True)), {}, [asset("LAP-16-PERF")]),
    "fault_replacement": (
        request(line("LAP-16-PERF", replacement=True)),
        {},
        [asset("LAP-16-PERF", faults=(confirmed_fault(),))],
    ),
    "off_catalogue": (
        request(line(None, description="GPU rig"), justification="ML study"),
        {},
        [],
    ),
    "over_limit": (request(line("MON-27", 3), justification="Trading desk"), {}, []),
    "multi_item": (request(line("MON-27"), line("WKS-GPU")), {}, [asset("MON-27")]),
    "inactive": (request(line("MON-27")), {"status": EmployeeStatus.INACTIVE}, []),
}


@pytest.mark.parametrize("name", CASES)
def test_round_trip(name: str) -> None:
    req, emp, assets = CASES[name]
    evaluation = evaluate(req, employee(**emp), assets, ENT, TODAY)

    assert through_json(evaluation) == evaluation


def test_round_trip_with_signals() -> None:
    evaluation = evaluate(
        request(line("MON-27")), employee(), [], ENT, TODAY, RequestSignals(manipulation=True)
    )

    assert through_json(evaluation) == evaluation


def test_an_item_the_catalogue_does_not_have_is_refused() -> None:
    wire = json.loads(
        policy_check_view(
            evaluate(request(line("MON-27")), employee(), [], ENT, TODAY)
        ).model_dump_json()
    )
    wire["lines"][0]["item_id"] = "NOT-AN-ITEM"

    with pytest.raises(PolicyCheckError):
        evaluation_from_view(wire, ENT)


def test_a_malformed_view_is_refused() -> None:
    with pytest.raises(PolicyCheckError):
        evaluation_from_view({"outcome": "approve"}, ENT)
