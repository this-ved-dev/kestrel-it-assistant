"""Grounded answers with the evidence check (ADR 0012): retrieve, ask once, check, answer.

The flow:

1. Retrieve under the employee's access filter (ADR 0010). If the no-answer rule says the
   passages don't support an answer, refuse without calling the model.
2. Ask the conversation role once with the evidence prompt (``grounded_answer.v3``):
   structured output with ``answerable`` and, per statement, a passage number and an
   exact quote.
3. Answer only if the model says yes and every quote is in the passage it names.
   Otherwise give the not-found sentence. A model error also gives the not-found sentence.

The ``grounded_answer`` span records the outcome, the reason for any refusal, the evidence
problems and the cited section codes. The question and answer text are left out when the
request is sensitive (``sensitive_content()``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from opentelemetry import trace

from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMError, LLMResult
from kestrel.domain.prompts import PromptTemplate
from kestrel.domain.retrieval import Candidate, GroundedAnswer, RetrievalResult
from kestrel.ports.models import ModelProvider
from kestrel.ports.retrieval import PolicyRetriever
from kestrel.retrieval.generation import NOT_FOUND_ANSWER, evidence_prompt, read_evidence
from kestrel.telemetry.llm import traced_complete
from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, content_allowed

_tracer = trace.get_tracer(__name__)

type Refusal = Literal[
    "retrieval_unknown_employee",
    "retrieval_no_passages",
    "retrieval_below_threshold",
    "model_error",
    "malformed_output",
    "model_not_answerable",
    "evidence_failed",
]


@dataclass(frozen=True)
class AnswerOutcome:
    """One question answered or refused, with what led there.

    Attributes:
        answer: What the employee sees, read back against the passages.
        retrieval: The retrieval result the answer rests on.
        refusal: Why it was refused, or None if it was answered.
        llm: The model call, or None if none was made (or it failed).
        cost_usd: The model call's cost at the configured prices.
    """

    answer: GroundedAnswer
    retrieval: RetrievalResult
    refusal: Refusal | None
    llm: LLMResult | None
    cost_usd: float

    @property
    def answered(self) -> bool:
        """True if the employee gets an evidence-checked answer."""
        return self.refusal is None


@dataclass(frozen=True)
class GroundedAnswerer:
    """Answers policy questions from retrieved passages, only with checked evidence."""

    retriever: PolicyRetriever
    provider: ModelProvider
    call: CallSettings
    prices: Prices
    template: PromptTemplate

    def answer(self, question: str, employee_id: str, profile: str) -> AnswerOutcome:
        """Answer the employee's question from the passages they may see.

        Raises:
            KeyError: If the retrieval profile is unknown.
        """
        allowed = content_allowed()
        with _tracer.start_as_current_span("grounded_answer") as span:
            span.set_attributes(
                {
                    "openinference.span.kind": "CHAIN",
                    REDACTED_ATTRIBUTE: not allowed,
                    "kestrel.prompt.template_id": self.template.template_id,
                    "kestrel.prompt.template_version": self.template.version,
                    "kestrel.retrieval.profile": profile,
                }
            )
            if allowed:
                span.set_attribute("input.value", question)
            outcome = self._answer(question, employee_id, profile)
            _record(span, outcome, allowed)
            return outcome

    def _answer(self, question: str, employee_id: str, profile: str) -> AnswerOutcome:
        retrieval = self.retriever.retrieve(question, employee_id, profile)
        if not retrieval.supported:
            reason: Refusal = f"retrieval_{retrieval.reason or 'no_passages'}"  # type: ignore[assignment]
            return _refused(retrieval, reason)
        passages: Sequence[Candidate] = retrieval.passages
        try:
            llm, cost = traced_complete(
                self.provider,
                evidence_prompt(question, passages, self.template),
                self.call,
                self.prices,
            )
        except LLMError:
            return _refused(retrieval, "model_error")
        answer = read_evidence(llm.text, passages)
        return AnswerOutcome(
            answer=answer,
            retrieval=retrieval,
            refusal=_refusal(answer),
            llm=llm,
            cost_usd=cost,
        )


def _refusal(answer: GroundedAnswer) -> Refusal | None:
    if not answer.no_answer:
        return None
    if answer.problems == ("malformed_output",):
        return "malformed_output"
    if answer.problems == ("model_not_answerable",):
        return "model_not_answerable"
    return "evidence_failed"


def _refused(retrieval: RetrievalResult, refusal: Refusal) -> AnswerOutcome:
    answer = GroundedAnswer(
        text=NOT_FOUND_ANSWER,
        citations=(),
        invalid_citations=(),
        not_found=True,
        uncited=False,
    )
    return AnswerOutcome(answer, retrieval, refusal, llm=None, cost_usd=0.0)


def _record(span: trace.Span, outcome: AnswerOutcome, allowed: bool) -> None:
    answer = outcome.answer
    span.set_attribute("kestrel.answer.answered", outcome.answered)
    if outcome.refusal:
        span.set_attribute("kestrel.answer.refusal", outcome.refusal)
    span.set_attribute("kestrel.answer.problems", list(answer.problems))
    span.set_attribute("kestrel.answer.citations", [c.section_code for c in answer.citations])
    if answer.model_answerable is not None:
        span.set_attribute("kestrel.answer.model_answerable", answer.model_answerable)
    span.set_attribute("kestrel.cost_usd", outcome.cost_usd)
    if allowed:
        span.set_attribute("output.value", answer.text)
