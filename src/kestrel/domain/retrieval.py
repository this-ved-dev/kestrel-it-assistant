"""Retrieval value types, fusion and the access filter (adapted from Week 6's ``domain.py``).

Changes from Week 6: chunks carry their access fields (visibility, roles, locations) and a
content hash; ``Scope`` (chosen by the asker) is replaced by :class:`ChunkFilter` (built by
the backend from the HR record, see :mod:`kestrel.domain.access`); retrieval profiles are
configuration; citations carry section IDs.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

RRF_K = 60
MODES = ("vector", "hybrid")
type Mode = Literal["vector", "hybrid"]
EVERYONE = ("all",)


@dataclass(frozen=True)
class Chunk:
    """A retrievable piece of one policy section.

    Attributes:
        chunk_id: ``<source_file>#<section code or slug>#<window>``.
        text: ``<title> > <section label>`` context line, then the section text.
        metadata: Lineage fields (doc_id, title, version, effective_date, section_code,
            section_title, source_file), all strings.
        visibility: Visibility of the document (``"all"`` or a restricted class).
        roles: Bundle IDs the section applies to, or ``("all",)``.
        locations: Offices the section applies to, or ``("all",)``.
    """

    chunk_id: str
    text: str
    metadata: Mapping[str, str] = field(default_factory=dict)
    visibility: str = "all"
    roles: tuple[str, ...] = EVERYONE
    locations: tuple[str, ...] = EVERYONE

    @property
    def section_code(self) -> str:
        """Section ID such as ``"EQ-4.1"``, or ``""`` for uncoded sections."""
        return self.metadata.get("section_code", "")

    @property
    def section_group(self) -> str:
        """The code before the dot (``"EQ-3"`` for ``"EQ-3.4"``), or ``""`` if uncoded."""
        return self.section_code.split(".", 1)[0]

    @property
    def content_hash(self) -> str:
        """16 hex characters over everything stored, so any change triggers a re-embed."""
        payload = {
            "text": self.text,
            "metadata": dict(sorted(self.metadata.items())),
            "visibility": self.visibility,
            "roles": list(self.roles),
            "locations": list(self.locations),
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class ScoredChunk:
    """A chunk with the score one retrieval stage gave it (higher is better)."""

    chunk: Chunk
    score: float


@dataclass(frozen=True)
class Candidate:
    """A chunk on its way through fusion and reranking, remembering each stage's rank.

    Attributes:
        chunk: The chunk.
        score: Current ranking score (RRF score, then rerank score).
        vector_rank: 1-based rank in the vector results, if found there.
        keyword_rank: 1-based rank in the keyword results, if found there.
        pre_rerank_rank: 1-based rank before reranking, if reranked.
        rerank_score: Cross-encoder score, if reranked.
    """

    chunk: Chunk
    score: float
    vector_rank: int | None = None
    keyword_rank: int | None = None
    pre_rerank_rank: int | None = None
    rerank_score: float | None = None


@dataclass(frozen=True)
class ChunkFilter:
    """Which chunks a retrieval may score. Built by the backend, never by the caller.

    ``None`` for a dimension means no restriction on it. ``roles`` and ``locations`` match
    when they share any value with the chunk's (so ``"all"`` in both matches everyone).

    Attributes:
        visibility: Document visibilities the employee's class may read.
        roles: Bundle values to keep, e.g. ``{"all", "sales"}``.
        locations: Location values to keep, e.g. ``{"all", "dublin"}``.
        section_groups: Section groups to keep, e.g. ``{"EQ-2", "EQ-3"}``.
    """

    visibility: frozenset[str]
    roles: frozenset[str] | None = None
    locations: frozenset[str] | None = None
    section_groups: frozenset[str] | None = None

    def allows(self, chunk: Chunk) -> bool:
        """True if the chunk passes every dimension of the filter."""
        return (
            chunk.visibility in self.visibility
            and (self.roles is None or not self.roles.isdisjoint(chunk.roles))
            and (self.locations is None or not self.locations.isdisjoint(chunk.locations))
            and (self.section_groups is None or chunk.section_group in self.section_groups)
        )


@dataclass(frozen=True)
class RetrievalProfile:
    """One named retrieval configuration (``config/retrieval_profiles.yaml``).

    Attributes:
        name: Profile name, e.g. ``"policy_for_role"``.
        description: What the profile is for.
        mode: ``"vector"`` or ``"hybrid"`` (vector + keyword, fused with RRF).
        rerank: Re-score the candidate pool with the cross-encoder.
        top_n: Passages returned.
        candidate_k: Candidates taken from each first stage (and the rerank pool size).
        max_chunks_per_doc: Most passages returned from one document.
        min_score: No-answer threshold on the top rerank score; None disables it.
        filter_role: Keep only sections for everyone or for the employee's bundle.
        filter_location: Keep only sections for everyone or for the employee's office.
        section_groups: Keep only these section groups (e.g. the catalogue), or None.

    Raises:
        ValueError: If a value is out of range or ``min_score`` is set without ``rerank``.
    """

    name: str
    description: str
    mode: Mode
    rerank: bool
    top_n: int
    candidate_k: int
    max_chunks_per_doc: int
    min_score: float | None
    filter_role: bool
    filter_location: bool
    section_groups: tuple[str, ...] | None

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, not {self.mode!r}")
        if self.top_n < 1:
            raise ValueError("top_n must be at least 1")
        if self.candidate_k < self.top_n:
            raise ValueError("candidate_k must be at least top_n")
        if self.max_chunks_per_doc < 1:
            raise ValueError("max_chunks_per_doc must be at least 1")
        if self.min_score is not None and not self.rerank:
            raise ValueError("min_score is a rerank score, so it needs rerank: true")


type NoAnswerReason = Literal["unknown_employee", "no_passages", "below_threshold"]


@dataclass(frozen=True)
class RetrievalResult:
    """What a retrieval returned, and whether it supports an answer (the no-answer rule).

    Attributes:
        passages: Best first, at most the profile's ``top_n``.
        supported: False when there are no passages or the top rerank score is below the
            profile's ``min_score``. Callers must not answer from unsupported results.
        reason: Why the result is unsupported, or None.
        access_class: The employee's visibility class, or None for an unknown employee.
    """

    passages: tuple[Candidate, ...]
    supported: bool
    reason: NoAnswerReason | None
    access_class: str | None


def support(passages: Sequence[Candidate], min_score: float | None) -> NoAnswerReason | None:
    """Apply the no-answer rule: the reason the passages don't support an answer, or None."""
    if not passages:
        return "no_passages"
    top = passages[0].rerank_score
    if min_score is not None and (top is None or top < min_score):
        return "below_threshold"
    return None


