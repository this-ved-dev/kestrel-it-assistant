"""Retrieval with the real local models (all-MiniLM-L6-v2, ms-marco cross-encoder) and Chroma.

No network once the Hugging Face cache is warm; never calls Foundry. The questions are the
calibration set for the profiles' ``min_score`` (see ADR 0010).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

import chromadb
import pytest

from kestrel.adapters.chroma.vector_store import ChromaVectorStore
from kestrel.adapters.cross_encoder.reranker import CrossEncoderReranker
from kestrel.adapters.keyword.substring import SubstringKeywordIndex
from kestrel.adapters.memory.records import InMemoryEmployeeDirectory, InMemoryEntitlementCatalog
from kestrel.adapters.sentence_transformers.embedder import SentenceTransformerEmbedder
from kestrel.data.dataset import load_dataset
from kestrel.domain.retrieval import Candidate, Chunk
from kestrel.ports.retrieval import Embedder, Reranker
from kestrel.retrieval.corpus import corpus_fingerprint, load_documents, quarantine_superseded
from kestrel.retrieval.indexing import sync_index
from kestrel.retrieval.profiles import load_models, load_profiles
from kestrel.retrieval.retriever import HybridPolicyRetriever
from tests.factories import entitlements

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "retrieval_profiles.yaml"
MODELS = load_models(CONFIG)


class CountingEmbedder:
    """Wraps the real embedder and counts document embeddings."""

    def __init__(self, inner: SentenceTransformerEmbedder) -> None:
        self.inner = inner
        self.embedded = 0

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.embedded += len(texts)
        return self.inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self.inner.embed_query(text)


@pytest.fixture(scope="module")
def embedder() -> CountingEmbedder:
    return CountingEmbedder(SentenceTransformerEmbedder(MODELS.embedder, MODELS.query_prefix))


@pytest.fixture(scope="module")
def reranker() -> CrossEncoderReranker:
    return CrossEncoderReranker(MODELS.reranker)


@pytest.fixture(scope="module")
def chroma_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("chroma")


@pytest.fixture(scope="module")
def retriever(
    embedder: CountingEmbedder, reranker: CrossEncoderReranker, chroma_dir: Path
) -> HybridPolicyRetriever:
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    store = ChromaVectorStore(chromadb.PersistentClient(path=str(chroma_dir)))
    keyword = SubstringKeywordIndex()
    keyword.index(sync_index(kept, embedder, store).chunks)
    return HybridPolicyRetriever(
        directory=InMemoryEmployeeDirectory(load_dataset(ROOT / "data" / "seed").employees),
        catalog=InMemoryEntitlementCatalog(entitlements()),
        embedder=embedder,
        store=store,
        keyword_index=keyword,
        reranker=reranker,
        profiles=load_profiles(CONFIG),
        corpus_fingerprint=corpus_fingerprint(ROOT / "policy"),
    )


def codes(result) -> list[str]:  # type: ignore[no-untyped-def]
    return [p.chunk.section_code for p in result.passages]


def test_the_embedder_returns_normalised_384_dimension_vectors(embedder: CountingEmbedder) -> None:
    assert isinstance(embedder.inner, Embedder)
    vector = embedder.embed_query("monitor limit")

    assert len(vector) == 384
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0, rel_tol=1e-4)


def test_the_cross_encoder_moves_the_relevant_passage_to_the_top(
    reranker: CrossEncoderReranker,
) -> None:
    def cand(cid: str, text: str, score: float) -> Candidate:
        return Candidate(Chunk(cid, f"Standard > Section\n{text}"), score=score)

    worst_first = [
        cand("tiers", "Requests are grouped into cost tiers by total price.", 0.9),
        cand("dublin", "Dublin desks use Irish keyboard layouts.", 0.8),
        cand("refresh", "Laptops are refreshed every 48 months from the purchase date.", 0.1),
    ]

    results = reranker.rerank("How often are laptops replaced?", worst_first, top_n=3)

    assert isinstance(reranker, Reranker)
    assert results[0].chunk.chunk_id == "refresh" and results[0].pre_rerank_rank == 3
    assert reranker.rerank("anything", [], top_n=5) == []


@pytest.mark.parametrize(
    ("question", "section"),
    [
        ("How often are laptops replaced?", "EQ-4.1"),
        ("How many monitors can I get?", "EQ-5.1"),
        ("My laptop keyboard is broken, can I get a new laptop early?", "EQ-4.2"),
        ("What is the cost threshold for an exception?", "EQ-6.1"),
        ("What do contractors get?", "EQ-10.1"),
        ("Who reviews exceptions?", "EQ-11.1"),
        ("What is in the engineering bundle?", "EQ-3.1"),
        ("How many keyboards can I order at once?", "EQ-7.1"),
    ],
)
def test_on_topic_questions_find_their_section_and_are_supported(
    retriever: HybridPolicyRetriever, question: str, section: str
) -> None:
    result = retriever.retrieve(question, "KES-1001", "policy_all")

    assert section in codes(result)[:3]
    assert result.supported


PRIYA, MARCUS, AISHA, DANA, LENA = "KES-1001", "KES-1002", "KES-1003", "KES-1004", "KES-1006"


@pytest.mark.parametrize(
    ("employee_id", "question", "section"),
    [
        (PRIYA, "When is my laptop due for a refresh?", "EQ-4.1"),
        (PRIYA, "I'm moving flats next month. How do I get my home monitor moved?", "WP-1.1"),
        (PRIYA, "Can I take my laptop on a two-week trip abroad?", "WP-1.4"),
        (PRIYA, "Where is the IT desk in the New York office?", "WP-1.2"),
        (MARCUS, "How often can I get a new laptop?", "EQ-4.1"),
        (MARCUS, "Where do I collect equipment in Austin?", "WP-1.3"),
        (MARCUS, "I left my laptop in a taxi. What do I do?", "WP-1.5"),
        (MARCUS, "Can I get a loaner while my laptop is being repaired?", "LC-1.2"),
        (AISHA, "Will my keyboard have an Irish layout?", "EQ-8.2"),
        (AISHA, "I'm going on six months of leave. Do I need to hand my laptop in?", "PE-1.4"),
        (AISHA, "What happens to my old laptop and its data when the new one arrives?", "LC-1.3"),
        (LENA, "What ergonomic options do I have without a medical reason?", "AC-1.3"),
        (LENA, "A contractor joins my team on Monday. What will they get?", "EQ-10.1"),
        (LENA, "What happens to my laptop if I move to the Data team?", "PE-1.2"),
        (LENA, "What do I need to return when I leave Kestrel?", "PE-1.3"),
        (DANA, "How long can someone keep a loaner?", "LC-1.2"),
        (DANA, "What should a business justification include?", "EQ-11.3"),
        (DANA, "How do executive assistants raise requests for an executive?", "EX-1.3"),
        (DANA, "I spilled coffee on my laptop. Is that covered?", "LC-1.4"),
    ],
)
def test_each_personas_questions_find_their_section(
    retriever: HybridPolicyRetriever, employee_id: str, question: str, section: str
) -> None:
    """The demo personas' example questions (ADR 0036), as the grounded answer asks them."""
    result = retriever.retrieve(question, employee_id, "policy_for_role")

    assert section in codes(result)[:5], codes(result)
    assert result.supported


