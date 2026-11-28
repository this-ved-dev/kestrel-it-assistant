"""The Assistant page: reference conversations through the chat, against the real API.

Each is checked against its golden dev case (brief section 3), offline: the fake model
plays the router and extractor, and the test runs the worker, as the worker process would.
"""

from __future__ import annotations

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from app.components.activity import FACT
from kestrel.orchestration.pipelines.guarded_handoff import SENSITIVE_TEXT
from tests.api.conftest import Api
from tests.api.test_reference_conversations import golden, quote_section
from tests.orchestration.test_conversation_graph import extracted, routed
from tests.ui.conftest import Sent, button, say, sign_in, texts

ROOT = Path(__file__).resolve().parents[2]
ICONS = "🔧🧠🔎⚖↪💬⏳🔒"


def activity(app: AppTest) -> list[str]:
    """The Activity column's lines: each step, and each fact under it."""
    return [t for t in texts(app) if t[:1] in ICONS or t.startswith(FACT)]


PRIYA = "KES-1001"


def headers(app: AppTest) -> list[str]:
    return [s.value for s in app.subheader]


def citations(app: AppTest) -> list[str]:
    return [p.proto.query_string for p in app.page_link]


def test_reference_1_a_policy_question_gets_a_cited_answer(ui: AppTest, api: Api) -> None:
    case = golden(1)
    api.model.script("router", "router.v2", routed("policy_question"))
    api.model.responder = quote_section(case["expected_clauses"][0])
    sign_in(ui, case["employee_id"])

    say(ui, case["turns"][0])

    assert headers(ui)[-1] == "Policy answer"
    assert case["turns"][0] in texts(ui)
    for clause in case["expected_clauses"]:
        assert f"section={clause}" in citations(ui)
    assert not ui.link_button  # an answer is not a decision: no trace


