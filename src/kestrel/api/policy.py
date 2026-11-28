"""The Policy page's sections, filtered by who is asking (brief section 4.2; ADR 0010).

The filter is the retrieval access filter for ``policy_all``, built from the employee's HR
record and the entitlement data, so the page shows exactly the sections that retrieval
could cite to that employee. Nothing in the request can widen it. A section the employee
may not see is indistinguishable from one that doesn't exist.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, ConfigDict

from kestrel.domain.access import access_filter
from kestrel.domain.models import Employee
from kestrel.domain.policy_docs import Document, Section
from kestrel.domain.retrieval import Chunk, RetrievalProfile
from kestrel.ports.records import EntitlementCatalog

POLICY_PAGE_PROFILE = "policy_all"


class PolicySection(BaseModel):
    """One citable section of a policy document, keyed by its section ID."""

    model_config = ConfigDict(extra="forbid")

    section_id: str
    title: str
    text: str
    document_title: str
    doc_id: str
    version: str
    effective_date: date


@dataclass(frozen=True)
class PolicyLibrary:
    """The current (non-superseded) policy documents and who may read each section.

    Attributes:
        documents: The documents the index holds, superseded versions left out.
        entitlements: Read per call, so a visibility edit applies at once.
        profile: The retrieval profile whose access filter the page uses.
    """

    documents: Sequence[Document]
    entitlements: EntitlementCatalog
    profile: RetrievalProfile

    def visible_to(self, employee: Employee) -> list[PolicySection]:
        """Every coded section the employee may see, in document and file order."""
        where = access_filter(employee, self.entitlements.entitlements(), self.profile)
        return [
            _view(document, section)
            for document in self.documents
            for section in document.sections
            if section.code and where.allows(_chunk(document, section))
        ]

    def section(self, employee: Employee, section_id: str) -> PolicySection | None:
        """The section if the employee may see it; None if it's missing or restricted."""
        return next((s for s in self.visible_to(employee) if s.section_id == section_id), None)


def _chunk(document: Document, section: Section) -> Chunk:
    """The section as the access filter sees a chunk of it."""
    return Chunk(
        chunk_id=f"{document.source_file}#{section.code}",
        text="",
        metadata={"section_code": section.code or ""},
        visibility=document.visibility,
        roles=section.roles,
        locations=section.locations,
    )


def _view(document: Document, section: Section) -> PolicySection:
    return PolicySection(
        section_id=section.code or "",
        title=section.title,
        text=section.text,
        document_title=document.title,
        doc_id=document.doc_id,
        version=document.version,
        effective_date=document.effective_date,
    )
