"""In-memory VectorStore: exact cosine search in plain Python, for tests and the fake stack."""

from __future__ import annotations

import math
from collections.abc import Sequence

from kestrel.domain.retrieval import Chunk, ChunkFilter, ScoredChunk


class InMemoryVectorStore:
    """Brute-force cosine similarity over a dict. Ties keep insertion order."""

    def __init__(self) -> None:
        self._rows: dict[str, tuple[Chunk, list[float]]] = {}

    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[Sequence[float]]) -> None:
        """Insert or replace chunks by ID."""
        if len(chunks) != len(embeddings):
            raise ValueError(f"got {len(chunks)} chunks but {len(embeddings)} embeddings")
        for chunk, embedding in zip(chunks, embeddings, strict=True):
            self._rows[chunk.chunk_id] = (chunk, list(embedding))

    def delete(self, chunk_ids: Sequence[str]) -> None:
        """Remove chunks by ID; unknown IDs are ignored."""
        for chunk_id in chunk_ids:
            self._rows.pop(chunk_id, None)

    def hashes(self) -> dict[str, str]:
        """Content hash of every stored chunk."""
        return {cid: chunk.content_hash for cid, (chunk, _) in self._rows.items()}

    def query(self, embedding: Sequence[float], k: int, where: ChunkFilter) -> list[ScoredChunk]:
        """Up to ``k`` allowed chunks, most similar first."""
        scored = [
            ScoredChunk(chunk, _cosine(embedding, vector))
            for chunk, vector in self._rows.values()
            if where.allows(chunk)
        ]
        scored.sort(key=lambda s: s.score, reverse=True)
        return scored[:k]

    def count(self, where: ChunkFilter | None = None) -> int:
        """How many chunks are stored, or how many the filter allows."""
        if where is None:
            return len(self._rows)
        return sum(1 for chunk, _ in self._rows.values() if where.allows(chunk))


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0
