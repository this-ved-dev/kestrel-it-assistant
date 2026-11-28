"""Embedder backed by a local sentence-transformers model (copied from Week 6)."""

from __future__ import annotations

from collections.abc import Sequence

from sentence_transformers import SentenceTransformer


class SentenceTransformerEmbedder:
    """Normalised embeddings, so cosine similarity is a dot product.

    Args:
        model_name: Hugging Face model ID; downloaded once into the HF cache.
        revision: The Hub commit to load, so the model never changes underneath the index.
        query_prefix: Instruction some models want before queries (not documents).
    """

    def __init__(self, model_name: str, revision: str, query_prefix: str = "") -> None:
        self._model = SentenceTransformer(model_name, revision=revision)
        self._query_prefix = query_prefix

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed chunk texts in one batch."""
        vectors = self._model.encode(list(texts), normalize_embeddings=True)
        return [[float(x) for x in row] for row in vectors]

    def embed_query(self, text: str) -> list[float]:
        """Embed one query with the model's query prefix."""
        (vector,) = self._model.encode([f"{self._query_prefix}{text}"], normalize_embeddings=True)
        return [float(x) for x in vector]
