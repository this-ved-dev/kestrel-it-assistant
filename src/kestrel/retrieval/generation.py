"""Grounded answers: the prompt, and reading citations back (adapted from Week 6).

Kept from Week 6: numbered passages with lineage headers, ``[n]`` citations parsed back to
their passages, invalid numbers reported and dropped, a fixed not-found sentence.

Changes: the instructions live in ``prompts/grounded_answer.v1.md`` (its hash is the
template version); the prompt uses the cache layout, with the question inside the
untrusted-content delimiters after the passages; an answer that cites nothing valid is
treated as no answer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from kestrel.domain.prompts import Prompt, PromptTemplate, build_prompt
from kestrel.domain.retrieval import Candidate, Citation, GroundedAnswer

TEMPLATE_ID = "grounded_answer.v1"
NOT_FOUND_ANSWER = "I couldn't find this in the Kestrel IT equipment policies."

_MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def grounded_prompt(
    question: str, passages: Sequence[Candidate], template: PromptTemplate
) -> Prompt:
    """The conversation-role prompt: template, numbered passages, then the question."""
    numbered = "\n\n".join(_passage(n, p) for n, p in enumerate(passages, start=1))
    return build_prompt(
        role="conversation",
        template=template,
        request_context=f"Policy passages:\n\n{numbered}",
        employee_text=question,
    )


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


def _passage(number: int, candidate: Candidate) -> str:
    meta = candidate.chunk.metadata
    label = f"{meta.get('section_code', '')} {meta.get('section_title', '')}".strip()
    header = (
        f"[{number}] {meta.get('title', '')} | {label} | v{meta.get('version', '')}, "
        f"effective {meta.get('effective_date', '')} | {meta.get('source_file', '')}"
    )
    # The chunk's first line is its context line, which the header already covers.
    _, _, body = candidate.chunk.text.partition("\n")
    return f"{header}\n{body or candidate.chunk.text}"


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
