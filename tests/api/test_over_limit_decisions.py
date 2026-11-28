"""Golden dev over-limit requests, decided by rules-first end to end (ADR 0035).

An item over the employee's limit, with a justification, is a judgement call: the gate
escalates it, and the reviewer gets a code-written case summary (ADR 0025). The fake
model plays only the router and the extractor: rules-first calls no model.
"""

from __future__ import annotations

import pytest

from kestrel.orchestration.decision_graph import REVIEW_QUEUE
from tests.api.conftest import Api
from tests.api.test_reference_conversations import case, dev_cases
from tests.orchestration.test_conversation_graph import extracted, routed

OVER_LIMIT = [
    c["case_id"]
    for c in dev_cases()
    if c["request_type"] == "over_limit_with_justification" and not c["fixture"]
]


def test_there_are_golden_dev_over_limit_cases_on_the_seeded_data() -> None:
    assert len(OVER_LIMIT) >= 4
    assert {"G-0143", "G-0152"} <= set(OVER_LIMIT)


@pytest.mark.parametrize("case_id", OVER_LIMIT)
def test_a_golden_over_limit_case_escalates_with_a_summary(api: Api, case_id: str) -> None:
    expected = case(case_id)
    structured = expected["structured_request"]
    conversation = api.start(expected["employee_id"])
    api.model.script("router", "router.v1", routed("over_limit_with_justification"))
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
    assert len(api.model.calls) == calls, "rules-first calls no model"

    card = api.request(conversation, number)
    record = api.mcp.container.ticketing.get(number)

    assert record is not None and record.decision is not None
    assert record.decision.pipeline == "rules_first"
    assert record.decision.outcome.value == expected["expected_outcome"] == "escalate"
    assert list(record.decision.clauses) == expected["expected_clauses"]
    assert [r.value for r in record.decision.reasons] == expected["expected_escalation_reasons"]
    assert card["type"] == expected["expected_card"]
    assert record.assigned_to == REVIEW_QUEUE
    [note] = [n for n in record.work_notes if n.text.startswith("Case summary")]
    assert "a business justification was given" in note.text
    assert all(clause in note.text for clause in expected["expected_clauses"])
