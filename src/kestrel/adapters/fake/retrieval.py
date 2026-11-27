"""Deterministic retrieval adapters for tests and the offline stack (from Week 6's fakes).

Selected with ``KESTREL_RETRIEVAL_MODELS=fake``: no model download, no torch.
"""

from __future__ import annotations

import math
import zlib
from collections.abc import Sequence
from dataclasses import replace

from kestrel.domain.retrieval import Candidate


class HashingEmbedder:
    """Bag-of-words embedder: each word increments a hashed bucket, then L2-normalise.

    Texts sharing words get similar vectors, which is enough to test wiring and ranking
    without a real model. ``calls`` records each ``embed_documents`` batch.
    """

    def __init__(self, dim: int = 64) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a batch, recording it in ``calls``."""
        self.calls.append(list(texts))
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        """Embed one query (no prefix)."""
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        vector[0] = 1e-3  # keeps empty text from producing a zero vector
        for word in text.lower().split():
            vector[zlib.crc32(word.encode()) % self.dim] += 1.0
        norm = math.sqrt(sum(x * x for x in vector))
        return [x / norm for x in vector]


class OverlapReranker:
    """Reranker that scores a candidate by how many query words its text contains."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def rerank(self, query: str, candidates: Sequence[Candidate], top_n: int) -> list[Candidate]:
        """Score by query-word overlap, recording ``(query, pool size)``."""
        self.calls.append((query, len(candidates)))
        words = set(query.lower().split())
        rescored = [
            replace(
                c,
                score=float(len(words & set(c.chunk.text.lower().split()))),
                rerank_score=float(len(words & set(c.chunk.text.lower().split()))),
                pre_rerank_rank=rank,
            )
            for rank, c in enumerate(candidates, start=1)
        ]
        return sorted(rescored, key=lambda c: c.score, reverse=True)[:top_n]
