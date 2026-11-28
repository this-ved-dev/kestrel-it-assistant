"""Grounded answers: the prompt, and the evidence check on the reply (adapted from Week 6).

The prompt numbers the passages with lineage headers and puts the question inside the
untrusted-content delimiters after them. The model returns structured output
(``answerable`` plus a passage number and an exact quote per statement), and code answers
only when every quote is in the passage it names; anything else gives a fixed not-found
sentence. The instructions are ``prompts/grounded_answer.v3.md`` (its hash is its version).
"""

from __future__ import annotations

from collections.abc import Sequence

from kestrel.domain.evidence import (
    MalformedClaimError,
    evidence_problems,
    parse_claim,
    render_statements,
)
from kestrel.domain.prompts import Json, Prompt, PromptTemplate, build_prompt
from kestrel.domain.retrieval import Candidate, Citation, GroundedAnswer, Statement

EVIDENCE_TEMPLATE_ID = "grounded_answer.v3"
NOT_FOUND_ANSWER = "I couldn't find this in the Kestrel IT equipment policies."


#: Structured output for grounded_answer.v3. Strict: no other keys, every field required.
EVIDENCE_SCHEMA: dict[str, Json] = {
    "type": "object",
    "properties": {
        "answerable": {"type": "string", "enum": ["yes", "no"]},
        "statements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "passage": {"type": "integer"},
                    "quote": {"type": "string"},
                },
                "required": ["text", "passage", "quote"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["answerable", "statements"],
    "additionalProperties": False,
}


def evidence_prompt(
    question: str, passages: Sequence[Candidate], template: PromptTemplate
) -> Prompt:
    """The answer prompt: template, numbered passages, the question, and the evidence schema."""
    return build_prompt(
        role="answerer",
        template=template,
        request_context=f"Policy passages:\n\n{_numbered(passages)}",
        employee_text=question,
        output_schema=EVIDENCE_SCHEMA,
    )


def read_evidence(text: str, passages: Sequence[Candidate]) -> GroundedAnswer:
    """Read a v3 reply and answer only if every quote is in the passage it names.

    Anything else (the model saying no, a missing or misplaced quote, malformed output)
    gives the not-found sentence, with the reasons in ``problems``.
    """
    try:
        claim = parse_claim(text)
    except MalformedClaimError:
        return _not_found(("malformed_output",))
    problems = evidence_problems(claim, [passage_body(p) for p in passages])
    if problems:
        return _not_found(problems, claim.statements, claim.answerable)
    numbers = dict.fromkeys(s.passage for s in claim.statements)
    return GroundedAnswer(
        text=render_statements(claim.statements),
        citations=tuple(_citation(n, passages[n - 1]) for n in numbers),
        invalid_citations=(),
        not_found=False,
        uncited=False,
        statements=claim.statements,
        problems=(),
        model_answerable=True,
    )


def passage_body(candidate: Candidate) -> str:
    """A passage's text without its first line (the context line the header covers)."""
    _, _, body = candidate.chunk.text.partition("\n")
    return body or candidate.chunk.text


def _not_found(
    problems: tuple[str, ...],
    statements: tuple[Statement, ...] = (),
    model_answerable: bool | None = None,
) -> GroundedAnswer:
    return GroundedAnswer(
        text=NOT_FOUND_ANSWER,
        citations=(),
        invalid_citations=(),
        not_found=True,
        uncited=False,
        statements=statements,
        problems=problems,
        model_answerable=model_answerable,
    )


def _numbered(passages: Sequence[Candidate]) -> str:
    return "\n\n".join(_passage(n, p) for n, p in enumerate(passages, start=1))


def _passage(number: int, candidate: Candidate) -> str:
    meta = candidate.chunk.metadata
    label = f"{meta.get('section_code', '')} {meta.get('section_title', '')}".strip()
    header = (
        f"[{number}] {meta.get('title', '')} | {label} | v{meta.get('version', '')}, "
        f"effective {meta.get('effective_date', '')} | {meta.get('source_file', '')}"
    )
    # The chunk's first line is its context line, which the header already covers.
    return f"{header}\n{passage_body(candidate)}"


def _citation(number: int, candidate: Candidate) -> Citation:
    meta = candidate.chunk.metadata
    return Citation(
        number=number,
        chunk_id=candidate.chunk.chunk_id,
        doc_id=meta.get("doc_id", ""),
        title=meta.get("title", ""),
        section_code=meta.get("section_code", ""),
        section_title=meta.get("section_title", ""),
        version=meta.get("version", ""),
        effective_date=meta.get("effective_date", ""),
        source_file=meta.get("source_file", ""),
    )
