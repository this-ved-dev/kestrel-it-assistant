"""Incremental indexing: embed only new or changed chunks, delete retired ones.

Week 6 rebuilt the whole index at startup. Here each chunk's content hash is compared with
the hash the vector store holds for that chunk ID. The store is the only record of what
was indexed, so there is no separate manifest to drift from it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.policy_docs import Document
from kestrel.domain.retrieval import Chunk
from kestrel.ports.retrieval import Embedder, VectorStore
from kestrel.retrieval.chunking import DEFAULT_MAX_WORDS, DEFAULT_OVERLAP, chunk_document


@dataclass(frozen=True)
class IndexReport:
    """What one sync did.

    Attributes:
        chunks: Every current chunk, in document order (feed these to the keyword index).
        added: Chunks embedded for the first time.
        updated: Chunks re-embedded because their content hash changed.
        removed: Chunks deleted because their section or document is gone.
        unchanged: Chunks left as they were.
    """

    chunks: tuple[Chunk, ...]
    added: int
    updated: int
    removed: int
    unchanged: int


def sync_index(
    documents: Sequence[Document],
    embedder: Embedder,
    store: VectorStore,
    *,
    max_words: int = DEFAULT_MAX_WORDS,
    overlap: int = DEFAULT_OVERLAP,
) -> IndexReport:
    """Bring the vector store in line with the documents, embedding as little as possible.

    Pass only current documents: quarantine superseded versions first.

    Raises:
        ValueError: If two chunks share an ID.
    """
    chunks = [c for doc in documents for c in chunk_document(doc, max_words, overlap)]
    ids = [c.chunk_id for c in chunks]
    if len(ids) != len(set(ids)):
        duplicates = sorted({cid for cid in ids if ids.count(cid) > 1})
        raise ValueError(f"duplicate chunk IDs: {', '.join(duplicates)}")

    stored = store.hashes()
    stale = sorted(set(stored) - set(ids))
    to_embed = [c for c in chunks if stored.get(c.chunk_id) != c.content_hash]
    if stale:
        store.delete(stale)
    if to_embed:
        store.upsert(to_embed, embedder.embed_documents([c.text for c in to_embed]))

    updated = sum(1 for c in to_embed if c.chunk_id in stored)
    return IndexReport(
        chunks=tuple(chunks),
        added=len(to_embed) - updated,
        updated=updated,
        removed=len(stale),
        unchanged=len(chunks) - len(to_embed),
    )
