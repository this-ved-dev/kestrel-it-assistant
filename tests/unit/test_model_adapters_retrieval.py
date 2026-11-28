"""The sentence-transformers and cross-encoder adapters, with the models replaced by recorders."""

from typing import Any

import numpy as np
import pytest

from kestrel.adapters.cross_encoder import reranker as reranker_module
from kestrel.adapters.sentence_transformers import embedder as embedder_module
from kestrel.domain.retrieval import Candidate, Chunk
from kestrel.ports.retrieval import Embedder, Reranker


class RecordingModel:
    def __init__(self, name: str, *, revision: str | None = None) -> None:
        self.name = name
        self.revision = revision
        self.inputs: list[Any] = []

    def encode(self, texts: list[str], normalize_embeddings: bool) -> Any:
        self.inputs.append(list(texts))
        return np.ones((len(texts), 3))

    def predict(self, pairs: list[tuple[str, str]]) -> Any:
        self.inputs.append(pairs)
        return np.array([float(len(text)) for _, text in pairs])


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> embedder_module.SentenceTransformerEmbedder:
    monkeypatch.setattr(embedder_module, "SentenceTransformer", RecordingModel)
    return embedder_module.SentenceTransformerEmbedder(
        "BAAI/bge-small-en-v1.5", "a" * 40, query_prefix="Q: "
    )


def test_both_models_load_at_their_pinned_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embedder_module, "SentenceTransformer", RecordingModel)
    monkeypatch.setattr(reranker_module, "CrossEncoder", RecordingModel)

    embedder = embedder_module.SentenceTransformerEmbedder("e", "a" * 40)
    reranker = reranker_module.CrossEncoderReranker("r", "b" * 40)

    assert embedder._model.revision == "a" * 40
    assert reranker._model.revision == "b" * 40


def test_embedder_satisfies_the_port(embedder: Embedder) -> None:
    assert isinstance(embedder, Embedder)


def test_queries_get_the_model_specific_prefix(embedder) -> None:  # type: ignore[no-untyped-def]
    embedder.embed_query("monitor limit")

    assert embedder._model.inputs == [["Q: monitor limit"]]


def test_documents_are_embedded_without_the_prefix(embedder) -> None:  # type: ignore[no-untyped-def]
    assert embedder.embed_documents(["EQ-5.1 Monitors"]) == [[1.0, 1.0, 1.0]]
    assert embedder._model.inputs == [["EQ-5.1 Monitors"]]


def test_reranker_orders_by_score_and_records_positions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reranker_module, "CrossEncoder", RecordingModel)
    reranker = reranker_module.CrossEncoderReranker(
        "cross-encoder/ms-marco-MiniLM-L-6-v2", "b" * 40
    )
    candidates = [
        Candidate(Chunk(i, "x" * n), score=0.0) for i, n in (("a", 1), ("b", 9), ("c", 4))
    ]

    results = reranker.rerank("q", candidates, top_n=2)

    assert isinstance(reranker, Reranker)
    assert [c.chunk.chunk_id for c in results] == ["b", "c"]
    assert [c.pre_rerank_rank for c in results] == [2, 3]
    assert results[0].rerank_score == results[0].score == 9.0
    assert reranker.rerank("q", [], top_n=2) == []
