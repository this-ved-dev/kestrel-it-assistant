"""The clarifier writes the clarifying question (brief, reference conversation 5).

The model provides only the question, as plain text (brief: "Code builds cards; the
model doesn't"). The code builds the rest of the Clarification card. A model failure or
an unusable reply falls back to a fixed question, so a vague turn always gets one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMUnavailableError
from kestrel.domain.prompts import TextBlock
from kestrel.orchestration.clarifier import (
    CLARIFIER_TEMPLATE_ID,
    FALLBACK_QUESTION,
    MAX_QUESTION_CHARS,
    Clarifier,
    Question,
)
from kestrel.prompting import load_template

ROOT = Path(__file__).resolve().parents[2]
CALL = CallSettings(deployment="claude-sonnet-5-5", effort="low", max_tokens=300)
PRICES = Prices(input=2.0, output=10.0, cache_write=2.5, cache_read=0.1)
QUESTION = "What isn't working for you at the moment, and is there an item you have in mind?"


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def clarifier(model: FakeModel) -> Clarifier:
    return Clarifier(
        provider=model,
        call=CALL,
        prices=PRICES,
        template=load_template(ROOT / "prompts", CLARIFIER_TEMPLATE_ID),
    )


def ask(clarifier: Clarifier, *turns: str) -> Question:
    return clarifier.ask(
        list(turns or ["I need better equipment."]),
        items=("14-inch laptop", "27-inch monitor"),
        missing_fields=("item",),
        question=1,
        of=2,
    )


def test_the_model_writes_the_question(clarifier: Clarifier, model: FakeModel) -> None:
    model.script("conversation", CLARIFIER_TEMPLATE_ID, FakeReply(QUESTION))

    question = clarifier.ask(
        ["I need better equipment."],
        items=("14-inch laptop", "27-inch monitor"),
        missing_fields=("item",),
        question=1,
        of=2,
    )

    assert question.text == QUESTION and not question.fallback
    assert question.cost_usd > 0
    [call] = model.calls
    assert call.prompt.role == "conversation" and call.prompt.output_schema is None
    (block,) = call.prompt.messages[0].blocks
    assert isinstance(block, TextBlock)
    assert "<employee_message>" in block.text and "I need better equipment." in block.text
    assert "14-inch laptop" in block.text and "Question 1 of 2" in block.text


def test_whitespace_is_collapsed_to_one_plain_line(clarifier: Clarifier, model: FakeModel) -> None:
    model.script("conversation", CLARIFIER_TEMPLATE_ID, FakeReply(f"  {QUESTION}\n\n  "))

    question = ask(clarifier)

    assert question.text == QUESTION


@pytest.mark.parametrize(
    "reply",
    [FakeReply(""), FakeReply("   "), FakeReply("x" * (MAX_QUESTION_CHARS + 1))],
    ids=["empty", "blank", "too long"],
)
def test_an_unusable_reply_falls_back(
    clarifier: Clarifier, model: FakeModel, reply: FakeReply
) -> None:
    model.script("conversation", CLARIFIER_TEMPLATE_ID, reply)

    question = ask(clarifier)

    assert question.text == FALLBACK_QUESTION and question.fallback


def test_a_model_failure_falls_back_and_costs_nothing(
    clarifier: Clarifier, model: FakeModel
) -> None:
    model.script("conversation", CLARIFIER_TEMPLATE_ID, LLMUnavailableError("down"))

    question = ask(clarifier)

    assert question.text == FALLBACK_QUESTION
    assert question.fallback and question.cost_usd == 0.0


def test_the_fallback_asks_what_the_brief_asks() -> None:
    """Reference 5: what's not working, and what item they have in mind."""
    assert "not working" in FALLBACK_QUESTION and "item" in FALLBACK_QUESTION
