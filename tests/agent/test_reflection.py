"""The code's checks on a proposal, and reading the critic's verdict."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kestrel.agent.reflection import Malformed, parse_critique, parse_draft, plain
from kestrel.domain.models import EscalationReason, Outcome

VALID = frozenset({"EQ-3.1", "EQ-5.1"})


def raw(**overrides: Any) -> dict[str, Any]:
    return {
        "outcome": "approve",
        "clauses": ["EQ-3.1"],
        "reasons": [],
        "why": "In the bundle.",
        "next_step": "None needed.",
        "rationale": "The check approves it.",
        **overrides,
    }


def test_a_sound_proposal_is_read() -> None:
    draft = parse_draft(raw(clauses=["EQ-3.1", "EQ-9.9", "EQ-3.1"]), VALID)

    assert draft.outcome is Outcome.APPROVE
    assert draft.clauses == ("EQ-3.1",) and draft.dropped == ("EQ-9.9",)


def test_reasons_are_kept_only_on_an_escalation() -> None:
    escalate = parse_draft(raw(outcome="escalate", reasons=["off_catalogue"]), VALID)
    approve = parse_draft(raw(reasons=["off_catalogue"]), VALID)

    assert escalate.reasons == (EscalationReason.OFF_CATALOGUE,)
    assert approve.reasons == ()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"extra": "x"}, "Unknown fields"),
        ({"outcome": "answer"}, "outcome must be"),
        ({"outcome": "maybe"}, "outcome must be"),
        ({"clauses": "EQ-3.1"}, "must be lists"),
        ({"reasons": ["not_a_reason"]}, "reasons must be from"),
        ({"reasons": ["flagged_for_review"]}, "reasons must be from"),
        ({"reasons": ["engine_disagreement"]}, "reasons must be from"),
        ({"outcome": "escalate", "reasons": []}, "at least one reason"),
        ({"why": "**  **"}, "not empty: why"),
        ({"rationale": 7}, "not empty: rationale"),
    ],
)
def test_a_malformed_proposal_is_refused_with_a_usable_message(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(Malformed, match=message):
        parse_draft(raw(**changes), VALID)


def test_a_missing_outcome_is_refused() -> None:
    proposal = raw()
    del proposal["outcome"]

    with pytest.raises(Malformed, match="outcome must be"):
        parse_draft(proposal, VALID)


def test_the_critic_verdict_is_read_as_plain_text() -> None:
    critique = parse_critique(
        json.dumps(
            {"verdict": "revise", "problems": ["**Bad** clause", ""], "feedback": "<b>x</b>"}
        )
    )

    assert not critique.accept
    assert critique.problems == ("Bad clause",)
    assert critique.feedback == "x"


@pytest.mark.parametrize(
    "text",
    ["not json", "[]", json.dumps({"verdict": "maybe", "problems": [], "feedback": ""}), "{}"],
)
def test_an_unreadable_verdict_is_malformed(text: str) -> None:
    with pytest.raises(Malformed):
        parse_critique(text)


def test_plain_strips_markup_links_and_caps_the_length() -> None:
    text = "See [the policy](https://x.example) at https://y.example <i>now</i> " + "z" * 500

    result = plain(text)

    assert "http" not in result and "<" not in result and "[" not in result
    assert result.startswith("See the policy at now") and len(result) == 400
    assert plain(None) == ""
