"""The Activity routes: a run's steps, for the employee and the reviewer (ADR 0037).

Spans reach the container's trace store through the same redacting, storing exporter
each process uses (``tests.live_mcp.store_spans_in``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kestrel.orchestration.pipelines.guarded_handoff import SENSITIVE_TEXT
from tests.api.conftest import Api
from tests.api.test_reference_conversations import golden
from tests.orchestration.react_script import script_aisha
from tests.orchestration.test_conversation_graph import extracted, routed

ROOT = Path(__file__).resolve().parents[2]
PRIYA, MARCUS, AISHA, LENA, DANA = "KES-1001", "KES-1002", "KES-1003", "KES-1006", "KES-1004"


def titles(run: dict[str, Any]) -> list[str]:
    return [s["title"] for s in run["steps"]]


def approved(api: Api) -> tuple[str, str]:
    """Reference 2, Priya's second monitor approved by rules-first: (conversation, number)."""
    case = golden(2)
    conversation = api.start(case["employee_id"])
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v3", extracted())
    api.turn(conversation, case["turns"][0])
    number = api.submit(conversation)["request_number"]
    api.work()
    return conversation, number


def test_a_conversation_shows_its_turn_its_submit_and_the_decision_run(api: Api) -> None:
    conversation, number = approved(api)

    response = api.activity(conversation)

    assert response.status_code == 200, response.text
    runs = response.json()["runs"]
    assert [r["label"] for r in runs] == ["Turn", "Submit", "Decision run"]
    turn, submit, decision = runs
    assert titles(turn)[:2] == ["Routed as in_bundle_request", "Model call: router"]
    assert "Model call: extractor" in titles(turn) and "get_my_profile" in titles(turn)
    assert titles(submit) == ["create_equipment_request"]
    assert decision["request_number"] == number and not decision["running"]
    assert titles(decision) == [
        "get_request_context",
        "mark_checking_policy",
        "check_policy",
        "Policy gate: approve",
        "record_decision",
    ]
    gate = dict(map(tuple, decision["steps"][3]["facts"]))
    assert gate["Final"] == "approve" and gate["Clauses"] == "EQ-3.1, EQ-5.1"
    check = decision["steps"][2]
    assert json.loads(check["input"]) == {"request_number": number}
    assert "employee.active" in check["output"]


def test_a_model_step_shows_tokens_and_cost_and_no_prompt_text(api: Api) -> None:
    conversation, _ = approved(api)

    runs = api.activity(conversation).json()["runs"]

    model = next(s for s in runs[0]["steps"] if s["title"] == "Model call: extractor")
    facts = dict(map(tuple, model["facts"]))
    assert facts["Model"] == "claude-haiku-4-5" and facts["Prompt"] == "extractor.v3"
    assert {"Tokens in", "Tokens out", "Cost"} <= set(facts)
    assert model["input"] is None and model["output"] is None
    template = (ROOT / "prompts" / "extractor.v3.md").read_text(encoding="utf-8")
    first_line = next(line for line in template.splitlines() if len(line) > 40)
    assert first_line not in json.dumps(runs)


def test_a_react_run_shows_each_model_turn_and_the_tools_it_asked_for(api: Api) -> None:
    case = golden(4)
    conversation = api.start(case["employee_id"])
    request = case["structured_request"]
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script(
        "extractor",
        "extractor.v3",
        extracted(lines=request["lines"], justification=request["justification"]),
    )
    script_aisha(api.model)
    api.turn(conversation, case["turns"][0])
    number = api.submit(conversation)["request_number"]
    api.work()

    runs = api.activity(conversation, number).json()["runs"]

    [decision] = runs
    found = titles(decision)
    assert "Model call: decider, step 1" in found and "Model call: critic, step 2" in found
    assert "get_requester_entitlements (asked for by the model)" in found
    assert "Waiting for a reviewer" in found and "add_work_note" in found
    assert "Thought:" not in json.dumps(runs)


def test_a_private_hand_off_shows_only_the_marker(api: Api) -> None:
    case = golden(6)
    conversation = api.start(case["employee_id"])
    card = api.turn(conversation, case["turns"][0])
    assert card["text"] == SENSITIVE_TEXT
    api.work()

    runs = api.activity(conversation).json()["runs"]

    assert [r["label"] for r in runs] == ["Turn", "Decision run"]
    for run in runs:
        assert run["private"] and titles(run) == ["Handed off privately"]
    text = json.dumps(runs).lower()
    assert "injury" not in text and "physio" not in text
    assert api.activity(conversation, card["request_number"]).json()["runs"][0]["private"]


def test_a_request_is_shown_only_to_its_employee(api: Api) -> None:
    _, number = approved(api)
    marcus = api.start(MARCUS)

    assert api.activity(marcus, number).status_code == 404
    assert api.activity(marcus, "REQ-999999").status_code == 404
    assert api.activity("no-such-conversation").status_code == 404


def test_another_conversations_turns_are_not_shown(api: Api) -> None:
    approved(api)
    other = api.start(PRIYA)  # the same employee, a new conversation

    assert api.activity(other).json()["runs"] == []


def test_polled_read_routes_are_never_stored(api: Api) -> None:
    conversation, number = approved(api)
    for _ in range(3):
        api.request(conversation, number)
    api.client.get(f"/v1/conversations/{conversation}/requests", headers=api.headers)

    stored = {s.name for s in api.mcp.container.traces.for_conversation(conversation)}

    assert "api.turn" in stored
    assert not stored & {"api.request", "api.requests", "api.start", "mcp.call get_my_request"}


def test_a_reviewer_sees_a_queued_requests_decision_run(api: Api) -> None:
    case = golden(3)
    conversation = api.start(case["employee_id"])
    line = {"item_id": "LAP-14-STD", "quantity": 1, "replacement": True, "description": ""}
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v3", extracted(lines=[line], justification=None))
    api.turn(conversation, case["turns"][0])
    number = api.submit(conversation)["request_number"]
    api.work()
    dana = api.reviewer(DANA)

    response = api.review_activity(dana, number)

    assert response.status_code == 200, response.text
    [run] = response.json()["runs"]
    assert "Policy gate: deny" in titles(run) and "Waiting for a reviewer" in titles(run)
    assert api.review_activity(dana, "REQ-999999").status_code == 404
    assert api.review_activity("no-such-session", number).status_code == 404

    api.review(dana, number, "sign_off", "Asset is 3 years 2 months; no faults.")

    labels = [r["label"] for r in api.activity(conversation, number).json()["runs"]]
    assert labels == ["Decision run", "Review"]
    assert api.review_activity(dana, number).status_code == 404  # no longer queued


def test_a_reviewer_sees_only_the_marker_for_a_private_case(api: Api) -> None:
    case = golden(6)
    conversation = api.start(case["employee_id"])
    number = api.turn(conversation, case["turns"][0])["request_number"]
    api.work()
    dana = api.reviewer(DANA)

    [run] = api.review_activity(dana, number).json()["runs"]

    assert run["private"] and titles(run) == ["Handed off privately"]
