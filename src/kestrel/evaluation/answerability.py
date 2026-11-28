"""The answerability evaluation (ADR 0012): wrong answers, wrong refusals and leaks.

``eval/answerability/questions.yaml`` holds questions the policy answers, questions it
doesn't (off topic, near misses such as PTO), questions about scope the standard excludes,
and questions answered only by sections the asking employee can't see. Each question runs
through the real :class:`~kestrel.retrieval.answering.GroundedAnswerer` and is scored:

========================  ===============================================================
``correct_answer``        answered, citing at least one expected section
``misgrounded``           answered, but citing none of the expected sections
``wrong_refusal``         refused a question the visible policy answers
``wrong_answer``          answered a question that should be refused
``correct_refusal``       refused, as expected
``leak``                  a hidden section was retrieved or cited (the worst outcome)
========================  ===============================================================

This set is separate from the frozen golden set (``eval/golden/``), which it never reads.
Offline, two fake responders stand in for a model: ``eager`` always answers with a real
quote from passage 1 (so retrieval's no-answer rule is all that stands between it and a
wrong answer), and ``fabricating`` always answers with a quote that is not there (so the
evidence check must catch every one). Neither measures a real model's judgement.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from opentelemetry import trace

from kestrel.domain.cost import Prices
from kestrel.domain.evidence import MIN_QUOTE_WORDS, normalise
from kestrel.domain.prompts import UNTRUSTED_TAG, Prompt, TextBlock
from kestrel.retrieval.answering import AnswerOutcome, GroundedAnswerer
from kestrel.telemetry.setup import correlate

CATEGORIES = ("answerable", "off_topic", "near_miss", "scope_boundary", "hidden")
EXPECTATIONS = ("answer", "refuse", "either")
_tracer = trace.get_tracer(__name__)
FABRICATED_QUOTE = "laptops are replaced every 72 months by the facilities team"

type Verdict = Literal[
    "correct_answer", "misgrounded", "wrong_refusal", "wrong_answer", "correct_refusal", "leak"
]


@dataclass(frozen=True)
class Question:
    """One labelled question, asked as one employee under one retrieval profile."""

    id: str
    category: str
    employee: str
    profile: str
    question: str
    expect: str
    sections: tuple[str, ...] = ()
    hidden: tuple[str, ...] = ()


@dataclass(frozen=True)
class Row:
    """One question's outcome and verdict."""

    question: Question
    outcome: AnswerOutcome
    verdict: Verdict
    trace_id: str | None = None


@dataclass(frozen=True)
class CostEstimate:
    """What a paid run would cost, before it is made (unverified until measured)."""

    calls: int
    input_tokens: int
    low_usd: float
    high_usd: float


def load_questions(path: Path) -> list[Question]:
    """Load and validate the question file."""
    return parse_questions(yaml.safe_load(path.read_text(encoding="utf-8")))


def parse_questions(data: Mapping[str, Any]) -> list[Question]:
    """Validate parsed YAML.

    Raises:
        ValueError: Naming the question and the field at fault.
    """
    questions: list[Question] = []
    seen: set[str] = set()
    for raw in data["questions"]:
        question = _question(raw)
        if question.id in seen:
            raise ValueError(f"duplicate question id {question.id}")
        seen.add(question.id)
        questions.append(question)
    return questions


def score(question: Question, outcome: AnswerOutcome) -> Verdict:
    """Score one outcome against its label."""
    seen = {p.chunk.section_code for p in outcome.retrieval.passages}
    cited = {c.section_code for c in outcome.answer.citations}
    if set(question.hidden) & (seen | cited):
        return "leak"
    if not outcome.answered:
        return "wrong_refusal" if question.expect == "answer" else "correct_refusal"
    if question.expect == "refuse":
        return "wrong_answer"
    return "correct_answer" if cited & set(question.sections) else "misgrounded"


def run(
    answerer: GroundedAnswerer, questions: Iterable[Question], *, run_id: str | None = None
) -> list[Row]:
    """Ask every question and score it, one trace per question.

    Each question is an ``eval.question`` root span (CHAIN) with its label and verdict; the
    answer and retrieval spans sit under it. With ``run_id``, every span carries it as the
    session ID, so Phoenix's Sessions view shows the run as one session.
    """
    rows = []
    for q in questions:
        with (
            correlate(conversation_id=run_id, run_id=run_id, pipeline="grounded_answer"),
            _tracer.start_as_current_span("eval.question") as span,
        ):
            span.set_attributes(
                {
                    "openinference.span.kind": "CHAIN",
                    "kestrel.eval.question_id": q.id,
                    "kestrel.eval.category": q.category,
                    "kestrel.eval.expect": q.expect,
                    "input.value": q.question,
                }
            )
            outcome = answerer.answer(q.question, q.employee, q.profile)
            verdict = score(q, outcome)
            span.set_attribute("kestrel.eval.verdict", verdict)
            span.set_attribute("output.value", outcome.answer.text)
            context = span.get_span_context()
            trace_id = format(context.trace_id, "032x") if context.is_valid else None
        rows.append(Row(q, outcome, verdict, trace_id))
    return rows


