"""Split policy documents into retrievable chunks (adapted from Week 6's ``chunking.py``).

Section first: every ``##`` section is its own chunk, so a chunk never mixes topics and
always maps to one citable section ID. Only a section longer than ``max_words`` is split
into windows of ``max_words`` words that overlap by ``overlap`` words. 180 words fits
all-MiniLM-L6-v2's 256 word-piece limit; the 20% overlap keeps a sentence that straddles
a boundary whole in at least one window.

Each chunk's text starts with a ``<title> > <code> <section title>`` context line.

Changes from Week 6: chunks carry the document's visibility and the section's roles and
locations (the access filter needs them) and a content hash (incremental indexing needs
it). The ``fixed`` strategy and the no-context-line option are dropped: Week 6's chunking
experiment rejected both.
"""

from __future__ import annotations

import re

from kestrel.domain.policy_docs import Document, Section
from kestrel.domain.retrieval import Chunk

DEFAULT_MAX_WORDS = 180
DEFAULT_OVERLAP = 40


def chunk_document(
    doc: Document, max_words: int = DEFAULT_MAX_WORDS, overlap: int = DEFAULT_OVERLAP
) -> list[Chunk]:
    """Split one document into chunks, section by section.

    Returns:
        Chunks in document order. IDs look like ``<source_file>#<section>#<window>``; they
        are keyed by source file, never by ``doc_id``, because two versions of a policy can
        share one ``doc_id``.

    Raises:
        ValueError: If ``overlap`` is not smaller than ``max_words``.
    """
    if not 0 <= overlap < max_words:
        raise ValueError(f"overlap ({overlap}) must be >= 0 and smaller than max_words")
    chunks = []
    for section in doc.sections:
        context = f"{doc.title} > {section.label}\n"
        for index, window in enumerate(_windows(section.text, max_words, overlap)):
            chunks.append(
                Chunk(
                    chunk_id=f"{doc.source_file}#{section.code or _slug(section.title)}#{index}",
                    text=f"{context}{window}",
                    metadata=_metadata(doc, section),
                    visibility=doc.visibility,
                    roles=section.roles,
                    locations=section.locations,
                )
            )
    return chunks


def _windows(text: str, max_words: int, overlap: int) -> list[str]:
    """Return the text unchanged if it fits, else overlapping word windows."""
    words = text.split()
    if len(words) <= max_words:
        return [text]  # keeps line breaks, so markdown tables stay readable
    step = max_words - overlap
    return [
        " ".join(words[start : start + max_words]) for start in range(0, len(words) - overlap, step)
    ]


def _slug(title: str) -> str:
    """Turn a heading like ``Revision History`` into ``revision-history``."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def _metadata(doc: Document, section: Section) -> dict[str, str]:
    """Lineage fields stored with every chunk; all strings, as vector stores require."""
    return {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "version": doc.version,
        "effective_date": doc.effective_date.isoformat(),
        "section_code": section.code or "",
        "section_title": section.title,
        "source_file": doc.source_file,
    }
