"""The PolicyRetriever: hybrid search, rerank, access filter from the HR record, spans.

Ported from Week 6's test_retrieval, test_reranking and test_scope, with the scope now
resolved by the retriever itself from the employee ID: callers can't pass one.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.keyword.substring import SubstringKeywordIndex
from kestrel.adapters.memory.records import InMemoryEmployeeDirectory, InMemoryEntitlementCatalog
from kestrel.adapters.memory.vector_store import InMemoryVectorStore
from kestrel.data.dataset import load_dataset
from kestrel.domain.retrieval import ChunkFilter, RetrievalProfile
from kestrel.retrieval.corpus import corpus_fingerprint, load_documents, quarantine_superseded
from kestrel.retrieval.indexing import sync_index
from kestrel.retrieval.profiles import load_profiles
from kestrel.retrieval.retriever import HybridPolicyRetriever
from kestrel.telemetry.redaction import sensitive_content
from tests.factories import entitlements
from tests.fakes import HashingEmbedder, OverlapReranker

ROOT = Path(__file__).resolve().parents[2]
PROFILES = load_profiles(ROOT / "config" / "retrieval_profiles.yaml")
DATA = load_dataset(ROOT / "data" / "seed")


class SpyStore(InMemoryVectorStore):
    """Records the filter each query used."""

    def __init__(self) -> None:
        super().__init__()
        self.filters: list[ChunkFilter] = []

    def query(self, embedding, k, where):  # type: ignore[no-untyped-def]
        self.filters.append(where)
        return super().query(embedding, k, where)


@pytest.fixture(scope="module")
def parts() -> tuple[HashingEmbedder, SpyStore, SubstringKeywordIndex]:
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    embedder, store, keyword = HashingEmbedder(), SpyStore(), SubstringKeywordIndex()
    keyword.index(sync_index(kept, embedder, store).chunks)
    return embedder, store, keyword


def make(
    parts: tuple[HashingEmbedder, SpyStore, SubstringKeywordIndex],
    reranker: OverlapReranker | None = None,
    profiles: dict[str, RetrievalProfile] | None = None,
) -> HybridPolicyRetriever:
    embedder, store, keyword = parts
    return HybridPolicyRetriever(
        directory=InMemoryEmployeeDirectory(DATA.employees),
        catalog=InMemoryEntitlementCatalog(entitlements()),
        embedder=embedder,
        store=store,
        keyword_index=keyword,
        reranker=reranker or OverlapReranker(),
        profiles=profiles or PROFILES,
        corpus_fingerprint=corpus_fingerprint(ROOT / "policy"),
    )


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    from kestrel.retrieval import retriever as module

    original = module._tracer
    module._tracer = provider.get_tracer("test")
    yield exporter
    module._tracer = original


def codes(result) -> list[str]:  # type: ignore[no-untyped-def]
    return [p.chunk.section_code for p in result.passages]


def as_mode(mode: str, rerank: bool) -> dict[str, RetrievalProfile]:
    """Rerank scores are the only scale min_score is defined on, so it goes with rerank."""
    return {
        n: replace(p, mode=mode, rerank=rerank, min_score=p.min_score if rerank else None)
        for n, p in PROFILES.items()
    }


class TestAccess:
    @pytest.mark.parametrize(
        ("mode", "rerank"), [("vector", False), ("hybrid", False), ("hybrid", True)]
    )
    def test_a_standard_employee_never_gets_a_restricted_passage(
        self, parts, mode: str, rerank: bool
    ) -> None:  # type: ignore[no-untyped-def]
        retriever = make(parts, profiles=as_mode(mode, rerank))
        for query in ("executive laptop refresh 36 months", "What does EX-1.2 say?"):
            result = retriever.retrieve(query, "KES-1001", "policy_all")
            assert not [c for c in codes(result) if c.startswith("EX-")], (mode, rerank, query)

    def test_the_executive_does(self, parts) -> None:  # type: ignore[no-untyped-def]
        result = make(parts).retrieve(
            "executive laptop refresh 36 months", "KES-1008", "policy_all"
        )

        assert "EX-1.2" in codes(result)

    def test_the_filter_reaches_the_store_so_it_runs_before_scoring(self, parts) -> None:  # type: ignore[no-untyped-def]
        _, store, _ = parts
        store.filters.clear()

        make(parts).retrieve("monitors", "KES-1002", "policy_for_role")

        (used,) = store.filters
        assert used.visibility == frozenset({"all"})
        assert used.roles == frozenset({"all", "sales"})

    def test_unknown_employee_gets_nothing(self, parts) -> None:  # type: ignore[no-untyped-def]
        result = make(parts).retrieve("monitors", "KES-9999", "policy_all")

        assert result.passages == () and not result.supported
        assert result.reason == "unknown_employee"

    def test_policy_for_role_returns_only_the_askers_bundle(self, parts) -> None:  # type: ignore[no-untyped-def]
        result = make(parts).retrieve("What is in my bundle?", "KES-1002", "policy_for_role")

        bundles = {c for c in codes(result) if c.startswith("EQ-3.")}
        assert bundles <= {"EQ-3.4"}


class TestRanking:
    def test_a_section_named_by_its_id_comes_first(self, parts) -> None:  # type: ignore[no-untyped-def]
        """The cross-encoder can't read IDs (it ranked EQ-4.2 second for this question)."""
        result = make(parts).retrieve(
            "What does EQ-4.2 say about laptops?", "KES-1001", "policy_all"
        )

        assert codes(result)[0] == "EQ-4.2"

    def test_naming_a_restricted_section_does_not_reveal_it(self, parts) -> None:  # type: ignore[no-untyped-def]
        result = make(parts).retrieve("Show me EX-1.2", "KES-1001", "policy_all")

        assert "EX-1.2" not in codes(result)

    def test_returns_top_n_after_reranking_a_deeper_pool(self, parts) -> None:  # type: ignore[no-untyped-def]
        reranker = OverlapReranker()

        result = make(parts, reranker).retrieve("laptop refresh cycle", "KES-1001", "policy_all")

        assert len(result.passages) == PROFILES["policy_all"].top_n
        ((_, pool),) = reranker.calls
        assert pool == PROFILES["policy_all"].candidate_k
        assert all(p.pre_rerank_rank is not None for p in result.passages)

    def test_without_rerank_the_reranker_is_not_called(self, parts) -> None:  # type: ignore[no-untyped-def]
        reranker = OverlapReranker()

        make(parts, reranker, as_mode("hybrid", False)).retrieve(
            "monitors", "KES-1001", "policy_all"
        )

        assert reranker.calls == []

    def test_max_chunks_per_document_is_respected(self, parts) -> None:  # type: ignore[no-untyped-def]
        capped = {n: replace(p, max_chunks_per_doc=1) for n, p in PROFILES.items()}

        result = make(parts, profiles=capped).retrieve("laptop", "KES-1008", "policy_all")

        docs = [p.chunk.metadata["doc_id"] for p in result.passages]
        assert len(docs) == len(set(docs))

    def test_unknown_profile(self, parts) -> None:  # type: ignore[no-untyped-def]
        with pytest.raises(KeyError, match="magic"):
            make(parts).retrieve("q", "KES-1001", "magic")


