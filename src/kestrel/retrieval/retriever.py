"""Hybrid policy retrieval with the access filter resolved from the HR record.

Adapted from Week 6's ``Retriever``: vector and keyword first stages fused with RRF, then a
cross-encoder rerank of the candidate pool. Changes from Week 6:

* The caller passes an employee ID, never a scope. The filter is built here from the
  employee directory and the entitlement catalog, and every first stage applies it before
  scoring. An unknown employee gets nothing.
* Settings come from a named profile; a per-document cap and the no-answer rule apply.
"""

from __future__ import annotations

from collections.abc import Mapping

from kestrel.domain.access import access_filter
from kestrel.domain.policy_engine import visibility_class
from kestrel.domain.retrieval import (
    Candidate,
    RetrievalProfile,
    RetrievalResult,
    cap_per_document,
    reciprocal_rank_fusion,
    support,
)
from kestrel.ports.records import EmployeeDirectory, EntitlementCatalog
from kestrel.ports.retrieval import Embedder, KeywordIndex, Reranker, VectorStore
from kestrel.retrieval.corpus import find_section_codes


class HybridPolicyRetriever:
    """The :class:`~kestrel.ports.retrieval.PolicyRetriever` used by every pipeline."""

    def __init__(
        self,
        *,
        directory: EmployeeDirectory,
        catalog: EntitlementCatalog,
        embedder: Embedder,
        store: VectorStore,
        keyword_index: KeywordIndex,
        reranker: Reranker,
        profiles: Mapping[str, RetrievalProfile],
    ) -> None:
        self._directory = directory
        self._catalog = catalog
        self._embedder = embedder
        self._store = store
        self._keyword = keyword_index
        self._reranker = reranker
        self._profiles = dict(profiles)

    def retrieve(self, query: str, employee_id: str, profile: str) -> RetrievalResult:
        """Retrieve passages for the employee under the named profile.

        Raises:
            KeyError: If the profile is unknown.
        """
        return self._run(query, employee_id, self._profiles[profile])

    def _run(self, query: str, employee_id: str, profile: RetrievalProfile) -> RetrievalResult:
        employee = self._directory.get(employee_id)
        if employee is None:
            return RetrievalResult(
                (), supported=False, reason="unknown_employee", access_class=None
            )
        entitlements = self._catalog.entitlements()
        where = access_filter(employee, entitlements, profile)
        k = profile.candidate_k
        vector = self._store.query(self._embedder.embed_query(query), k, where)
        if profile.mode == "hybrid":
            keyword = self._keyword.search(query, k, where)
            candidates = reciprocal_rank_fusion(vector, keyword)[:k]
        else:
            candidates = [
                Candidate(s.chunk, s.score, vector_rank=rank)
                for rank, s in enumerate(vector, start=1)
            ]

        if profile.rerank:
            ranked = self._reranker.rerank(query, candidates, top_n=len(candidates))
        else:
            ranked = candidates

        ranked = _named_first(query, ranked)
        passages = tuple(cap_per_document(ranked, profile.max_chunks_per_doc)[: profile.top_n])
        reason = support(passages, profile.min_score)
        return RetrievalResult(
            passages,
            supported=reason is None,
            reason=reason,
            access_class=visibility_class(employee, entitlements),
        )


def _named_first(query: str, ranked: list[Candidate]) -> list[Candidate]:
    """Move sections the query names by ID (``EQ-4.2``) to the front, keeping order.

    Embeddings and the cross-encoder can't read opaque IDs, so an employee who asks about
    a section by its ID would otherwise not always get it first. Only candidates that
    passed the access filter can be moved, so naming a restricted section reveals nothing.
    """
    named = set(find_section_codes(query))
    if not named:
        return ranked
    return sorted(ranked, key=lambda c: c.chunk.section_code not in named)
