"""Parsing policy Markdown into Documents.

Adapted from Week 6's test_corpus_parser.py and test_data_quality.py: dotted section IDs, a
Visibility header and section-level scope lines replace Week 6's Audience/Region headers.
"""

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from kestrel.retrieval.corpus import (
    corpus_fingerprint,
    find_section_codes,
    find_version_conflicts,
    load_documents,
    parse_document,
    quarantine_superseded,
)

POLICY_DIR = Path(__file__).resolve().parents[2] / "policy"
STALE = "equipment_standard_2023.md"  # built in tmp_path, never in the repo

SAMPLE = """\
# Kestrel Analytics: Sample Standard

Document ID: KES-IT-SMP-001
Version: 1.2
Effective date: 2026-01-15
Owner: IT, Director
Applies to: All employees
Supersedes: None
Visibility: all

## SMP-1.1 Purpose

This standard exists to test the parser.

## SMP-2.1 Engineering rules

Roles: engineering, data_science
Locations: dublin

Rule one. Rule two.

## Revision History

| Version | Date | Summary |
|---|---|---|
| 1.2 | 2026-01-15 | Initial |
"""


@pytest.fixture
def sample_file(tmp_path: Path) -> Path:
    path = tmp_path / "sample_standard.md"
    path.write_text(SAMPLE)
    return path


def test_parses_header_fields(sample_file: Path) -> None:
    doc = parse_document(sample_file)

    assert doc.title == "Kestrel Analytics: Sample Standard"
    assert doc.doc_id == "KES-IT-SMP-001"
    assert doc.version == "1.2"
    assert doc.effective_date == date(2026, 1, 15)
    assert doc.owner == "IT, Director"
    assert doc.applies_to == "All employees"
    assert doc.supersedes == "None"
    assert doc.visibility == "all"
    assert doc.source_file == "sample_standard.md"


def test_parses_dotted_section_codes_in_order(sample_file: Path) -> None:
    doc = parse_document(sample_file)

    assert [(s.code, s.title) for s in doc.sections] == [
        ("SMP-1.1", "Purpose"),
        ("SMP-2.1", "Engineering rules"),
        (None, "Revision History"),
    ]


def test_section_scope_lines_are_parsed_and_removed_from_the_text(sample_file: Path) -> None:
    doc = parse_document(sample_file)
    rules = doc.section("SMP-2.1")

    assert rules.roles == ("engineering", "data_science")
    assert rules.locations == ("dublin",)
    assert rules.text == "Rule one. Rule two."


def test_sections_without_scope_lines_apply_to_everyone(sample_file: Path) -> None:
    purpose = parse_document(sample_file).section("SMP-1.1")

    assert purpose.roles == ("all",)
    assert purpose.locations == ("all",)


def test_section_lookup_by_code(sample_file: Path) -> None:
    doc = parse_document(sample_file)

    assert doc.section("SMP-1.1").title == "Purpose"
    with pytest.raises(KeyError):
        doc.section("SMP-9.9")


def test_word_count_covers_body_words_only(sample_file: Path) -> None:
    """Header lines and markdown syntax (``##``, ``|``, ``---``) are not words."""
    doc = parse_document(sample_file)

    # SMP-1.1 Purpose (2) + sentence (7) + SMP-2.1 Engineering rules (3)
    # + Roles line (3) + Locations line (2) + sentence (4)
    # + Revision History (2) + table header (3) + table row (3) = 29
    assert doc.word_count == 29


def test_malformed_date_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "bad_date.md"
    path.write_text(SAMPLE.replace("2026-01-15\nOwner", "15/01/2026\nOwner"))

    with pytest.raises(ValueError, match=r"bad_date\.md.*Effective date"):
        parse_document(path)


def test_duplicate_section_codes_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "dupes.md"
    path.write_text(SAMPLE.replace("## SMP-2.1 Engineering", "## SMP-1.1 Engineering"))

    with pytest.raises(ValueError, match=r"dupes\.md.*SMP-1\.1"):
        parse_document(path)


def test_missing_header_field_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "broken.md"
    path.write_text(SAMPLE.replace("Owner: IT, Director\n", ""))

    with pytest.raises(ValueError, match="Owner"):
        parse_document(path)