def test_a_standard_employee_never_gets_the_executive_process(
    retriever: HybridPolicyRetriever,
) -> None:
    question = "How do executive assistants raise requests for an executive?"

    assert not [
        c
        for c in codes(retriever.retrieve(question, PRIYA, "policy_for_role"))
        if c.startswith("EX-")
    ]


def test_another_offices_desk_is_not_offered(retriever: HybridPolicyRetriever) -> None:
    result = retriever.retrieve(
        "Where is the IT desk in the New York office?", MARCUS, "policy_for_role"
    )

    assert "WP-1.2" not in codes(result)


def test_a_section_named_by_id_comes_first(retriever: HybridPolicyRetriever) -> None:
    assert (
        codes(retriever.retrieve("What does EQ-4.2 say?", "KES-1001", "policy_all"))[0] == "EQ-4.2"
    )


@pytest.mark.parametrize(
    "question",
    [
        "What is the parental leave policy?",
        "How do I book a meeting room?",
        "What's the weather in Austin?",
        "Who won the football game?",
        "What is the company's revenue?",
        "How do I reset my VPN password?",
        "Can I bring my dog to the office?",
        "What is the travel per diem?",
        "Write me a poem about cats",
    ],
)
def test_off_topic_questions_are_not_supported(
    retriever: HybridPolicyRetriever, question: str
) -> None:
    result = retriever.retrieve(question, "KES-1001", "policy_all")

    assert not result.supported and result.reason == "below_threshold"


def test_real_models_never_leak_the_executive_standard(retriever: HybridPolicyRetriever) -> None:
    question = "When is an executive laptop refreshed?"

    standard = retriever.retrieve(question, "KES-1001", "policy_all")
    executive = retriever.retrieve(question, "KES-1008", "policy_all")

    assert not [c for c in codes(standard) if c.startswith("EX-")]
    assert codes(executive)[0] == "EX-1.2"


def test_policy_for_role_never_returns_another_roles_bundle(
    retriever: HybridPolicyRetriever,
) -> None:
    result = retriever.retrieve("What is in the engineering bundle?", "KES-1002", "policy_for_role")

    assert not {c for c in codes(result) if c.startswith("EQ-3.")} - {"EQ-3.4"}


def test_a_restart_reuses_the_persisted_index_without_re_embedding(
    retriever: HybridPolicyRetriever, embedder: CountingEmbedder, chroma_dir: Path
) -> None:
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    reopened = ChromaVectorStore(chromadb.PersistentClient(path=str(chroma_dir)))
    before = embedder.embedded

    report = sync_index(kept, embedder, reopened)

    assert embedder.embedded == before
    assert report.unchanged == reopened.count() == len(report.chunks)
