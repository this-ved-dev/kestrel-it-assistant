"""Reciprocal Rank Fusion (ported from Week 6), per-document caps and the support check."""

import pytest

from kestrel.domain.retrieval import (
    RRF_K,
    Candidate,
    Chunk,
    RetrievalProfile,
    ScoredChunk,
    cap_per_document,
    reciprocal_rank_fusion,
    support,
)


def ranked(*chunk_ids: str) -> list[ScoredChunk]:
    return [ScoredChunk(Chunk(cid, cid, {"doc_id": "D"}), score=1.0) for cid in chunk_ids]


class TestReciprocalRankFusion:
    def test_scores_are_summed_reciprocal_ranks(self) -> None:
        fused = reciprocal_rank_fusion(ranked("a", "b"), ranked("b", "c"))

        scores = {c.chunk.chunk_id: c.score for c in fused}
        assert scores["b"] == pytest.approx(1 / (RRF_K + 2) + 1 / (RRF_K + 1))
        assert scores["a"] == pytest.approx(1 / (RRF_K + 1))
        assert scores["c"] == pytest.approx(1 / (RRF_K + 2))

    def test_the_damping_constant_is_configurable(self) -> None:
        assert reciprocal_rank_fusion(ranked("a"), [], k=1)[0].score == pytest.approx(1 / 2)

    def test_items_found_by_both_lists_rank_first(self) -> None:
        fused = reciprocal_rank_fusion(ranked("a", "b"), ranked("b", "c"))

        assert [c.chunk.chunk_id for c in fused] == ["b", "a", "c"]

    def test_each_candidate_remembers_its_rank_in_each_list(self) -> None:
        fused = {c.chunk.chunk_id: c for c in reciprocal_rank_fusion(ranked("a", "b"), ranked("b"))}

        assert (fused["b"].vector_rank, fused["b"].keyword_rank) == (2, 1)
        assert (fused["a"].vector_rank, fused["a"].keyword_rank) == (1, None)


def test_cap_per_document_keeps_the_best_of_each_document_in_order() -> None:
    def cand(cid: str, doc: str) -> Candidate:
        return Candidate(Chunk(cid, cid, {"doc_id": doc}), score=1.0)

    ranked_list = [cand("a1", "A"), cand("a2", "A"), cand("b1", "B"), cand("a3", "A")]

    assert [c.chunk.chunk_id for c in cap_per_document(ranked_list, 2)] == ["a1", "a2", "b1"]


class TestSupport:
    def test_no_passages(self) -> None:
        assert support([], None) == "no_passages"

    def test_without_a_threshold_any_passage_supports(self) -> None:
        assert support([Candidate(Chunk("a", "a"), score=0.0)], None) is None

    def test_a_threshold_needs_a_rerank_score(self) -> None:
        unreranked = Candidate(Chunk("a", "a"), score=9.0)
        reranked = Candidate(Chunk("a", "a"), score=-1.0, rerank_score=-1.0)

        assert support([unreranked], 0.0) == "below_threshold"
        assert support([reranked], 0.0) == "below_threshold"
        assert support([reranked], -2.0) is None


@pytest.mark.parametrize(
    ("change", "message"),
    [({"mode": "bm25"}, "mode"), ({"top_n": 0}, "top_n"), ({"min_score": 1.0}, "rerank")],
)
def test_profiles_validate_themselves(change: dict[str, object], message: str) -> None:
    values: dict[str, object] = {
        "name": "p",
        "description": "",
        "mode": "vector",
        "rerank": False,
        "top_n": 1,
        "candidate_k": 1,
        "max_chunks_per_doc": 1,
        "min_score": None,
        "filter_role": False,
        "filter_location": False,
        "section_groups": None,
    } | change

    with pytest.raises(ValueError, match=message):
        RetrievalProfile(**values)  # type: ignore[arg-type]