class TestNoAnswerRule:
    def test_below_the_threshold_is_not_supported(self, parts) -> None:  # type: ignore[no-untyped-def]
        strict = {n: replace(p, min_score=1.0) for n, p in PROFILES.items()}

        result = make(parts, profiles=strict).retrieve("zzz qqq", "KES-1001", "policy_all")

        assert not result.supported and result.reason == "below_threshold"

    def test_a_relevant_passage_is_supported(self, parts) -> None:  # type: ignore[no-untyped-def]
        strict = {n: replace(p, min_score=1.0) for n, p in PROFILES.items()}

        result = make(parts, profiles=strict).retrieve("laptop refresh", "KES-1001", "policy_all")

        assert result.supported and result.reason is None


class TestSpans:
    def test_one_retriever_span_with_every_stage_and_the_replay_fields(
        self, parts, spans: InMemorySpanExporter
    ) -> None:  # type: ignore[no-untyped-def]
        make(parts).retrieve("laptop refresh cycle", "KES-1001", "policy_all")

        by_name = {s.name: s for s in spans.get_finished_spans()}
        assert set(by_name) == {"retrieve", "retrieve.vector", "retrieve.keyword", "fuse", "rerank"}
        root = by_name["retrieve"]
        attrs = dict(root.attributes or {})
        assert attrs["openinference.span.kind"] == "RETRIEVER"
        assert attrs["kestrel.retrieval.profile"] == "policy_all"
        assert attrs["kestrel.retrieval.mode"] == "hybrid"
        assert attrs["kestrel.retrieval.rerank"] is True
        assert attrs["kestrel.retrieval.top_n"] == 5
        assert attrs["kestrel.retrieval.access_class"] == "standard"
        assert attrs["kestrel.corpus_fingerprint"] == corpus_fingerprint(ROOT / "policy")
        assert attrs["kestrel.retrieval.supported"] is True
        assert attrs["kestrel.retrieval.filtered_count"] == 3  # the executive standard's chunks
        assert attrs["input.value"] == "laptop refresh cycle"
        first = json.loads(str(attrs["retrieval.documents.0.document.metadata"]))
        assert {"vector_rank", "keyword_rank", "pre_rerank_rank", "rerank_score"} <= set(first)
        assert "retrieval.documents.0.document.content" in attrs
        assert all(s.parent is not None for n, s in by_name.items() if n != "retrieve")

    def test_sensitive_requests_record_no_content(self, parts, spans: InMemorySpanExporter) -> None:  # type: ignore[no-untyped-def]
        with sensitive_content():
            make(parts).retrieve("my RSI needs a vertical mouse", "KES-1001", "policy_all")

        for span in spans.get_finished_spans():
            for key, value in (span.attributes or {}).items():
                assert "RSI" not in str(value), key
                assert not key.endswith(".document.content"), key
            assert (span.attributes or {}).get("kestrel.content_redacted", True)
