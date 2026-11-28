"""The Review queue: reviewer cards and their actions (brief, Reviewer cards).

Cases reach the queue the way they do in production: requests driven through the real API
and worker (fake model, offline), as ``tests/api/test_read_routes.py`` does.

- Only an active reviewer gets the page, and the page handles the API's 403 itself.
- Work notes are plain text: the model wrote part of them.
- A private case shows only the employee's name, office and ID: no notes, summary or steps.
- The buttons are exactly the ``actions`` the item lists. Each works once, needs a reason,
  and a press the API refuses as out of date (409) changes nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.element_tree import Block

from app.api_client import ApiClient
from app.session import API_KEY, CONVERSATION_KEY, EMPLOYEE_KEY
from kestrel.api.cards import CARD_SCHEMA_VERSION
from tests.api.conftest import Api
from tests.api.test_read_routes import (
    AISHA,
    DANA,
    LENA,
    MARCUS,
    NOTE,
    PRIYA,
    SENSITIVE_WORDS,
    escalated_request,
    private_request,
)
from tests.api.test_reference_conversations import golden
from tests.orchestration.test_conversation_graph import extracted, routed
from tests.ui.conftest import Sent, sign_in, texts

ROOT = Path(__file__).resolve().parents[2]
PAGE = "views/review_queue.py"
PAGE_FILE = str(ROOT / "app" / PAGE)
TOM = "KES-1005"  # the other active reviewer
SESSION_KEY = "review_queue.session"  # the page's (reviewer, reviewer session ID)
TRACE = "http://127.0.0.1:6006/redirects/traces/" + "ab" * 16  # a forged, old-style link


def denial_request(api: Api) -> str:
    """Reference 3: a proposed denial waiting for sign-off. Returns the request number."""
    case = golden(3)
    conversation = api.start(case["employee_id"])
    line = {"item_id": "LAP-14-STD", "quantity": 1, "replacement": True, "description": ""}
    api.model.script("router", "router.v2", routed(case["request_type"]))
    api.model.script("extractor", "extractor.v3", extracted(lines=[line], justification=None))
    api.turn(conversation, case["turns"][0])
    number = str(api.submit(conversation)["request_number"])
    api.work()
    return number


def open_queue(ui: AppTest, employee_id: str = DANA) -> AppTest:
    sign_in(ui, employee_id)
    ui.switch_page(PAGE).run()
    assert not ui.exception, ui.exception
    return ui


def item(ui: AppTest, number: str) -> Block:
    """One request's reviewer card (the queue also holds this module's other cases)."""
    found = [
        block
        for block in ui.main.children.values()
        if isinstance(block, Block) and f"Request number: {number}" in [t.value for t in block.text]
    ]
    assert len(found) == 1, f"{number} is not on the queue once"
    return found[0]


def on_queue(ui: AppTest, number: str) -> bool:
    return f"Request number: {number}" in texts(ui)


def actions(ui: AppTest, number: str) -> list[Any]:
    """The review buttons for one request (their keys carry its number)."""
    return [b for b in ui.main.button if (b.key or "").startswith(f"queue:{number}:")]


def reason(ui: AppTest, number: str) -> Any:
    return ui.text_area(key=f"queue:{number}:note")


def reviews(sent: Sent, ui: AppTest) -> list[tuple[str, Any]]:
    """The reviews this page sent (from its own reviewer session)."""
    held = ui.session_state[SESSION_KEY] if SESSION_KEY in ui.session_state else ("", "-")  # noqa: SIM401  (AppTest state has no .get)
    mine = f"/v1/reviewer-sessions/{held[1]}/"
    return [
        (p, json.loads(b))
        for _, p, b in sent.requests
        if p.startswith(mine) and p.endswith("/review")
    ]


def rendered(ui: AppTest | Block) -> str:
    """Everything shown through an element that parses Markdown."""
    parts = [m.value for m in ui.markdown] + [c.value for c in ui.caption]
    parts += [s.value for s in ui.subheader] + [b.label for b in ui.button]
    parts += [e.value for e in ui.error] + [w.value for w in ui.warning]
    parts += [i.value for i in ui.info] + [s.value for s in ui.success]
    return "\n".join(parts)


# --- who may open it --------------------------------------------------------------------


def test_a_non_reviewer_running_the_page_gets_no_reviewer_session(api: Api, sent: Sent) -> None:
    """Defence in depth: the page refuses even if someone reached it without navigation."""
    app = AppTest.from_file(PAGE_FILE, default_timeout=60)
    app.session_state[API_KEY] = ApiClient(api.client, token=lambda: api.token)
    app.session_state[EMPLOYEE_KEY] = PRIYA
    app.session_state[CONVERSATION_KEY] = api.start(PRIYA)

    app.run()

    assert not app.exception
    assert any("reviewer" in e.value for e in app.error)
    assert "/v1/reviewer-sessions" not in sent.paths()
    assert not app.text_area


def mocked(route: Callable[[httpx.Request], httpx.Response]) -> ApiClient:
    return ApiClient(
        httpx.Client(transport=httpx.MockTransport(route), base_url="http://api"), token=lambda: "t"
    )


def run_page(client: ApiClient, employee_id: str = DANA) -> AppTest:
    app = AppTest.from_file(PAGE_FILE, default_timeout=60)
    app.session_state[API_KEY] = client
    app.session_state[EMPLOYEE_KEY] = employee_id
    app.session_state[CONVERSATION_KEY] = "c-1"
    app.run()
    assert not app.exception, app.exception
    return app


def test_the_apis_403_on_the_session_is_shown_and_stops_the_page() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "only an active reviewer"})

    app = run_page(mocked(route))

    assert any("reviewer" in e.value for e in app.error)
    assert not app.button and not app.text_area


def test_the_apis_403_on_the_queue_is_shown_and_stops_the_page() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/reviewer-sessions":
            return httpx.Response(201, json={"session_id": "s-1"})
        return httpx.Response(403, json={"detail": "only an active reviewer"})

    app = run_page(mocked(route))

    assert any("reviewer" in e.value for e in app.error)
    assert not app.button and not app.text_area


def test_an_unreachable_api_says_so() -> None:
    def route(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    app = run_page(mocked(route))

    assert any("can't be reached" in e.value for e in app.error)


def test_an_empty_queue_says_so(ui: AppTest) -> None:
    open_queue(ui)

    assert any("nothing waiting" in i.value.lower() for i in ui.info)


# --- the reviewer cards -----------------------------------------------------------------


def test_a_case_summary_shows_the_case_and_offers_its_actions(ui: AppTest, api: Api) -> None:
    _, number = escalated_request(api)

    open_queue(ui)

    box = item(ui, number)
    shown = [t.value for t in box.text]
    assert [s.value for s in box.subheader][0] == "Case summary"
    assert "Summary: Request still unclear after clarification" in shown
    assert "Proposed outcome: Escalate to a reviewer" in shown
    assert any("Lena Fischer" in t and LENA in t for t in shown)
    assert any("KA-0009" in t for t in shown)  # current equipment
    assert "section=EQ-11.2" in [p.proto.query_string for p in box.page_link]
    assert not box.link_button  # ADR 0037: Show steps instead of a trace link
    assert [b.label for b in actions(ui, number)] == ["Approve", "Deny"]
    assert reason(ui, number)


def test_show_steps_opens_the_cases_decision_run(ui: AppTest, api: Api, sent: Sent) -> None:
    _, number = escalated_request(api)
    open_queue(ui)

    ui.toggle(key=f"steps:queue:{number}").set_value(True).run()

    assert not ui.exception
    assert sent.activity_reads()[-1].endswith(f"/requests/{number}/activity")
    assert "/reviewer-sessions/" in sent.activity_reads()[-1]
    box = item(ui, number)
    assert any(e.label.startswith(f"Decision run · {number}") for e in box.expander)
    assert any(t.value.startswith("⏳ Waiting for a reviewer") for t in box.text)


def test_a_denial_sign_off_offers_confirm_and_overturn(ui: AppTest, api: Api) -> None:
    number = denial_request(api)

    open_queue(ui)

    box = item(ui, number)
    assert [s.value for s in box.subheader][0] == "Denial sign-off"
    assert "Proposed outcome: Deny" in [t.value for t in box.text]
    assert any("Marcus Bell" in t.value and MARCUS in t.value for t in box.text)
    assert [b.label for b in actions(ui, number)] == ["Confirm denial", "Overturn"]


def test_work_notes_with_markdown_html_and_links_are_literal_text(ui: AppTest, api: Api) -> None:
    _, number = escalated_request(api)
    api.mcp.container.ticketing.add_work_note(number, "kestrel-agent", NOTE)

    open_queue(ui)

    assert NOTE in [t.value for t in item(ui, number).text]
    shown = rendered(ui)
    assert "<script" not in shown and "javascript:" not in shown and "**Approve**" not in shown
    assert not ui.get("html")
    assert all("javascript" not in b.proto.url for b in ui.link_button)


def test_a_private_case_shows_only_how_to_contact_the_employee(ui: AppTest, api: Api) -> None:
    _, number = private_request(api)
    api.mcp.container.ticketing.add_work_note(number, "kestrel-agent", "Back injury, see GP.")

    open_queue(ui)

    box = item(ui, number)
    shown = [t.value for t in box.text]
    assert [s.value for s in box.subheader][0] == "Private case"
    assert any("Aisha Karim" in t and AISHA in t and "dublin" in t for t in shown)
    assert not box.link_button
    assert not any(t.startswith(("Summary:", "Proposed outcome:", "Equipment:")) for t in shown)
    everything = "\n".join([*shown, rendered(box)]).lower()
    assert "injury" not in everything and "see gp" not in everything
    page = "\n".join([*texts(ui), rendered(ui)]).lower()
    assert "injury" not in page and "see gp" not in page
    assert not any(word in everything for word in SENSITIVE_WORDS)
    assert [b.label for b in actions(ui, number)] == ["Approve", "Deny"]  # what the API lists


def test_a_private_case_ignores_notes_and_a_trace_even_if_a_payload_carried_them() -> None:
    card = {
        "card_schema_version": CARD_SCHEMA_VERSION,
        "type": "private_handoff",
        "text": "Someone from IT will contact you privately.",
        "request_number": "REQ-000009",
        "status": "escalated",
    }
    item = {
        "request_number": "REQ-000009",
        "status": "escalated",
        "review_kind": "private_case",
        "waiting_for_review": True,
        "own_request": False,
        "summary": "Back injury",
        "proposed_outcome": "escalate",
        "employee": {
            "employee_id": AISHA,
            "name": "Aisha Karim",
            "office": "dublin",
            "title": "Data Scientist",
        },
        "equipment": [{"asset_tag": "KA-0042", "model": "Laptop"}],
        "card": card,
        "work_notes": [{"at": "2026-11-27", "author": "kestrel-agent", "text": "physio says"}],
        "trace_url": TRACE,
        "actions": [],
    }

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/reviewer-sessions":
            return httpx.Response(201, json={"session_id": "s-1"})
        return httpx.Response(
            200, json={"card_schema_version": CARD_SCHEMA_VERSION, "requests": [item]}
        )

    app = run_page(mocked(route))

    everything = "\n".join([*texts(app), rendered(app)])
    assert "Aisha Karim" in everything and AISHA in everything
    assert "injury" not in everything.lower() and "physio" not in everything
    assert "KA-0042" not in everything and "Data Scientist" not in everything
    assert not app.link_button and not app.toggle  # no trace link, no Show steps


def test_a_reviewers_own_request_has_no_actions(ui: AppTest, api: Api) -> None:
    _, number = escalated_request(api, DANA)

    open_queue(ui)

    box = item(ui, number)
    assert actions(ui, number) == [] and not box.button and not box.text_area
    assert any("your own request" in c.value for c in box.caption)


# --- acting on a case -------------------------------------------------------------------


def test_an_action_needs_a_reason(ui: AppTest, api: Api, sent: Sent) -> None:
    _, number = escalated_request(api)
    open_queue(ui)

    [approve] = [b for b in actions(ui, number) if b.label == "Approve"]
    approve.click().run()

    assert reviews(sent, ui) == []
    assert any("reason" in e.value.lower() for e in ui.error)
    assert [b.label for b in actions(ui, number) if not b.disabled] == ["Approve", "Deny"]


def test_an_action_is_sent_once_with_its_reason_then_the_queue_refreshes(
    ui: AppTest, api: Api, sent: Sent
) -> None:
    _, number = escalated_request(api)
    open_queue(ui)
    reason(ui, number).input("Confirmed with the manager: a second monitor.").run()

    [approve] = [b for b in actions(ui, number) if b.label == "Approve"]
    approve.click().run()
    assert any(number in s.value and "Approved" in s.value for s in ui.success)
    assert not on_queue(ui, number)  # decided: off the queue
    # A replay of the same press from the page as it was (a stale tab, a double click).
    # AppTest re-reads the old reason box from Session State, so it's put back first.
    ui.session_state[f"queue:{number}:note"] = "Confirmed with the manager: a second monitor."
    ui.session_state[f"steps:queue:{number}"] = False
    approve.click().run()

    assert not ui.exception
    assert reviews(sent, ui) == [
        (
            f"/v1/reviewer-sessions/{ui.session_state[SESSION_KEY][1]}/requests/{number}/review",
            {"action": "approve", "note": "Confirmed with the manager: a second monitor."},
        )
    ]
    record = api.mcp.container.ticketing.get(number)
    assert record is not None and record.status.value == "approved"


def test_signing_off_a_denial_from_the_queue(ui: AppTest, api: Api, sent: Sent) -> None:
    number = denial_request(api)
    open_queue(ui)
    reason(ui, number).input("Asset is 3 years 2 months; no faults.").run()

    [confirm] = [b for b in actions(ui, number) if b.label == "Confirm denial"]
    confirm.click().run()

    assert [body["action"] for _, body in reviews(sent, ui)] == ["sign_off"]
    record = api.mcp.container.ticketing.get(number)
    assert record is not None and record.status.value == "denied"
    assert any(number in s.value and "Denied" in s.value for s in ui.success)


def test_a_case_another_reviewer_decided_is_stale(ui: AppTest, api: Api, sent: Sent) -> None:
    _, number = escalated_request(api)
    open_queue(ui)
    reason(ui, number).input("Not covered by the standard.").run()
    tom = api.reviewer(TOM)
    assert api.review(tom, number, "approve", "Approved by Tom.").status_code == 200

    [deny] = [b for b in actions(ui, number) if b.label == "Deny"]
    deny.click().run()

    assert [body["action"] for _, body in reviews(sent, ui)] == ["deny"]
    assert any("out of date" in w.value for w in ui.warning)
    record = api.mcp.container.ticketing.get(number)
    assert record is not None and record.status.value == "approved"  # Tom's decision stands
    assert not on_queue(ui, number)
