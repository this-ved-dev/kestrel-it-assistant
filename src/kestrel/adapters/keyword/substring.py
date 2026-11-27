"""KeywordIndex: term matching in plain Python (adapted from Week 6's substring index).

A chunk's score is the number of distinct query terms (stopwords removed) in its text, plus
a large boost when the query names the chunk's exact section ID (``EQ-4.2``). Embeddings
blur opaque identifiers like section IDs, which is where this lexical signal helps.

Changes from Week 6: terms may contain dots, so dotted IDs (``eq-4.1``) stay one term and
can't partly match ``eq-4.10``; the access filter is checked before a chunk is scored.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from kestrel.domain.retrieval import Chunk, ChunkFilter, ScoredChunk
from kestrel.retrieval.corpus import find_section_codes

CODE_BOOST = 10.0
_TOKEN = re.compile(r"[a-z0-9$]+(?:[-.][a-z0-9]+)*")
_STOPWORD_TEXT = """
a about after an and any are as at be before by can could do does for from get have
how i if in is it its me my of on or our say says should tell than that the their
them there this to under up we what when where which who why will with would you
your
"""
_STOPWORDS = frozenset(_STOPWORD_TEXT.split())


def _terms(text: str) -> set[str]:
    """Lowercase content words of ``text``, stopwords removed."""
    return set(_TOKEN.findall(text.lower())) - _STOPWORDS


class SubstringKeywordIndex:
    """In-memory keyword index over chunk text and section IDs."""

    def __init__(self) -> None:
        self._entries: list[tuple[Chunk, set[str], str]] = []

    def index(self, chunks: Sequence[Chunk]) -> None:
        """Replace the indexed chunks."""
        self._entries = [(c, _terms(c.text), c.section_code.upper()) for c in chunks]

    def search(self, query: str, k: int, where: ChunkFilter) -> list[ScoredChunk]:
        """Up to ``k`` allowed matching chunks, best first; ties keep index order."""
        query_terms = _terms(query)
        query_codes = set(find_section_codes(query))
        scored = []
        for chunk, chunk_terms, code in self._entries:
            if not where.allows(chunk):
                continue
            boost = CODE_BOOST if code and code in query_codes else 0.0
            score = len(query_terms & chunk_terms) + boost
            if score > 0:
                scored.append(ScoredChunk(chunk, float(score)))
        scored.sort(key=lambda s: s.score, reverse=True)  # stable, so ties keep index order
        return scored[:k]
