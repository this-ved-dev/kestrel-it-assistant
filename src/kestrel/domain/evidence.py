"""The evidence check for grounded answers (ADR 0012). Pure: no I/O, stdlib only.

The model returns ``answerable`` and, for each statement, a passage number and an exact
quote. Code answers only when the model says yes *and* every quote appears in the passage
it names. Otherwise the answer is the not-found sentence. The model's claim is never taken
on trust: a statement whose quote isn't in its passage fails the whole answer.

Matching ignores case, runs of whitespace, typographic quotes and dashes, Markdown
emphasis and table pipes, and punctuation at either end of the quote, so a faithful quote
of a table row or a sentence matches. Nothing else is forgiven: a paraphrase, a changed
number or a span stitched together from two places fails.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.retrieval import Statement

#: A quote must be at least this many words, so a lone "monitor" can't pass as evidence.
MIN_QUOTE_WORDS = 3

_ANSWERABLE = {"yes": True, "no": False}
_CLAIM_KEYS = {"answerable", "statements"}
_STATEMENT_KEYS = {"text", "passage", "quote"}
_FOLD = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        "−": "-",
        " ": " ",
        "|": " ",
        "*": None,
        "`": None,
    }
)
_SPACE = re.compile(r"\s+")
_EDGE = " .,;:!?\"'()"
_MARKERS = re.compile(r"\s*\[\d+(?:\s*,\s*\d+)*\]")


class MalformedClaimError(ValueError):
    """The model's output is not a claim in the expected shape."""


@dataclass(frozen=True)
class EvidenceClaim:
    """What the model claimed: whether the passages answer it, and the statements."""

    answerable: bool
    statements: tuple[Statement, ...]


def parse_claim(text: str) -> EvidenceClaim:
    """Read the model's JSON output strictly.

    Raises:
        MalformedClaimError: If it isn't exactly the expected shape.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedClaimError("not JSON") from exc
    if not isinstance(data, dict) or set(data) != _CLAIM_KEYS:
        raise MalformedClaimError("expected exactly 'answerable' and 'statements'")
    answerable = data["answerable"]
    if not isinstance(answerable, str) or answerable not in _ANSWERABLE:
        raise MalformedClaimError("'answerable' must be 'yes' or 'no'")
    raw = data["statements"]
    if not isinstance(raw, list):
        raise MalformedClaimError("'statements' must be a list")
    return EvidenceClaim(_ANSWERABLE[answerable], tuple(_statement(item) for item in raw))


def normalise(text: str) -> str:
    """Fold case, quotes, dashes, emphasis, table pipes and whitespace for matching."""
    return _SPACE.sub(" ", text.translate(_FOLD)).strip().casefold()


def evidence_problems(claim: EvidenceClaim, bodies: Sequence[str]) -> tuple[str, ...]:
    """Why the claim doesn't support an answer from these passage bodies; empty if it does.

    ``bodies[n - 1]`` is passage ``n``'s text without its context line. Problems name the
    1-based statement: ``quote_not_in_passage:2``.
    """
    if not claim.answerable:
        return ("model_not_answerable",)
    if not claim.statements:
        return ("no_statements",)
    folded = [normalise(body) for body in bodies]
    problems = []
    for i, statement in enumerate(claim.statements, start=1):
        problem = _problem(statement, folded)
        if problem:
            problems.append(f"{problem}:{i}")
    return tuple(problems)


def render_statements(statements: Sequence[Statement]) -> str:
    """The answer text: each statement followed by its own ``[n]`` marker.

    Any markers the model wrote are dropped, so the citation always matches the passage
    whose quote was checked.
    """
    return " ".join(f"{_MARKERS.sub('', s.text).strip()} [{s.passage}]" for s in statements)


def _statement(item: object) -> Statement:
    if not isinstance(item, dict) or set(item) != _STATEMENT_KEYS:
        raise MalformedClaimError("each statement needs exactly 'text', 'passage', 'quote'")
    text, passage, quote = item["text"], item["passage"], item["quote"]
    if not isinstance(text, str) or not isinstance(quote, str):
        raise MalformedClaimError("'text' and 'quote' must be strings")
    if not isinstance(passage, int) or isinstance(passage, bool):
        raise MalformedClaimError("'passage' must be an integer")
    return Statement(text, passage, quote)


def _problem(statement: Statement, folded: Sequence[str]) -> str | None:
    if not statement.text.strip():
        return "empty_statement"
    if not 1 <= statement.passage <= len(folded):
        return "passage_out_of_range"
    quote = normalise(statement.quote).strip(_EDGE)
    if len(quote.split()) < MIN_QUOTE_WORDS:
        return "quote_too_short"
    if quote not in folded[statement.passage - 1]:
        return "quote_not_in_passage"
    return None
