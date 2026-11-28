"""Grounded answers: the prompt, and reading citations back (adapted from Week 6).

Kept from Week 6: numbered passages with lineage headers, ``[n]`` citations parsed back to
their passages, invalid numbers reported and dropped, a fixed not-found sentence.

Changes: the instructions live in ``prompts/grounded_answer.v1.md`` (its hash is the
template version); the prompt uses the cache layout, with the question inside the
untrusted-content delimiters after the passages; an answer that cites nothing valid is
treated as no answer.

``grounded_answer.v2`` (ADR 0012) adds the evidence check: the model returns structured
output (``answerable`` plus a passage number and an exact quote per statement), and code
answers only when every quote is in the passage it names. v1 is kept unchanged.
``grounded_answer.v3`` (same schema and check) adds one rule: never answer with a general
rule for a group the passages don't mention (H01 in ADR 0012). v2 stays for comparison.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from kestrel.domain.evidence import (
    MalformedClaimError,
    evidence_problems,
    parse_claim,
    render_statements,
)
from kestrel.domain.prompts import Json, Prompt, PromptTemplate, build_prompt
from kestrel.domain.retrieval import Candidate, Citation, GroundedAnswer, Statement

TEMPLATE_ID = "grounded_answer.v1"
EVIDENCE_TEMPLATE_ID = "grounded_answer.v3"
NOT_FOUND_ANSWER = "I couldn't find this in the Kestrel IT equipment policies."

_MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})

#: Structured output for grounded_answer.v2 and v3. Strict: no other keys, every field required.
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


def grounded_prompt(
    question: str, passages: Sequence[Candidate], template: PromptTemplate
) -> Prompt:
    """The conversation-role prompt: template, numbered passages, then the question."""
    return build_prompt(
        role="conversation",
        template=template,
        request_context=f"Policy passages:\n\n{_numbered(passages)}",
        employee_text=question,
    )


def evidence_prompt(
    question: str, passages: Sequence[Candidate], template: PromptTemplate
) -> Prompt:
    """The evidence prompt (v2 and later): as v1, plus the evidence schema as structured output."""
    return build_prompt(
        role="conversation",
        template=template,
        request_context=f"Policy passages:\n\n{_numbered(passages)}",
        employee_text=question,
        output_schema=EVIDENCE_SCHEMA,
    )


def read_evidence(text: str, passages: Sequence[Candidate]) -> GroundedAnswer:
    """Read a v2 reply and answer only if every quote is in the passage it names.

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


def parse_citations(text: str, passages: Sequence[Candidate]) -> tuple[list[Citation], list[int]]:
    """Map ``[n]`` and ``[n, m]`` markers to passages.

    Returns:
        ``(citations, invalid)``: valid citations once each in order of first mention, and
        numbers that match no passage, in order of first mention.
    """
    citations: list[Citation] = []
    invalid: list[int] = []
    seen: set[int] = set()
    for match in _MARKER.finditer(text):
        for number in (int(n) for n in match[1].split(",")):
            if number in seen:
                continue
            seen.add(number)
            if 1 <= number <= len(passages):
                citations.append(_citation(number, passages[number - 1]))
            else:
                invalid.append(number)
    return citations, invalid


def is_not_found(text: str) -> bool:
    """True if the answer is the not-found sentence (tolerating quotes, case and spaces)."""
    cleaned = text.translate(_QUOTES).strip().strip('"').strip()
    return cleaned.casefold() == NOT_FOUND_ANSWER.casefold()


def read_answer(text: str, passages: Sequence[Candidate]) -> GroundedAnswer:
    """Read a model answer against its passages and apply the never-guess rule."""
    citations, invalid = parse_citations(text, passages)
    not_found = is_not_found(text)
    return GroundedAnswer(
        text=text,
        citations=tuple(citations),
        invalid_citations=tuple(invalid),
        not_found=not_found,
        uncited=not not_found and not citations,
    )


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
