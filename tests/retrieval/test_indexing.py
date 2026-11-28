"""Incremental indexing (brief section 4.2): re-embed only what changed, remove what's gone.

Week 6 rebuilt the whole index at startup. Here each chunk's content hash is compared with
the hash the vector store already holds.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from kestrel.adapters.memory.vector_store import InMemoryVectorStore
from kestrel.domain.policy_docs import Document
from kestrel.retrieval.corpus import load_documents, quarantine_superseded
from kestrel.retrieval.indexing import sync_index
from tests.fakes import HashingEmbedder

POLICY_DIR = Path(__file__).resolve().parents[2] / "policy"


@pytest.fixture
def documents() -> list[Document]:
    kept, _ = quarantine_superseded(load_documents(POLICY_DIR))
    return kept


def edit_section(docs: list[Document], code: str, text: str) -> list[Document]:
    return [
        replace(
            d, sections=tuple(replace(s, text=text) if s.code == code else s for s in d.sections)
        )
        for d in docs
    ]


def test_first_sync_embeds_every_chunk_in_one_batch(documents: list[Document]) -> None:
    store, embedder = InMemoryVectorStore(), HashingEmbedder()

    report = sync_index(documents, embedder, store)

    assert report.added == store.count() == len(report.chunks) > 0
    assert (report.updated, report.removed, report.unchanged) == (0, 0, 0)
    assert embedder.calls == [[c.text for c in report.chunks]]


def test_unchanged_corpus_embeds_nothing(documents: list[Document]) -> None:
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    sync_index(documents, embedder, store)
    embedder.calls.clear()

    report = sync_index(documents, embedder, store)

    assert embedder.calls == []
    assert (report.added, report.updated, report.removed) == (0, 0, 0)
    assert report.unchanged == store.count()


def test_editing_one_section_re_embeds_only_that_chunk(documents: list[Document]) -> None:
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    sync_index(documents, embedder, store)
    embedder.calls.clear()

    report = sync_index(edit_section(documents, "EQ-5.1", "Up to three monitors."), embedder, store)

    assert report.updated == 1 and report.added == report.removed == 0
    ((text,),) = embedder.calls
    assert "Up to three monitors." in text


def test_retiring_a_section_removes_its_chunks(documents: list[Document]) -> None:
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    sync_index(documents, embedder, store)
    without = [
        replace(d, sections=tuple(s for s in d.sections if s.code != "EQ-8.2")) for d in documents
    ]

    report = sync_index(without, embedder, store)

    assert report.removed == 1
    assert not [cid for cid in store.hashes() if "#EQ-8.2#" in cid]


def test_retiring_a_document_removes_all_its_chunks(documents: list[Document]) -> None:
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    sync_index(documents, embedder, store)

    report = sync_index([d for d in documents if d.doc_id != "KES-IT-EQ-002"], embedder, store)

    assert report.removed == 5  # EX-1.1 to EX-1.4 and its revision history
    assert not [cid for cid in store.hashes() if cid.startswith("executive_equipment.md")]


def test_restricting_a_document_re_indexes_it(documents: list[Document]) -> None:
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    sync_index(documents, embedder, store)
    restricted = [
        replace(d, visibility="executive") if d.doc_id == "KES-IT-EQ-001" else d for d in documents
    ]

    report = sync_index(restricted, embedder, store)

    standard = [c for c in report.chunks if c.metadata["source_file"] == "equipment_standard.md"]
    assert report.updated == len(standard) and report.added == report.removed == 0


def test_duplicate_chunk_ids_are_rejected_before_anything_is_written(
    documents: list[Document],
) -> None:
    store = InMemoryVectorStore()

    with pytest.raises(ValueError, match="duplicate chunk IDs"):
        sync_index([documents[0], documents[0]], HashingEmbedder(), store)

    assert store.count() == 0