def reciprocal_rank_fusion(
    vector: Sequence[ScoredChunk], keyword: Sequence[ScoredChunk], k: int = RRF_K
) -> list[Candidate]:
    """Fuse two ranked lists by summing ``1 / (k + rank)``; best first, ties by first seen."""
    scores: dict[str, float] = {}
    chunks: dict[str, Chunk] = {}
    ranks: dict[str, dict[str, int]] = {}
    for name, ranked in (("vector", vector), ("keyword", keyword)):
        for rank, item in enumerate(ranked, start=1):
            cid = item.chunk.chunk_id
            chunks.setdefault(cid, item.chunk)
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
            ranks.setdefault(cid, {})[name] = rank
    order = sorted(scores, key=lambda cid: scores[cid], reverse=True)
    return [
        Candidate(
            chunks[cid],
            scores[cid],
            vector_rank=ranks[cid].get("vector"),
            keyword_rank=ranks[cid].get("keyword"),
        )
        for cid in order
    ]


def cap_per_document(candidates: Sequence[Candidate], limit: int) -> list[Candidate]:
    """Keep at most ``limit`` candidates per ``doc_id``, preserving order."""
    seen: Counter[str] = Counter()
    kept = []
    for candidate in candidates:
        doc = candidate.chunk.metadata.get("doc_id", "")
        if seen[doc] < limit:
            seen[doc] += 1
            kept.append(candidate)
    return kept


@dataclass(frozen=True)
class Citation:
    """One ``[n]`` marker in an answer, resolved to the passage and section it cites."""

    number: int
    chunk_id: str
    doc_id: str
    title: str
    section_code: str
    section_title: str
    version: str
    effective_date: str
    source_file: str

    @property
    def label(self) -> str:
        """``"EQ-4.1 Laptop refresh cycle"``, or the title alone for uncoded sections."""
        return f"{self.section_code} {self.section_title}".strip()


@dataclass(frozen=True)
class Statement:
    """One statement of an evidence-checked answer (ADR 0007).

    Attributes:
        text: The statement as shown to the employee.
        passage: The 1-based number of the passage it rests on.
        quote: An exact span of that passage that supports it.
    """

    text: str
    passage: int
    quote: str


@dataclass(frozen=True)
class GroundedAnswer:
    """A model answer read back against the passages it was given.

    Attributes:
        text: The answer as written.
        citations: Valid citations, in order of first mention.
        invalid_citations: ``[n]`` numbers that matched no passage.
        not_found: The answer is the fixed not-found sentence.
        uncited: The answer is not the not-found sentence yet cites no passage.
        statements: With the evidence check (ADR 0007), what the model claimed, each with
            its passage and quote; kept even when the check fails, for the trace.
        problems: Why the evidence check failed (empty when it passed or wasn't used).
        model_answerable: What the model said about answerability, or None if its output
            couldn't be read (or the evidence check wasn't used).
    """

    text: str
    citations: tuple[Citation, ...]
    invalid_citations: tuple[int, ...]
    not_found: bool
    uncited: bool
    statements: tuple[Statement, ...] = ()
    problems: tuple[str, ...] = ()
    model_answerable: bool | None = None

    @property
    def no_answer(self) -> bool:
        """Never guess: not-found and uncited answers both count as no answer."""
        return self.not_found or self.uncited
