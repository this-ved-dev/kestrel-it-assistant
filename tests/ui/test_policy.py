"""The Policy page: the sections the signed-in employee may see (brief 4.2, citations).

- Sections come from the API, filtered by the employee's HR record (ADR 0010), grouped by
  document, with the section ID as each heading's anchor. Section text is plain text.
- Citation chips open the page with ``?section=<ID>``, which shows that section first.
- A restricted section looks exactly like one that doesn't exist.
"""

from __future__ import annotations

from typing import Any

from streamlit.testing.v1 import AppTest

from app.api_client import ApiClient
from app.session import API_KEY
from tests.api.conftest import Api
from tests.api.test_read_routes import DANA, PRIYA
from tests.api.test_reference_conversations import golden, quote_section
from tests.orchestration.test_conversation_graph import routed
from tests.ui.conftest import MAIN, Sent, say, sign_in, texts

PAGE = "views/policy.py"
EXECUTIVE = "EX-1.1"


def open_policy(ui: AppTest, employee_id: str, section: str | None = None) -> AppTest:
    sign_in(ui, employee_id)
    if section is not None:
        ui.query_params["section"] = section
    ui.switch_page(PAGE).run()
    assert not ui.exception, ui.exception
    return ui


def anchors(ui: AppTest) -> list[str]:
    return [s.proto.anchor for s in ui.subheader if s.proto.anchor]


def page_view(ui: AppTest) -> list[tuple[str, Any]]:
    """What the page shows, element by element, for comparing two runs."""
    found: list[tuple[str, Any]] = []
    for kind in ("title", "header", "subheader", "text", "info", "warning", "error", "caption"):
        found += [(kind, e.value) for e in getattr(ui, kind)]
    return found


def test_the_sections_grouped_by_document_with_section_ids_as_anchors(ui: AppTest) -> None:
    open_policy(ui, PRIYA)

    assert "Kestrel Analytics: IT Equipment Standard" in [h.value for h in ui.header]
    assert {"EQ-1.1", "EQ-4.1", "EQ-11.2"} <= set(anchors(ui))
    assert "EQ-4.1 Laptop refresh cycle" in [s.value for s in ui.subheader]
    assert any(t.startswith("This standard sets out the IT equipment") for t in texts(ui))
    assert EXECUTIVE not in anchors(ui)  # restricted for a standard employee


def test_the_executive_standard_for_it_staff(ui: AppTest) -> None:
    """Dana is the persona who may read the executive standard.

    The executive isn't a persona (ADR 0036); tests/api/test_read_routes.py still checks
    that the API serves it to him.
    """
    open_policy(ui, DANA)

    assert EXECUTIVE in anchors(ui)


def test_a_section_link_shows_that_section_first(ui: AppTest, sent: Sent) -> None:
    open_policy(ui, PRIYA, "EQ-4.1")

    first = ui.subheader[0]
    assert first.value == "EQ-4.1 Laptop refresh cycle"
    assert any(p.endswith("/policy/EQ-4.1") for p in sent.paths())
    assert anchors(ui).count("EQ-4.1") == 1  # one anchor per section


def test_a_restricted_section_looks_the_same_as_a_missing_one(ui: AppTest, api: Api) -> None:
    restricted = page_view(open_policy(ui, PRIYA, EXECUTIVE))
    assert any("isn't available" in i.value for i in ui.info)

    other = AppTest.from_file(MAIN, default_timeout=60)
    other.session_state[API_KEY] = ApiClient(api.client, token=lambda: api.token)
    missing = page_view(open_policy(other, PRIYA, "EX-9.9"))

    def without_the_id(view: list[tuple[str, Any]], section: str) -> list[tuple[str, Any]]:
        return [(kind, str(value).replace(section, "<id>")) for kind, value in view]

    assert without_the_id(restricted, EXECUTIVE) == without_the_id(missing, "EX-9.9")
    assert EXECUTIVE not in anchors(ui)
    assert not any(s.value.startswith(EXECUTIVE) for s in ui.subheader)


def test_a_malformed_section_id_is_not_sent_and_is_not_found(ui: AppTest, sent: Sent) -> None:
    open_policy(ui, PRIYA, "../requests")

    assert any("isn't available" in i.value for i in ui.info)
    assert not any("requests" in p for p in sent.paths())


def test_a_citation_chip_opens_its_section(ui: AppTest, api: Api) -> None:
    case = golden(1)
    clause = case["expected_clauses"][0]
    api.model.script("router", "router.v2", routed("policy_question"))
    api.model.responder = quote_section(clause)
    sign_in(ui, case["employee_id"])
    say(ui, case["turns"][0])
    [chip] = [p for p in ui.page_link if p.proto.query_string == f"section={clause}"]
    assert chip.proto.page == "policy"  # the Policy page's URL path

    ui.query_params["section"] = clause  # what following the chip's link does
    ui.switch_page(PAGE).run()

    assert not ui.exception
    assert ui.subheader[0].value.startswith(f"{clause} ")
    assert clause in anchors(ui)


def test_section_text_is_plain_text(ui: AppTest) -> None:
    open_policy(ui, PRIYA, "EQ-4.1")

    assert not ui.get("html")
    body = [t for t in texts(ui) if "refresh" in t.lower()]
    assert body  # the section's text is an st.text element, not Markdown


def test_the_page_asks_who_you_are_first(ui: AppTest, sent: Sent) -> None:
    ui.run()

    ui.switch_page(PAGE).run()

    assert any("sign in" in i.value.lower() for i in ui.info)
    assert sent.requests == []
