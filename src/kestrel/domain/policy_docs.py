"""Parsed policy documents. Adapted from Week 6's ``domain.Section`` and ``domain.Document``.

Changes from Week 6: section codes may be dotted (``EQ-4.1``); a document has a
``visibility`` instead of ``audience``/``region``; a section may narrow who it applies to
with ``roles`` and ``locations``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

EVERYONE = ("all",)


@dataclass(frozen=True)
class Section:
    """One ``##`` section of a policy document.

    Attributes:
        code: Section ID such as ``"EQ-4.1"``, or None for uncoded sections.
        title: Heading text after the code.
        text: Body with scope lines removed and surrounding whitespace stripped.
        roles: Bundle IDs the section applies to, or ``("all",)``.
        locations: Offices the section applies to, or ``("all",)``.
    """

    code: str | None
    title: str
    text: str
    roles: tuple[str, ...] = EVERYONE
    locations: tuple[str, ...] = EVERYONE

    @property
    def label(self) -> str:
        """``"<code> <title>"``, or just the title for uncoded sections."""
        return f"{self.code} {self.title}" if self.code else self.title


@dataclass(frozen=True)
class Document:
    """A parsed policy document with its lineage metadata.

    Attributes:
        title: The H1 heading.
        doc_id: Stable policy ID, shared across versions.
        version: Version string from the header.
        effective_date: When this version took effect.
        owner: Owning department and role.
        applies_to: Population covered.
        supersedes: Previous version replaced, or ``"None"``.
        visibility: ``"all"`` or a restricted class such as ``"executive"``.
        source_file: File name the document was loaded from.
        sections: Sections in file order.
        word_count: Words in the body after the header block.
    """

    title: str
    doc_id: str
    version: str
    effective_date: date
    owner: str
    applies_to: str
    supersedes: str
    visibility: str
    source_file: str
    sections: tuple[Section, ...]
    word_count: int

    def section(self, code: str) -> Section:
        """Return the section with this code.

        Raises:
            KeyError: If no section has the code.
        """
        for section in self.sections:
            if section.code == code:
                return section
        raise KeyError(f"{self.source_file}: no section {code}")
