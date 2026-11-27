"""Section-first chunking (ported from Week 6), plus access fields and a content hash.

Week 6 behaviour kept: one chunk per section, a ``title > section`` context line, overlapping
windows only for sections over ``max_words``, IDs keyed by source file. Changed: chunks carry
the document's visibility and the section's roles and locations, and a content hash that
drives incremental indexing. The ``fixed`` strategy is dropped (Week 6's chunking
experiment rejected it).
"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from kestrel.domain.policy_docs import Document, Section
from kestrel.domain.retrieval import Chunk
from kestrel.retrieval.chunking import DEFAULT_MAX_WORDS, chunk_document
from kestrel.retrieval.corpus import load_documents, quarantine_superseded

POLICY_DIR = Path(__file__).resolve().parents[2] / "policy"
LINEAGE_KEYS = {
    "doc_id",
    "title",
    "version",
    "effective_date",
    "section_code",
    "section_title",
    "source_file",
}


def make_document(
    *sections: Section, source_file: str = "sample.md", visibility: str = "all"
) -> Document:
    return Document(
        title="Kestrel: Sample Standard",
        doc_id="KES-SMP-001",
        version="1.2",
        effective_date=date(2026, 1, 15),
        owner="IT",
        applies_to="All employees",
        supersedes="None",
        visibility=visibility,
        source_file=source_file,
        sections=sections,
        word_count=0,
    )


def body(chunk: Chunk) -> str:
    return chunk.text.split("\n", 1)[1]


SHORT = Section("SMP-1", "Purpose", "This standard exists to test chunking.")
LONG_WORDS = [f"w{i}" for i in range(400)]
LONG = Section("SMP-2", "Rules", " ".join(LONG_WORDS))
HISTORY = Section(None, "Revision History", "| 1.2 | 2026-01-15 | Initial |")
SCOPED = Section("SMP-3.1", "Dublin", "Irish layout.", roles=("sales",), locations=("dublin",))


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    kept, _ = quarantine_superseded(load_documents(POLICY_DIR))
    return [c for doc in kept for c in chunk_document(doc)]


class TestShortSections:
    def test_each_short_section_becomes_exactly_one_chunk(self) -> None:
        chunks = chunk_document(make_document(SHORT, HISTORY))

        assert [body(c) for c in chunks] == [SHORT.text, HISTORY.text]

    def test_chunk_text_is_prefixed_with_title_and_section(self) -> None:
        (chunk,) = chunk_document(make_document(SHORT))

        assert chunk.text.split("\n", 1)[0] == "Kestrel: Sample Standard > SMP-1 Purpose"

    def test_metadata_carries_full_lineage(self) -> None:
        (chunk,) = chunk_document(make_document(SHORT))

        assert chunk.metadata == {
            "doc_id": "KES-SMP-001",
            "title": "Kestrel: Sample Standard",
            "version": "1.2",
            "effective_date": "2026-01-15",
            "section_code": "SMP-1",
            "section_title": "Purpose",
            "source_file": "sample.md",
        }

    def test_uncoded_section_gets_empty_code_and_slug_id(self) -> None:
        (chunk,) = chunk_document(make_document(HISTORY))

        assert chunk.section_code == ""
        assert chunk.chunk_id == "sample.md#revision-history#0"


class TestAccessFields:
    def test_chunks_carry_visibility_roles_and_locations(self) -> None:
        (chunk,) = chunk_document(make_document(SCOPED, visibility="executive"))

        assert (chunk.visibility, chunk.roles, chunk.locations) == (
            "executive",
            ("sales",),
            ("dublin",),
        )

    def test_section_group_is_the_code_before_the_dot(self) -> None:
        (chunk,) = chunk_document(make_document(SCOPED))

        assert chunk.section_group == "SMP-3"


class TestContentHash:
    def test_same_content_same_hash(self) -> None:
        a = chunk_document(make_document(SHORT))[0]
        b = chunk_document(make_document(SHORT))[0]

        assert a.content_hash == b.content_hash
        assert len(a.content_hash) == 16

    @pytest.mark.parametrize(
        "change",
        [
            {"text": "Different words."},
            {"roles": ("engineering",)},
            {"locations": ("dublin",)},
        ],
    )
    def test_text_or_scope_changes_change_the_hash(self, change: dict[str, object]) -> None:
        before = chunk_document(make_document(SHORT))[0]
        after = chunk_document(make_document(replace(SHORT, **change)))[0]  # type: ignore[arg-type]

        assert before.content_hash != after.content_hash

    def test_visibility_changes_change_the_hash(self) -> None:
        """Restricting a document must re-index it, or the old filter fields would linger."""
        before = chunk_document(make_document(SHORT))[0]
        after = chunk_document(make_document(SHORT, visibility="executive"))[0]

        assert before.content_hash != after.content_hash


class TestLongSections:
    def test_windows_respect_max_words(self) -> None:
        chunks = chunk_document(make_document(LONG), max_words=180, overlap=40)

        assert all(len(body(c).split()) <= 180 for c in chunks)

    def test_consecutive_windows_overlap_by_exactly_the_overlap(self) -> None:
        windows = [body(c).split() for c in chunk_document(make_document(LONG), 180, 40)]

        for previous, current in zip(windows, windows[1:], strict=False):
            assert previous[-40:] == current[:40]

    def test_windows_cover_every_word_in_order(self) -> None:
        windows = [body(c).split() for c in chunk_document(make_document(LONG), 180, 40)]

        rebuilt = windows[0] + [word for window in windows[1:] for word in window[40:]]
        assert rebuilt == LONG_WORDS

    def test_window_ids_are_numbered_within_the_section(self) -> None:
        chunks = chunk_document(make_document(LONG), max_words=180, overlap=40)

        assert [c.chunk_id for c in chunks] == [f"sample.md#SMP-2#{i}" for i in range(3)]

    def test_overlap_must_be_smaller_than_window(self) -> None:
        with pytest.raises(ValueError, match="overlap"):
            chunk_document(make_document(SHORT), max_words=40, overlap=40)


class TestRealPolicy:
    def test_every_section_of_the_current_standards_is_indexed(self, chunks: list[Chunk]) -> None:
        kept, _ = quarantine_superseded(load_documents(POLICY_DIR))
        sections = {(d.source_file, s.title): len(s.text.split()) for d in kept for s in d.sections}
        pieces = [(c.metadata["source_file"], c.metadata["section_title"]) for c in chunks]

        assert set(pieces) == set(sections)
        for key, words in sections.items():
            assert (pieces.count(key) > 1) == (words > DEFAULT_MAX_WORDS), key

    def test_chunk_ids_are_unique(self, chunks: list[Chunk]) -> None:
        ids = [c.chunk_id for c in chunks]
        assert len(ids) == len(set(ids))

    def test_every_chunk_has_all_lineage_fields(self, chunks: list[Chunk]) -> None:
        assert all(set(c.metadata) == LINEAGE_KEYS for c in chunks)

    def test_the_superseded_2023_standard_is_not_chunked(self, chunks: list[Chunk]) -> None:
        assert {c.metadata["source_file"] for c in chunks} == {
            "equipment_standard.md",
            "executive_equipment.md",
        }

    def test_only_the_executive_standard_is_restricted(self, chunks: list[Chunk]) -> None:
        restricted = [c for c in chunks if c.visibility != "all"]

        assert {c.metadata["source_file"] for c in restricted} == {"executive_equipment.md"}
        assert {c.section_code for c in restricted} == {"EX-1.1", "EX-1.2", ""}
