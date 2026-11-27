"""Hybrid policy retrieval with the access filter resolved from the HR record.

Adapted from Week 6's ``Retriever``: vector and keyword first stages fused with RRF, then a
cross-encoder rerank of the candidate pool. Changes from Week 6:

* The caller passes an employee ID, never a scope. The filter is built here from the
  employee directory and the entitlement catalog, and every first stage applies it before
  scoring. An unknown employee gets nothing.
* Settings come from a named profile; a per-document cap and the no-answer rule apply.
* Each stage is an OpenInference span (replacing Week 6's JSONL query trace); content
  attributes are left out inside :func:`~kestrel.telemetry.redaction.sensitive_content`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from opentelemetry import trace
from opentelemetry.trace import Span

from kestrel.domain.access import access_filter
from kestrel.domain.policy_engine import visibility_class
from kestrel.domain.retrieval import (
    Candidate,
    RetrievalProfile,
    RetrievalResult,
    ScoredChunk,
    cap_per_document,
    reciprocal_rank_fusion,
    support,
)
from kestrel.ports.records import EmployeeDirectory, EntitlementCatalog
from kestrel.ports.retrieval import Embedder, KeywordIndex, Reranker, VectorStore
from kestrel.retrieval.corpus import find_section_codes
from kestrel.telemetry.redaction import REDACTED_ATTRIBUTE, content_allowed

_tracer = trace.get_tracer(__name__)

KIND = "openinference.span.kind"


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
        corpus_fingerprint: str,
    ) -> None:
        self._directory = directory
        self._catalog = catalog
        self._embedder = embedder
        self._store = store
        self._keyword = keyword_index
        self._reranker = reranker
        self._profiles = dict(profiles)
        self._fingerprint = corpus_fingerprint

    def retrieve(self, query: str, employee_id: str, profile: str) -> RetrievalResult:
        """Retrieve passages for the employee under the named profile.

        Raises:
            KeyError: If the profile is unknown.
        """
        settings = self._profiles[profile]
        allowed = content_allowed()
        with _tracer.start_as_current_span("retrieve") as span:
            _common(span, "RETRIEVER", allowed)
            span.set_attributes(
                {
                    "kestrel.retrieval.profile": settings.name,
                    "kestrel.retrieval.mode": settings.mode,
                    "kestrel.retrieval.rerank": settings.rerank,
                    "kestrel.retrieval.top_n": settings.top_n,
                    "kestrel.retrieval.candidate_k": settings.candidate_k,
                    "kestrel.corpus_fingerprint": self._fingerprint,
                }
            )
            if allowed:
                span.set_attribute("input.value", query)
            result = self._run(query, employee_id, settings, allowed)
            span.set_attribute("kestrel.retrieval.supported", result.supported)
            if result.reason:
                span.set_attribute("kestrel.retrieval.reason", result.reason)
            if result.access_class:
                span.set_attribute("kestrel.retrieval.access_class", result.access_class)
            _documents(span, "retrieval.documents", result.passages, allowed)
            return result

    def _run(
        self, query: str, employee_id: str, profile: RetrievalProfile, allowed: bool
    ) -> RetrievalResult:
        employee = self._directory.get(employee_id)
        if employee is None:
            return RetrievalResult(
                (), supported=False, reason="unknown_employee", access_class=None
            )
        entitlements = self._catalog.entitlements()
        where = access_filter(employee, entitlements, profile)
        k = profile.candidate_k
        trace.get_current_span().set_attribute(
            "kestrel.retrieval.filtered_count", self._store.count() - self._store.count(where)
        )

        with _tracer.start_as_current_span("retrieve.vector") as span:
            _common(span, "RETRIEVER", allowed)
            vector = self._store.query(self._embedder.embed_query(query), k, where)
            _scores(span, "retrieval.documents", vector)

        if profile.mode == "hybrid":
            with _tracer.start_as_current_span("retrieve.keyword") as span:
                _common(span, "RETRIEVER", allowed)
                keyword = self._keyword.search(query, k, where)
                _scores(span, "retrieval.documents", keyword)
            with _tracer.start_as_current_span("fuse") as span:
                _common(span, "CHAIN", allowed)
                candidates = reciprocal_rank_fusion(vector, keyword)[:k]
                span.set_attribute("kestrel.fusion.method", "rrf")
                span.set_attribute("kestrel.fusion.candidates", len(candidates))
        else:
            candidates = [
                Candidate(s.chunk, s.score, vector_rank=rank)
                for rank, s in enumerate(vector, start=1)
            ]

        if profile.rerank:
            with _tracer.start_as_current_span("rerank") as span:
                _common(span, "RERANKER", allowed)
                span.set_attribute("reranker.top_k", len(candidates))
                if allowed:
                    span.set_attribute("reranker.query", query)
                ranked = self._reranker.rerank(query, candidates, top_n=len(candidates))
                _documents(span, "reranker.output_documents", ranked[: profile.top_n], False)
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


def _common(span: Span, kind: str, allowed: bool) -> None:
    span.set_attribute(KIND, kind)
    span.set_attribute(REDACTED_ATTRIBUTE, not allowed)


def _scores(span: Span, prefix: str, ranked: Sequence[ScoredChunk]) -> None:
    for i, item in enumerate(ranked):
        span.set_attribute(f"{prefix}.{i}.document.id", item.chunk.chunk_id)
        span.set_attribute(f"{prefix}.{i}.document.score", item.score)


def _documents(span: Span, prefix: str, passages: Sequence[Candidate], content: bool) -> None:
    for i, p in enumerate(passages):
        span.set_attribute(f"{prefix}.{i}.document.id", p.chunk.chunk_id)
        span.set_attribute(f"{prefix}.{i}.document.score", p.score)
        metadata = dict(p.chunk.metadata) | {
            "vector_rank": p.vector_rank,
            "keyword_rank": p.keyword_rank,
            "pre_rerank_rank": p.pre_rerank_rank,
            "rerank_score": p.rerank_score,
        }
        span.set_attribute(f"{prefix}.{i}.document.metadata", json.dumps(metadata))
        if content:
            span.set_attribute(f"{prefix}.{i}.document.content", p.chunk.text)