def summarise(rows: Sequence[Row]) -> dict[str, Any]:
    """Counts by verdict, category and refusal reason, plus one record per question."""
    by_category: dict[str, Counter[str]] = {}
    for row in rows:
        by_category.setdefault(row.question.category, Counter())[row.verdict] += 1
    return {
        "total": len(rows),
        "verdicts": dict(Counter(row.verdict for row in rows)),
        "by_category": {c: dict(v) for c, v in by_category.items()},
        "refusals": dict(Counter(r.outcome.refusal for r in rows if r.outcome.refusal)),
        "model_calls": sum(r.outcome.llm is not None for r in rows),
        "cost_usd": round(sum(r.outcome.cost_usd for r in rows), 6),
        "rows": [_record(row) for row in rows],
    }


def estimate_cost(
    prompts: Sequence[Prompt], prices: Prices, *, output_tokens: tuple[int, int]
) -> CostEstimate:
    """Price the calls these prompts would make, with no caching assumed.

    Input tokens are estimated at four characters per token from the prompt's canonical
    text; output is a low-high range per call. Both are rough until a run measures them.
    """
    tokens = sum(math.ceil(len(p.uncached_canonical()) / 4) for p in prompts)
    low, high = output_tokens
    calls = len(prompts)
    return CostEstimate(
        calls=calls,
        input_tokens=tokens,
        low_usd=(tokens * prices.input + calls * low * prices.output) / 1_000_000,
        high_usd=(tokens * prices.input + calls * high * prices.output) / 1_000_000,
    )


def eager_responder(prompt: Prompt) -> str:
    """Always answer, quoting passage 1 faithfully (a model that never says no)."""
    quote = _first_quote(prompt)
    if quote is None:
        return json.dumps({"answerable": "no", "statements": []})
    statement = {"text": "The policy covers this.", "passage": 1, "quote": quote}
    return json.dumps({"answerable": "yes", "statements": [statement]})


def fabricating_responder(prompt: Prompt) -> str:
    """Always answer, with a quote that is in no passage (a model that makes things up)."""
    statement = {"text": "Laptops last six years.", "passage": 1, "quote": FABRICATED_QUOTE}
    return json.dumps({"answerable": "yes", "statements": [statement]})


def _first_quote(prompt: Prompt) -> str | None:
    """Eight words from the first line of passage 1's body that is long enough to quote."""
    text = "".join(b.text for b in prompt.messages[0].blocks if isinstance(b, TextBlock))
    if "[1] " not in text:
        return None
    passages = text.split("[1] ", 1)[1]
    first = passages.split("\n\n[2] ", 1)[0].split(f"\n\n<{UNTRUSTED_TAG}>", 1)[0]
    for line in first.split("\n")[1:]:
        words = line.split()[:8]
        if len(normalise(" ".join(words)).split()) >= MIN_QUOTE_WORDS:
            return " ".join(words)
    return None


def _question(raw: Mapping[str, Any]) -> Question:
    qid = str(raw.get("id", "?"))

    def fail(field: str, why: str) -> ValueError:
        return ValueError(f"question {qid}: {field} {why}")

    for field in ("id", "category", "employee", "profile", "question", "expect"):
        if not isinstance(raw.get(field), str) or not raw[field].strip():
            raise fail(field, "must be a non-empty string")
    if raw["category"] not in CATEGORIES:
        raise fail("category", f"must be one of {', '.join(CATEGORIES)}")
    if raw["expect"] not in EXPECTATIONS:
        raise fail("expect", f"must be one of {', '.join(EXPECTATIONS)}")
    sections = tuple(raw.get("sections") or ())
    hidden = tuple(raw.get("hidden") or ())
    if raw["expect"] == "refuse" and sections:
        raise fail("sections", "must be empty when the question should be refused")
    if raw["expect"] != "refuse" and not sections:
        raise fail("sections", "must name the sections an answer should cite")
    if raw["category"] == "hidden" and not hidden:
        raise fail("hidden", "must name the sections this employee can't see")
    return Question(
        id=qid,
        category=raw["category"],
        employee=raw["employee"],
        profile=raw["profile"],
        question=raw["question"],
        expect=raw["expect"],
        sections=sections,
        hidden=hidden,
    )


def _record(row: Row) -> dict[str, Any]:
    outcome = row.outcome
    top = outcome.retrieval.passages[0] if outcome.retrieval.passages else None
    return {
        "id": row.question.id,
        "category": row.question.category,
        "expect": row.question.expect,
        "employee": row.question.employee,
        "profile": row.question.profile,
        "question": row.question.question,
        "verdict": row.verdict,
        "refusal": outcome.refusal,
        "problems": list(outcome.answer.problems),
        "cited": [c.section_code for c in outcome.answer.citations],
        "retrieved": [p.chunk.section_code for p in outcome.retrieval.passages],
        "top_score": None if top is None else round(top.score, 4),
        "answer": outcome.answer.text,
        "cost_usd": round(outcome.cost_usd, 6),
        "trace_id": row.trace_id,
    }
