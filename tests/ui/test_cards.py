"""Rendering cards (brief, Cards in the chat): one ``AppTest`` per card, no API needed.

- Model text is plain text: Markdown, HTML and links in it never render.
- Citation chips link to the Policy page by section ID, only for sections in the corpus.
- A private case never shows clauses, links or buttons, even if a payload carried them.
- No card links a trace: the Activity panel shows a run's steps (ADR 0037).
- Every status has a text label and an icon, not colour alone.
- The renderer branches on ``card_schema_version``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from kestrel.api.cards import CARD_SCHEMA_VERSION
from kestrel.domain.models import CardType

ROOT = Path(__file__).resolve().parents[2]
POLICY = str(ROOT / "app" / "views" / "policy.py")
HOSTILE = (
    "**Approved** <script>alert('x')</script> <b>bold</b> "
    "[click here](https://evil.example/steal) https://evil.example :red[alarm] # Heading"
)


def show(payload, policy):  # an AppTest script: no annotations
    """The AppTest script: render one card on a page next to the Policy page."""
    import streamlit as st

    from app.components.cards import CardView, render_card

    def body():
        sections = {"EQ-4.1": "Laptop refresh", "EQ-3.1": "Engineering bundle"}
        view = CardView(key="c1", sections=sections, policy_page=policy)
        render_card(payload, view)

    st.navigation([st.Page(body, title="Assistant", default=True), st.Page(policy)]).run()


def render(payload: dict[str, Any]) -> AppTest:
    app = AppTest.from_function(show, args=(payload, POLICY), default_timeout=30)
    app.run()
    assert not app.exception, app.exception
    return app


def card(card_type: str, **fields: Any) -> dict[str, Any]:
    return {
        "card_schema_version": CARD_SCHEMA_VERSION,
        "type": card_type,
        "text": "Plain.",
        **fields,
    }


def visible(app: AppTest) -> str:
    """Everything a person could read, from every element kind that renders Markdown."""
    parts = [m.value for m in app.markdown] + [c.value for c in app.caption]
    parts += [s.value for s in app.subheader] + [b.label for b in app.button]
    return "\n".join(parts)


@pytest.mark.parametrize("card_type", [t.value for t in CardType])
def test_every_card_type_renders_with_a_text_status_label(card_type: str) -> None:
    app = render(card(card_type, status="approved", request_number="REQ0001001"))

    assert app.subheader, "every card has a header"
    assert any(":material/" in m.value and "badge" in m.value for m in app.markdown)


@pytest.mark.parametrize("card_type", ["policy_answer", "approved", "denied", "clarification"])
def test_model_text_is_shown_as_plain_text(card_type: str) -> None:
    app = render(card(card_type, text=HOSTILE, next_steps=[HOSTILE]))

    assert HOSTILE in [t.value for t in app.text]
    shown = visible(app)
    assert "evil.example" not in shown and "<script" not in shown and "**Approved**" not in shown
    assert not app.get("html") and not app.link_button


def test_employee_text_on_a_confirm_card_is_plain_text() -> None:
    line = {"item_id": "MON-27", "quantity": 1, "description": HOSTILE, "replacement": False}
    app = render(
        card("confirm_request", data={"lines": [line], "justification": HOSTILE, "delivery": None})
    )

    plain = [t.value for t in app.text]
    assert any(HOSTILE in t for t in plain)
    assert "evil.example" not in visible(app)


def test_citations_link_to_the_policy_page_by_section_id() -> None:
    app = render(card("approved", status="approved", clauses=["EQ-3.1", "EQ-4.1"]))

    links = [(p.value, p.proto.query_string) for p in app.page_link]
    assert links == [
        ("EQ-3.1 Engineering bundle", "section=EQ-3.1"),
        ("EQ-4.1 Laptop refresh", "section=EQ-4.1"),
    ]


def test_a_section_not_in_the_corpus_is_not_a_link() -> None:
    app = render(card("approved", status="approved", clauses=["EQ-99.9", "](https://x)"]))

    assert not app.page_link
    assert "https://x" not in visible(app)


def test_a_decided_card_links_no_trace() -> None:
    app = render(card("approved", status="approved", data={"trace_id": "ab" * 16}))

    assert not app.link_button
    assert "Approved" in visible(app)


def test_a_version_1_card_with_a_trace_link_is_shown_as_plain_text() -> None:
    old = {
        "card_schema_version": "1",
        "type": "approved",
        "text": "Approved.",
        "trace_url": "http://127.0.0.1:6006/redirects/traces/" + "ab" * 16,
    }

    app = render(old)

    assert any("newer version" in w.value for w in app.warning)
    assert not app.link_button and not app.button


def test_a_private_card_never_shows_a_trace_link() -> None:
    forged = card(
        "private_handoff",
        text="Someone from IT will contact you privately.",
        status="escalated",
        clauses=["EQ-4.1"],
        actions=[{"id": "view_request", "label": "View request"}],
    )

    app = render(forged)

    assert not app.link_button and not app.page_link and not app.button
    assert "traces" not in visible(app) + "\n".join(t.value for t in app.text)


def test_a_newer_schema_version_falls_back_to_plain_text() -> None:
    newer = {"card_schema_version": "3", "type": "approved", "headline": HOSTILE, "text": HOSTILE}

    app = render(newer)

    assert any("newer version" in w.value for w in app.warning)
    assert HOSTILE in [t.value for t in app.text]
    assert not app.button and not app.link_button


def test_a_multi_item_card_shows_one_row_per_item_with_its_outcome_and_clause() -> None:
    rows = [
        {
            "item_id": "MON-27",
            "name": "27-inch monitor",
            "quantity": 1,
            "description": "",
            "outcome": "approve",
            "clauses": ["EQ-3.1"],
            "reasons": [],
            "actions": [],
        },
        {
            "item_id": "LAP-14-STD",
            "name": "14-inch laptop",
            "quantity": 1,
            "description": "",
            "outcome": "deny",
            "clauses": ["EQ-4.1"],
            "reasons": ["refresh_not_due"],
            "actions": ["open_diagnostic_ticket"],
        },
    ]

    app = render(card("multi_item_outcome", status="denied", data={"rows": rows}))

    plain = [t.value for t in app.text]
    assert "1 x 27-inch monitor" in plain and "1 x 14-inch laptop" in plain
    badges = [m.value for m in app.markdown if "badge" in m.value]
    assert any("Approved" in b for b in badges) and any("Denied" in b for b in badges)
    assert [p.proto.query_string for p in app.page_link] == ["section=EQ-3.1", "section=EQ-4.1"]


def test_a_stale_card_says_so_and_its_actions_are_disabled() -> None:
    def stale(payload, policy):
        import streamlit as st

        from app.components.cards import CardView, render_card

        def body():
            view = CardView(
                key="c1",
                sections={},
                policy_page=policy,
                current=False,
                on_action=lambda action, values: None,
            )
            render_card(payload, view)

        st.navigation([st.Page(body, title="Assistant", default=True), st.Page(policy)]).run()

    actions = [
        {"id": i, "label": label} for i, label in [("submit", "Submit"), ("cancel", "Cancel")]
    ]
    payload = card("confirm_request", data={"lines": [], "delivery": "office"}, actions=actions)
    app = AppTest.from_function(stale, args=(payload, POLICY), default_timeout=30).run()

    assert any("out of date" in c.value for c in app.caption)
    assert app.button and all(b.disabled for b in app.button)
