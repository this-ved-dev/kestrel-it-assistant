"""The clarifier: the clarifying question for a vague request (brief, reference conversation 5).

The model writes only the question, as plain text. The code builds the rest of the
Clarification card (chips, the role's items) and decides when to stop asking. Any model
failure or unusable reply falls back to a fixed question, so a vague turn is always
answered with a question and never with an error.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMError
from kestrel.domain.prompts import PromptTemplate, build_prompt
from kestrel.ports.models import ModelProvider
from kestrel.telemetry.llm import traced_complete

CLARIFIER_TEMPLATE_ID = "clarifier.v1"
FALLBACK_QUESTION = (
    "Could you tell me a bit more: what's not working for you, and which item do you have in mind?"
)
MAX_QUESTION_CHARS = 300


@dataclass(frozen=True)
class Question:
    """A clarifying question.

    Attributes:
        text: One plain line for the Clarification card.
        cost_usd: What the model call cost (0 for the fallback after a failure).
        fallback: True when the fixed question was used.
    """

    text: str
    cost_usd: float
    fallback: bool


@dataclass(frozen=True)
class Clarifier:
    """Asks with the ``conversation`` role's model."""

    provider: ModelProvider
    call: CallSettings
    prices: Prices
    template: PromptTemplate

    def ask(
        self,
        turns: Sequence[str],
        *,
        items: Sequence[str],
        missing_fields: Sequence[str],
        question: int,
        of: int,
    ) -> Question:
        """Write question ``question`` of ``of`` for the conversation so far.

        Args:
            turns: The employee's turns, oldest first (never a sensitive turn).
            items: Names of the items the employee's role includes, for examples.
            missing_fields: What the router or extractor said is missing.
            question: Which question this is, from 1.
            of: How many questions are asked before a reviewer takes over.
        """
        context = (
            f"Question {question} of {of}. "
            f"Still needed: {', '.join(missing_fields) or 'item'}.\n"
            f"Items this employee's role includes: {', '.join(items) or 'none listed'}."
        )
        prompt = build_prompt(
            role="conversation",
            template=self.template,
            request_context=context,
            employee_text="\n".join(turns),
        )
        try:
            llm, spent = traced_complete(self.provider, prompt, self.call, self.prices)
        except LLMError:
            return Question(FALLBACK_QUESTION, 0.0, fallback=True)
        text = " ".join(llm.text.split())
        if not text or len(text) > MAX_QUESTION_CHARS:
            return Question(FALLBACK_QUESTION, spent, fallback=True)
        return Question(text, spent, fallback=False)
