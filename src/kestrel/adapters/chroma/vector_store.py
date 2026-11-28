"""VectorStore backed by a Chroma collection (adapted from Week 6's Chroma adapter).

Changes from Week 6: upsert and delete for incremental indexing; the content hash and the
access fields are stored with each chunk; the :class:`ChunkFilter` becomes a Chroma
``where`` clause, so filtering happens inside the search, before the top-k cut.

Chroma metadata can't hold lists, so roles and locations are stored twice: as a
comma-joined string (to rebuild the chunk) and as one boolean flag per value (to filter
with ``$or``). Internal keys start with ``k_`` and are stripped on the way out.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import chromadb
from chromadb.api import ClientAPI
from chromadb.config import Settings

from kestrel.domain.retrieval import Chunk, ChunkFilter, ScoredChunk

_PREFIX = "k_"


def persistent_store(path: Path, collection_name: str = "kestrel-policy") -> ChromaVectorStore:
    """A store over an in-process ``PersistentClient`` at ``path`` (never Chroma's server)."""
    path.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(
        path=str(path), settings=Settings(anonymized_telemetry=False)
    )
    return ChromaVectorStore(client, collection_name)


class ChromaVectorStore:
    """Stores chunks in a Chroma collection that uses cosine distance.

    Embeddings are always supplied by the caller, so Chroma's built-in embedding model is
    never loaded. Use ``chromadb.PersistentClient(path)`` for ``.data/chroma`` or
    ``chromadb.EphemeralClient()`` in tests.
    """

    def __init__(self, client: ClientAPI, collection_name: str = "kestrel-policy") -> None:
        self._collection = client.get_or_create_collection(
            name=collection_name,
            configuration={"hnsw": {"space": "cosine"}},
            embedding_function=None,
        )

    def upsert(self, chunks: Sequence[Chunk], embeddings: Sequence[Sequence[float]]) -> None:
        """Insert or replace chunks by ID."""
        if len(chunks) != len(embeddings):
            raise ValueError(f"got {len(chunks)} chunks but {len(embeddings)} embeddings")
        if not chunks:
            return
        self._collection.upsert(
            ids=[c.chunk_id for c in chunks],
            documents=[c.text for c in chunks],
            embeddings=_vectors(embeddings),
            metadatas=[_to_metadata(c) for c in chunks],
        )

    def delete(self, chunk_ids: Sequence[str]) -> None:
        """Remove chunks by ID; unknown IDs are ignored."""
        if chunk_ids:
            self._collection.delete(ids=list(chunk_ids))

    def hashes(self) -> dict[str, str]:
        """Content hash of every stored chunk."""
        result = self._collection.get(include=["metadatas"])
        metadatas = result["metadatas"] or []
        return {
            cid: str(meta[f"{_PREFIX}hash"])
            for cid, meta in zip(result["ids"], metadatas, strict=True)
            if meta
        }

    def query(self, embedding: Sequence[float], k: int, where: ChunkFilter) -> list[ScoredChunk]:
        """Up to ``k`` allowed chunks, most similar first, scored by cosine similarity."""
        total = self.count()
        if total == 0:
            return []
        result = self._collection.query(
            query_embeddings=_vectors([embedding]),
            n_results=min(k, total),
            where=_where(where),
            include=["documents", "metadatas", "distances"],
        )
        ids = result["ids"][0]
        documents = (result["documents"] or [[]])[0]
        metadatas = (result["metadatas"] or [[]])[0]
        distances = (result["distances"] or [[]])[0]
        return [
            ScoredChunk(_from_row(cid, text or "", meta or {}), 1.0 - distance)
            for cid, text, meta, distance in zip(ids, documents, metadatas, distances, strict=True)
        ]

    def count(self, where: ChunkFilter | None = None) -> int:
        """How many chunks are stored, or how many the filter allows."""
        if where is None:
            return self._collection.count()
        return len(self._collection.get(where=_where(where), include=[])["ids"])


def _vectors(embeddings: Sequence[Sequence[float]]) -> Any:
    """Plain float lists; Chroma's stubs only name numpy arrays and flat sequences."""
    return [list(map(float, e)) for e in embeddings]


def _to_metadata(chunk: Chunk) -> dict[str, str | bool]:
    meta: dict[str, str | bool] = dict(chunk.metadata)
    meta |= {
        f"{_PREFIX}visibility": chunk.visibility,
        f"{_PREFIX}roles": ",".join(chunk.roles),
        f"{_PREFIX}locations": ",".join(chunk.locations),
        f"{_PREFIX}group": chunk.section_group,
        f"{_PREFIX}hash": chunk.content_hash,
    }
    meta |= {f"{_PREFIX}r_{role}": True for role in chunk.roles}
    meta |= {f"{_PREFIX}l_{location}": True for location in chunk.locations}
    return meta


def _from_row(chunk_id: str, text: str, meta: Mapping[str, Any]) -> Chunk:
    return Chunk(
        chunk_id=chunk_id,
        text=text,
        metadata={k: str(v) for k, v in meta.items() if not k.startswith(_PREFIX)},
        visibility=str(meta[f"{_PREFIX}visibility"]),
        roles=tuple(str(meta[f"{_PREFIX}roles"]).split(",")),
        locations=tuple(str(meta[f"{_PREFIX}locations"]).split(",")),
    )


def _where(where: ChunkFilter) -> dict[str, Any]:
    clauses: list[dict[str, Any]] = [{f"{_PREFIX}visibility": {"$in": sorted(where.visibility)}}]
    for kind, values in (("r", where.roles), ("l", where.locations)):
        if values is not None:
            clauses.append(_any_of([{f"{_PREFIX}{kind}_{v}": True} for v in sorted(values)]))
    if where.section_groups is not None:
        clauses.append({f"{_PREFIX}group": {"$in": sorted(where.section_groups) or [""]}})
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


def _any_of(options: list[dict[str, Any]]) -> dict[str, Any]:
    return options[0] if len(options) == 1 else {"$or": options}
