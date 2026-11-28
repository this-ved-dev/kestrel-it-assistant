"""Reranker backed by a local cross-encoder (copied from Week 6)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from sentence_transformers import CrossEncoder

from kestrel.domain.retrieval import Candidate


class CrossEncoderReranker:
    """Scores each (query, passage) pair jointly; slower than vectors, much more precise.

    Scores are the model's raw logits (ms-marco: roughly -11 to +11), which is the scale
    the retrieval profiles' ``min_score`` is calibrated on.
    """

    def __init__(self, model_name: str, revision: str) -> None:
        self._model = CrossEncoder(model_name, revision=revision)

    def rerank(self, query: str, candidates: Sequence[Candidate], top_n: int) -> list[Candidate]:
        """The best ``top_n`` candidates; each keeps its pre-rerank rank."""
        if not candidates:
            return []
        scores = self._model.predict([(query, c.chunk.text) for c in candidates])
        rescored = [
            replace(c, score=float(s), rerank_score=float(s), pre_rerank_rank=rank)
            for rank, (c, s) in enumerate(zip(candidates, scores, strict=True), start=1)
        ]
        rescored.sort(key=lambda c: c.score, reverse=True)
        return rescored[:top_n]