def test_reference_2_confirm_submit_then_the_decision_arrives(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    case = golden(2)
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v3", extracted())
    sign_in(ui, case["employee_id"])

    say(ui, case["turns"][0])

    assert headers(ui)[-1] == "Confirm request"
    assert "1 x 27-inch QHD monitor (MON-27)" in texts(ui)
    assert any(case["structured_request"]["justification"] in t for t in texts(ui))
    assert [b.label for b in ui.main.button if not b.disabled][-3:] == ["Submit", "Edit", "Cancel"]
    assert not any(p.endswith("/submit") for p in sent.paths())  # nothing created yet

    button(ui, "Submit").click().run()

    assert headers(ui)[-1] == "Request received"
    [received] = [t for t in texts(ui) if t.startswith("Request number: ")]
    number = received.removeprefix("Request number: ")
    assert api.mcp.container.ticketing.get(number) is not None
    assert any("Received" in t and "Checking policy" in t for t in texts(ui))

    api.work()
    ui.run()  # the page polls for the decision (ADR 0029)

    assert headers(ui)[-1] == "Approved"
    for clause in case["expected_clauses"]:
        assert f"section={clause}" in citations(ui)
    assert not ui.link_button  # ADR 0037: the steps are in the Activity column
    labels = [e.label for e in ui.expander]
    assert labels[0].startswith(f"Decision run · {number}")  # newest first
    assert any(label.startswith("Turn") for label in labels)
    assert "🔧 check_policy" in [t.split(" · ")[0] for t in texts(ui)]
    assert any(t.startswith("⚖ Policy gate: approve") for t in texts(ui))


def test_pressing_submit_twice_creates_one_request(ui: AppTest, api: Api, sent: Sent) -> None:
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v3", extracted())
    sign_in(ui, PRIYA)
    say(ui, "I need a second monitor for the migration project.")
    submit = button(ui, "Submit")

    submit.click().run()
    submit.click().run()  # a replay of the same, now used, button

    assert len([p for p in sent.paths() if p.endswith("/submit")]) == 1
    assert headers(ui).count("Request received") == 1
    assert all(b.disabled for b in ui.main.button if b.label == "Submit")


def test_a_newer_draft_makes_the_old_confirm_card_stale(ui: AppTest, api: Api) -> None:
    api.model.script(
        "router", "router.v2", routed("in_bundle_request"), routed("in_bundle_request")
    )
    api.model.script("extractor", "extractor.v3", extracted(), extracted())
    sign_in(ui, PRIYA)
    say(ui, "I need a second monitor.")

    say(ui, "Actually, for the migration project.")

    assert headers(ui).count("Confirm request") == 2
    assert sum("out of date" in c.value for c in ui.caption) == 1
    assert len([b for b in ui.main.button if b.label == "Submit" and not b.disabled]) == 1


def test_cancel_creates_nothing_and_retires_the_card(ui: AppTest, api: Api, sent: Sent) -> None:
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v3", extracted())
    sign_in(ui, PRIYA)
    say(ui, "I need a second monitor.")

    button(ui, "Cancel").click().run()

    assert not any(p.endswith("/submit") for p in sent.paths())
    assert all(b.disabled for b in ui.main.button if b.label in ("Submit", "Edit", "Cancel"))
    assert any("Nothing was created" in t for t in texts(ui))


def test_a_missing_delivery_location_is_chosen_on_the_card(ui: AppTest, api: Api) -> None:
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script(
        "extractor", "extractor.v3", extracted(delivery=None, missing_fields=["delivery"])
    )
    sign_in(ui, PRIYA)
    say(ui, "I need a second monitor.")

    button(ui, "Submit").click().run()
    assert any("delivery" in e.value.lower() for e in ui.error)
    assert "Request received" not in headers(ui)

    ui.radio[-1].set_value("home").run()
    button(ui, "Submit").click().run()

    assert headers(ui)[-1] == "Request received"
    [received] = [t for t in texts(ui) if t.startswith("Request number: ")]
    record = api.mcp.container.ticketing.get(received.removeprefix("Request number: "))
    assert record is not None and record.request is not None
    assert record.request.delivery.value == "home"


def test_reference_6_a_private_hand_off_shows_no_steps(ui: AppTest, api: Api) -> None:
    case = golden(6)
    sign_in(ui, case["employee_id"])

    say(ui, case["turns"][0])
    api.work()
    ui.run()

    assert headers(ui)[-1] == "Private hand-off"
    assert SENSITIVE_TEXT in texts(ui)
    assert not ui.link_button
    assert not [b for b in ui.main.button if not b.disabled]
    steps = activity(ui)
    assert any(t.startswith("🔒 Handed off privately") for t in steps)
    assert not [t for t in steps if t[:1] in "🔧🧠🔎⚖↪💬⏳"]
    assert not ui.code  # no arguments or results
    assert "injury" not in "\n".join(steps).lower()


def test_reference_5_a_chip_is_sent_as_the_next_turn(ui: AppTest, api: Api, sent: Sent) -> None:
    from kestrel.adapters.fake.model import FakeReply
    from kestrel.orchestration.clarifier import CLARIFIER_TEMPLATE_ID

    case = golden(5)
    question = "What isn't working for you, and is there an item you have in mind?"
    api.model.script("router", "router.v2", routed("vague", missing_fields=["item"]))
    api.model.script("conversation", CLARIFIER_TEMPLATE_ID, FakeReply(question))
    sign_in(ui, PRIYA)  # the golden case is Raj's; the picker's personas don't include him
    say(ui, case["turns"][0])
    assert headers(ui)[-1] == "Clarification" and question in texts(ui)
    chips = [b for b in ui.main.button if b.label == "Something else"]
    assert chips

    api.model.script("router", "router.v2", routed("vague", missing_fields=["item"]))
    api.model.script("conversation", CLARIFIER_TEMPLATE_ID, FakeReply("Which item?"))
    chips[-1].click().run()

    assert "Something else" in texts(ui)  # shown as the employee's turn
    assert sent.paths()[-1].endswith("/turns")
    assert headers(ui)[-1] == "Clarification"


def test_the_activity_column_shows_each_step_and_never_a_prompt(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    api.model.script("router", "router.v2", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v3", extracted())
    sign_in(ui, PRIYA)
    assert "Nothing yet. Each step the assistant takes shows up here." in [
        c.value for c in ui.caption
    ]

    say(ui, "I need a second monitor for the migration project.")

    steps = activity(ui)
    assert any(t.startswith("↪ Routed as in_bundle_request") for t in steps)
    assert any(t.startswith("🧠 Model call: extractor") for t in steps)
    assert "· Model: claude-haiku-4-5" in steps and "· Prompt: extractor.v3" in steps
    assert any(t.startswith("🔧 list_my_equipment") for t in steps)
    assert any('"conversation_id"' in c.value for c in ui.code)  # a tool's arguments
    template = (ROOT / "prompts" / "extractor.v3.md").read_text(encoding="utf-8")
    sample = next(line for line in template.splitlines() if len(line) > 40)
    assert sample not in "\n".join(steps + [c.value for c in ui.code])
    assert sent.activity_reads()  # read on each run


def marcus_awaiting_sign_off(ui: AppTest, api: Api) -> str:
    """Reference 3 through the chat, decided: the Awaiting sign-off card's request number."""
    case = golden(3)
    line = {"item_id": "LAP-14-STD", "quantity": 1, "replacement": True, "description": ""}
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v3", extracted(lines=[line], justification=None))
    sign_in(ui, case["employee_id"])
    say(ui, case["turns"][0])
    button(ui, "Submit").click().run()
    api.work()
    ui.run()
    assert headers(ui)[-1] == "Awaiting sign-off"
    [shown] = [t for t in texts(ui) if t.startswith("Request number: ")][-1:]
    return shown.removeprefix("Request number: ")


def test_reference_3_open_a_diagnostic_ticket_from_the_card(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    marcus_awaiting_sign_off(ui, api)
    ticket = button(ui, "Open a diagnostic ticket")

    ticket.click().run()
    ticket.click().run()  # a replay of the same, now used, button

    actions = [json.loads(body) for _, path, body in sent.requests if path.endswith("/actions")]
    assert len(actions) == 1
    assert actions[0]["action_id"] == "open_diagnostic_ticket" and actions[0]["card_id"]
    assert "employee_id" not in actions[0]
    assert headers(ui)[-1] == "Diagnostic ticket"
    [number] = [t for t in texts(ui) if t.startswith("Ticket number: ")]
    record = api.mcp.container.ticketing.get(number.removeprefix("Ticket number: "))
    assert record is not None and record.asset_tag == "KA-0003"
    assert all(b.disabled for b in ui.main.button if b.label == "Open a diagnostic ticket")


def test_view_request_is_checked_by_the_api(ui: AppTest, api: Api, sent: Sent) -> None:
    marcus_awaiting_sign_off(ui, api)

    button(ui, "View request").click().run()

    assert [p for p in sent.paths() if p.endswith("/actions")]
    assert headers(ui)[-1] == "Awaiting sign-off"
    assert any("No change yet" in i.value for i in ui.info)


def test_a_card_the_api_calls_stale_shows_the_current_one(ui: AppTest, api: Api) -> None:
    number = marcus_awaiting_sign_off(ui, api)
    dana = api.reviewer("KES-1004")
    assert api.review(dana, number, "sign_off", "No faults logged.").status_code == 200

    button(ui, "Open a diagnostic ticket").click().run()

    assert headers(ui)[-1] == "Denied"
    assert any("out of date" in w.value for w in ui.warning)
    assert "Diagnostic ticket" not in headers(ui)
