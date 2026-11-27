"""Retrieval ports (adapted from Week 6's ``ports.py``).

Changes from Week 6: the vector store upserts, deletes and reports content hashes for
incremental indexing; every first stage takes a :class:`ChunkFilter` and applies it before
scoring; :class:`PolicyRetriever` takes an employee ID, never a scope.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from kestrel.domain.retrieval import Candidate, Chunk, ChunkFilter, RetrievalResult, ScoredChunk


@runtime_checkable
class Embedder(Protocol):
    """Turns text into vectors."""

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed chunk texts, one vector per text, in one batch."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Embed a query (with any model-specific query prefix)."""
        ...


@runtime_checkable
class VectorStore(Protocol):
    """Stores chunk vectors and finds the nearest allowed ones."""

    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[Sequence[float]]) -> None:
        """Insert or replace chunks by ID.

        Raises:
            ValueError: If the counts differ.
        """
        ...

    def delete(self, chunk_ids: Sequence[str]) -> None:
        """Remove chunks by ID; unknown IDs are ignored."""
        ...

    def hashes(self) -> dict[str, str]:
        """Content hash of every stored chunk, by chunk ID."""
        ...

    def query(self, embedding: Sequence[float], k: int, where: ChunkFilter) -> list[ScoredChunk]:
        """Up to ``k`` allowed chunks, most similar first (cosine similarity).

        The filter is applied inside the store, before the top-``k`` cut.
        """
        ...

    def count(self, where: ChunkFilter | None = None) -> int:
        """How many chunks are stored, or how many the filter allows."""
        ...


@runtime_checkable
class KeywordIndex(Protocol):
    """Lexical search over chunk text and section codes."""

    def index(self, chunks: Sequence[Chunk]) -> None:
        """Replace the indexed chunks."""
        ...

    def search(self, query: str, k: int, where: ChunkFilter) -> list[ScoredChunk]:
        """Up to ``k`` allowed matching chunks, best first. Filtered chunks are never scored."""
        ...


@runtime_checkable
class Reranker(Protocol):
    """Re-scores candidates against the query."""

    def rerank(self, query: str, candidates: Sequence[Candidate], top_n: int) -> list[Candidate]:
        """The best ``top_n`` candidates by rerank score, recording their earlier rank."""
        ...


@runtime_checkable
class PolicyRetriever(Protocol):
    """Finds the policy passages an employee may see that answer a question."""

    def retrieve(self, query: str, employee_id: str, profile: str) -> RetrievalResult:
        """Retrieve under a named profile, filtered by the employee's own record.

        Raises:
            KeyError: If the profile is unknown.
        """
        ...
