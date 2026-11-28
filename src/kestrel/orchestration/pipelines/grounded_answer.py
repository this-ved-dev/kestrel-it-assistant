"""Grounded answer: policy questions answered from retrieved passages with checked evidence.

It wraps ``GroundedAnswerer`` (ADR 0012): retrieval under the employee's access filter, one
model call, and an answer only when every quote is in the passage it names. A refusal is
still a Policy answer card, with the fixed not-found sentence.
"""

from __future__ import annotations

from dataclasses import dataclass

from kestrel.domain.models import CardType, Outcome
from kestrel.orchestration.pipelines import PipelineResult
from kestrel.retrieval.answering import GroundedAnswerer

POLICY_PROFILE = "policy_for_role"  # ADR 0010: the role-filtered profile for questions


@dataclass(frozen=True)
class GroundedAnswerPipeline:
    """Answers one policy question."""

    answerer: GroundedAnswerer
    profile: str

    def run(self, question: str, *, employee_id: str) -> PipelineResult:
        """Answer the question for the employee the backend resolved."""
        outcome = self.answerer.answer(question, employee_id, self.profile)
        answer = outcome.answer
        answered = not answer.no_answer
        citations = answer.citations if answered else ()
        return PipelineResult(
            pipeline="grounded_answer",
            strategy="grounded",
            outcome=Outcome.ANSWER,
            card=CardType.POLICY_ANSWER,
            clauses=tuple(dict.fromkeys(c.section_code for c in citations)),
            text=answer.text,
            data={
                "answered": answered,
                "refusal": outcome.refusal,
                "citations": [
                    {
                        "number": c.number,
                        "section_code": c.section_code,
                        "section_title": c.section_title,
                        "document": c.title,
                        "version": c.version,
                        "effective_date": c.effective_date,
                    }
                    for c in citations
                ],
            },
            cost_usd=outcome.cost_usd,
        )