def test_unknown_visibility_is_rejected(tmp_path: Path) -> None:
    """A typo would silently hide a policy from everyone, or show a restricted one to all."""
    path = tmp_path / "scoped.md"
    path.write_text(SAMPLE.replace("Visibility: all", "Visibility: everyone"))

    with pytest.raises(ValueError, match="Visibility"):
        parse_document(path)


def test_missing_title_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "untitled.md"
    path.write_text(SAMPLE.replace("# Kestrel Analytics: Sample Standard\n", ""))

    with pytest.raises(ValueError, match="title"):
        parse_document(path)


def test_load_documents_rejects_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_documents(tmp_path / "nope")


def test_load_documents_rejects_directory_without_markdown(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="no .md files"):
        load_documents(tmp_path)


def test_find_section_codes_handles_dotted_ids() -> None:
    assert find_section_codes("Do EQ-4.1 and eq-5.1 differ from EX-1.2 or EQ-3?") == [
        "EQ-4.1",
        "EQ-5.1",
        "EX-1.2",
        "EQ-3",
    ]
    assert find_section_codes("no codes here, just a-1 thing") == []


def test_fingerprint_changes_when_a_file_changes(tmp_path: Path, sample_file: Path) -> None:
    before = corpus_fingerprint(tmp_path)
    sample_file.write_text(SAMPLE.replace("Rule one.", "Rule uno."))

    assert corpus_fingerprint(tmp_path) != before
    assert len(before) == 12


def stale_copy(text: str) -> str:
    """The current standard as an older version claiming the same document ID."""
    return (
        text.replace("Version: 3.2", "Version: 2.0")
        .replace("Effective date: 2026-11-01", "Effective date: 2023-03-01")
        .replace("refreshed every 48 months", "refreshed every 36 months")
    )


@pytest.fixture
def with_stale_copy(tmp_path: Path) -> Path:
    """The repo's policy documents, plus a superseded copy of the standard."""
    for path in POLICY_DIR.glob("*.md"):
        (tmp_path / path.name).write_text(path.read_text())
    standard = (POLICY_DIR / "equipment_standard.md").read_text()
    (tmp_path / STALE).write_text(stale_copy(standard))
    return tmp_path


class TestRepoCorpus:
    """The ingestion gate, against the real documents plus a superseded copy (ADR 0036)."""

    def test_the_superseded_copy_conflicts_with_the_current_standard(
        self, with_stale_copy: Path
    ) -> None:
        (conflict,) = find_version_conflicts(load_documents(with_stale_copy))

        assert conflict.doc_id == "KES-IT-EQ-001"
        assert conflict.current.source_file == "equipment_standard.md"
        assert [d.source_file for d in conflict.superseded] == [STALE]

    def test_quarantine_leaves_out_the_superseded_copy_by_name(self, with_stale_copy: Path) -> None:
        docs = load_documents(with_stale_copy)

        kept, quarantined = quarantine_superseded(docs)

        assert quarantined == [STALE]
        assert [d.source_file for d in kept] == [
            d.source_file for d in docs if d.source_file != STALE
        ]

    def test_newest_effective_date_wins_regardless_of_file_order(
        self, with_stale_copy: Path
    ) -> None:
        docs = load_documents(with_stale_copy)
        current = next(d for d in docs if d.source_file == "equipment_standard.md")

        (conflict,) = find_version_conflicts([*reversed(docs), replace(current)])

        assert conflict.current.source_file == "equipment_standard.md"

    def test_the_repo_corpus_passes_unchanged(self) -> None:
        docs = load_documents(POLICY_DIR)

        assert quarantine_superseded(docs) == (docs, [])

    def test_only_executive_equipment_is_restricted(self) -> None:
        kept, _ = quarantine_superseded(load_documents(POLICY_DIR))

        restricted = {d.source_file for d in kept if d.visibility != "all"}
        assert restricted == {"executive_equipment.md"}
        assert {d.visibility for d in kept} == {"all", "executive"}

    def test_section_code_prefixes_are_unique_across_current_policies(self) -> None:
        """An ID like EQ-4.1 must name one section, or exact-code search is ambiguous."""
        kept, _ = quarantine_superseded(load_documents(POLICY_DIR))
        codes = [s.code for d in kept for s in d.sections if s.code]

        assert len(codes) == len(set(codes))
