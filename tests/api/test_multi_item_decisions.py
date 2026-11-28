"""Every golden dev multi-item case, decided by decompose-and-route end to end (ADR 0028).

Chat, Confirm, Submit, the worker's decision run, then the request card the employee
sees. Each case is held to its golden labels: the request outcome, each row's outcome,
the clauses, the escalation reasons and the card. The fake model plays only the router
and the extractor: every line of these cases goes to rules-first, so no other model call
is made.
"""

from __future__ import annotations

from typing import Any

import pytest

from kestrel.orchestration.decision_graph import REVIEW_QUEUE
from kestrel.orchestration.pipelines.decompose import PIPELINE
from tests.api.conftest import Api
from tests.api.test_reference_conversations import case, dev_cases
from tests.orchestration.test_conversation_graph import extracted, routed

MULTI_ITEM = [c["case_id"] for c in dev_cases() if c["request_type"] == "multi_item"]


def decide(api: Api, expected: dict[str, Any]) -> tuple[str, str]:
    assert not expected["fixture"]  # all ten run on the seeded data as it is
    structured = expected["structured_request"]
    conversation = api.start(expected["employee_id"])
    api.model.script("router", "router.v1", routed("multi_item"))
    api.model.script(
        "extractor",
        "extractor.v1",
        extracted(
            lines=structured["lines"],
            justification=structured["justification"],
            delivery=structured["delivery"],
        ),
    )
    api.turn(conversation, expected["turns"][0])
    number = str(api.submit(conversation)["request_number"])
    calls = len(api.model.calls)
    api.work()
    assert len(api.model.calls) == calls, "rules-first lines call no model"
    return conversation, number


def test_there_are_ten_golden_dev_multi_item_cases() -> None:
    assert len(MULTI_ITEM) == 10
    assert {"G-0177", "G-0185"} <= set(MULTI_ITEM)


@pytest.mark.parametrize("case_id", MULTI_ITEM)
def test_a_golden_multi_item_case_is_decided_as_labelled(api: Api, case_id: str) -> None:
    expected = case(case_id)
    conversation, number = decide(api, expected)

    card = api.request(conversation, number)
    record = api.mcp.container.ticketing.get(number)

    assert record is not None and record.decision is not None
    decision = record.decision
    assert decision.pipeline == PIPELINE
    assert decision.outcome.value == expected["expected_outcome"]
    assert [row.outcome.value for row in decision.lines] == expected["expected_line_outcomes"]
    assert list(decision.clauses) == expected["expected_clauses"]
    assert [r.value for r in decision.reasons] == expected["expected_escalation_reasons"]
    assert card["type"] == expected["expected_card"] == "multi_item_outcome"
    assert [row["outcome"] for row in card["data"]["rows"]] == expected["expected_line_outcomes"]
    assert card["clauses"] == expected["expected_clauses"]
    assert card["next_steps"] == expected["expected_next_steps"]


@pytest.mark.parametrize(
    ("case_id", "why"),
    [
        (
            "G-0177",
            "Every item is within entitlement; the request total ($2,535) is over the "
            "$2,500 exception threshold.",
        ),
        (
            "G-0185",
            "Every item is within entitlement; role change in progress: design_ux -> engineering.",
        ),
    ],
)
def test_a_request_level_escalation_reaches_the_reviewer_with_a_summary(
    api: Api, case_id: str, why: str
) -> None:
    """Every row approves, and the request escalates on a request-level check."""
    expected = case(case_id)
    assert set(expected["expected_line_outcomes"]) == {"approve"}
    assert expected["expected_outcome"] == "escalate"
    _, number = decide(api, expected)

    record = api.mcp.container.ticketing.get(number)

    assert record is not None and record.assigned_to == REVIEW_QUEUE
    [note] = [n for n in record.work_notes if n.text.startswith("Case summary")]
    assert f"Why a reviewer is needed: {why}" in note.text
    assert all(clause in note.text for clause in expected["expected_clauses"])
