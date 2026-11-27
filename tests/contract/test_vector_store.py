"""VectorStore contract (ported from Week 6's Chroma tests), run against every adapter.

Added: delete, stored content hashes for incremental indexing, and the access filter
applied inside the store, before similarity ranking.
"""

import uuid
from collections.abc import Iterator

import chromadb
import pytest

from kestrel.adapters.chroma.vector_store import ChromaVectorStore
from kestrel.adapters.memory.vector_store import InMemoryVectorStore
from kestrel.domain.retrieval import Chunk, ChunkFilter
from kestrel.ports.retrieval import VectorStore

EVERYTHING = ChunkFilter(visibility=frozenset({"all", "executive"}))
STANDARD = ChunkFilter(visibility=frozenset({"all"}))


@pytest.fixture(params=["memory", "chroma"])
def store(request: pytest.FixtureRequest) -> Iterator[VectorStore]:
    if request.param == "memory":
        yield InMemoryVectorStore()
    else:
        # Ephemeral clients share process state, so each test gets its own collection.
        yield ChromaVectorStore(chromadb.EphemeralClient(), collection_name=f"t-{uuid.uuid4().hex}")


def chunk(
    chunk_id: str,
    text: str = "text",
    *,
    code: str = "EQ-1.1",
    visibility: str = "all",
    roles: tuple[str, ...] = ("all",),
    locations: tuple[str, ...] = ("all",),
) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        text=text,
        metadata={
            "doc_id": "KES-IT-EQ-001",
            "title": "Equipment Standard",
            "version": "3.1",
            "effective_date": "2026-07-01",
            "section_code": code,
            "section_title": "Title",
            "source_file": "equipment_standard.md",
        },
        visibility=visibility,
        roles=roles,
        locations=locations,
    )


def ids(results) -> list[str]:  # type: ignore[no-untyped-def]
    return [r.chunk.chunk_id for r in results]


def test_satisfies_the_port(store: VectorStore) -> None:
    assert isinstance(store, VectorStore)


def test_starts_empty_and_counts_upserted_chunks(store: VectorStore) -> None:
    assert store.count() == 0
    store.upsert([chunk("a")], [[1.0, 0.0]])
    assert store.count() == 1


def test_query_ranks_the_most_similar_chunk_first(store: VectorStore) -> None:
    store.upsert([chunk("north"), chunk("east")], [[0.0, 1.0], [1.0, 0.0]])

    results = store.query([0.1, 0.9], k=2, where=EVERYTHING)

    assert ids(results) == ["north", "east"]
    assert results[0].score == pytest.approx(0.9939, abs=1e-3)  # cosine similarity


def test_round_trips_text_metadata_and_access_fields(store: VectorStore) -> None:
    original = chunk(
        "x", "Up to two monitors.", roles=("engineering", "finance"), locations=("dublin",)
    )
    store.upsert([original], [[1.0, 0.0]])

    (result,) = store.query([1.0, 0.0], k=1, where=EVERYTHING)

    assert result.chunk == original


def test_k_larger_than_the_collection_returns_everything(store: VectorStore) -> None:
    store.upsert([chunk("a"), chunk("b")], [[1.0, 0.0], [0.0, 1.0]])

    assert len(store.query([1.0, 0.0], k=10, where=EVERYTHING)) == 2


def test_query_on_an_empty_store_returns_nothing(store: VectorStore) -> None:
    assert store.query([1.0, 0.0], k=3, where=EVERYTHING) == []


def test_upserting_an_id_again_replaces_it(store: VectorStore) -> None:
    store.upsert([chunk("a", "old")], [[1.0, 0.0]])
    store.upsert([chunk("a", "new")], [[1.0, 0.0]])

    assert store.count() == 1
    assert store.query([1.0, 0.0], k=1, where=EVERYTHING)[0].chunk.text == "new"


def test_mismatched_chunk_and_embedding_counts_are_rejected(store: VectorStore) -> None:
    with pytest.raises(ValueError, match="2 chunks but 1 embeddings"):
        store.upsert([chunk("a"), chunk("b")], [[1.0, 0.0]])


def test_delete_removes_chunks_and_ignores_unknown_ids(store: VectorStore) -> None:
    store.upsert([chunk("a"), chunk("b")], [[1.0, 0.0], [0.0, 1.0]])

    store.delete(["a", "missing"])

    assert ids(store.query([1.0, 0.0], k=5, where=EVERYTHING)) == ["b"]


def test_count_with_a_filter_counts_only_allowed_chunks(store: VectorStore) -> None:
    store.upsert(
        [chunk("std"), chunk("exec", visibility="executive"), chunk("eng", roles=("engineering",))],
        [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]],
    )

    assert store.count() == 3
    assert store.count(STANDARD) == 2
    assert store.count(ChunkFilter(frozenset({"all"}), roles=frozenset({"all"}))) == 1


def test_hashes_report_each_stored_chunks_content_hash(store: VectorStore) -> None:
    a, b = chunk("a", "one"), chunk("b", "two")
    store.upsert([a, b], [[1.0, 0.0], [0.0, 1.0]])

    assert store.hashes() == {"a": a.content_hash, "b": b.content_hash}


class TestAccessFilter:
    def test_restricted_chunks_never_come_back_even_when_most_similar(
        self, store: VectorStore
    ) -> None:
        store.upsert(
            [chunk("exec", code="EX-1.2", visibility="executive"), chunk("std")],
            [[1.0, 0.0], [0.0, 1.0]],
        )

        assert ids(store.query([1.0, 0.0], k=2, where=STANDARD)) == ["std"]

    def test_filtering_happens_before_k_is_applied(self, store: VectorStore) -> None:
        """Filtering after a top-k cut would return fewer than k allowed chunks."""
        restricted = [chunk(f"x{i}", visibility="executive") for i in range(5)]
        store.upsert([*restricted, chunk("std")], [[1.0, 0.0]] * 5 + [[0.0, 1.0]])

        assert ids(store.query([1.0, 0.0], k=1, where=STANDARD)) == ["std"]

    def test_role_filter_keeps_sections_for_everyone_and_the_employees_bundle(
        self, store: VectorStore
    ) -> None:
        store.upsert(
            [chunk("all"), chunk("eng", roles=("engineering",)), chunk("sales", roles=("sales",))],
            [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]],
        )
        sales = ChunkFilter(frozenset({"all"}), roles=frozenset({"all", "sales"}))

        assert sorted(ids(store.query([1.0, 0.0], k=5, where=sales))) == ["all", "sales"]

    def test_location_and_section_group_filters(self, store: VectorStore) -> None:
        store.upsert(
            [chunk("dub", code="EQ-8.2", locations=("dublin",)), chunk("cat", code="EQ-2.1")],
            [[1.0, 0.0], [1.0, 0.0]],
        )
        new_york = ChunkFilter(frozenset({"all"}), locations=frozenset({"all", "new_york"}))
        catalog = ChunkFilter(frozenset({"all"}), section_groups=frozenset({"EQ-2"}))

        assert ids(store.query([1.0, 0.0], k=5, where=new_york)) == ["cat"]
        assert ids(store.query([1.0, 0.0], k=5, where=catalog)) == ["cat"]
