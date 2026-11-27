"""Load policy Markdown files into :class:`~kestrel.domain.policy_docs.Document` objects.

Adapted from Week 6's ``policy_rag/corpus.py``. Every file follows this template::

    # <Title>

    Key: Value          (header block: required lineage fields)
    ...

    ## EQ-4.1 Heading   (coded sections; dotted IDs are the citation anchors)
    Roles: a, b         (optional scope lines at the top of a section)
    Locations: dublin
    ...
    ## Revision History (uncoded trailer)

Changes from Week 6: dotted section codes; ``Visibility`` replaces ``Audience`` and
``Region``; per-section ``Roles`` and ``Locations`` lines.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from kestrel.domain.policy_docs import EVERYONE, Document, Section

REQUIRED_HEADER_FIELDS = (
    "Document ID",
    "Version",
    "Effective date",
    "Owner",
    "Applies to",
    "Supersedes",
    "Visibility",
)

# Validated, because a typo would hide a policy from everyone or show a restricted one to all.
VISIBILITIES = ("all", "executive")

_CODE = r"[A-Z]{2,4}-\d+(?:\.\d+)?"
_TITLE = re.compile(r"^# (?P<title>.+)$", re.MULTILINE)
_HEADER_LINE = re.compile(r"^(?P<key>[A-Za-z ]+): (?P<value>.+)$", re.MULTILINE)
_SECTION_HEADING = re.compile(rf"^## (?:(?P<code>{_CODE}) )?(?P<title>.+)$", re.MULTILINE)
_SCOPE_LINE = re.compile(r"^(?P<key>Roles|Locations): (?P<value>.+)$")
_SECTION_CODE_MENTION = re.compile(r"\b([A-Za-z]{2,4}-\d+(?:\.\d+)?)\b")


def parse_document(path: Path) -> Document:
    """Parse one policy Markdown file.

    Args:
        path: A ``.md`` file that follows the corpus template.

    Returns:
        The parsed document.

    Raises:
        ValueError: If the title or a required header field is missing, the effective date
            is not ISO formatted, the visibility is unknown, or a section code repeats.
    """
    text = path.read_text(encoding="utf-8")

    title_match = _TITLE.search(text)
    if title_match is None:
        raise ValueError(f"{path.name}: missing '# ' title line")

    first_heading = _SECTION_HEADING.search(text)
    split_at = first_heading.start() if first_heading else len(text)
    header_block, body = text[:split_at], text[split_at:]

    header = {m["key"].strip(): m["value"].strip() for m in _HEADER_LINE.finditer(header_block)}
    missing = [name for name in REQUIRED_HEADER_FIELDS if name not in header]
    if missing:
        raise ValueError(f"{path.name}: missing header field(s) {', '.join(missing)}")

    try:
        effective_date = date.fromisoformat(header["Effective date"])
    except ValueError as exc:
        raise ValueError(f"{path.name}: Effective date must be YYYY-MM-DD") from exc

    if header["Visibility"] not in VISIBILITIES:
        raise ValueError(f"{path.name}: Visibility must be one of {VISIBILITIES}")

    sections = _parse_sections(body)
    codes = [s.code for s in sections if s.code]
    duplicates = sorted({code for code in codes if codes.count(code) > 1})
    if duplicates:
        raise ValueError(f"{path.name}: duplicate section code(s) {', '.join(duplicates)}")

    return Document(
        title=title_match["title"].strip(),
        doc_id=header["Document ID"],
        version=header["Version"],
        effective_date=effective_date,
        owner=header["Owner"],
        applies_to=header["Applies to"],
        supersedes=header["Supersedes"],
        visibility=header["Visibility"],
        source_file=path.name,
        sections=sections,
        word_count=_count_words(body),
    )


def load_documents(directory: Path) -> list[Document]:
    """Parse every ``.md`` file in a directory, sorted by file name.

    Raises:
        FileNotFoundError: If the directory is missing or holds no ``.md`` files, so a
            misconfigured path fails loudly instead of serving an empty index.
    """
    paths = sorted(directory.glob("*.md"))
    if not paths:
        raise FileNotFoundError(f"{directory}: no .md files to load")
    return [parse_document(path) for path in paths]


def corpus_fingerprint(directory: Path) -> str:
    """Return a 12-character hash of every ``.md`` file's name and contents."""
    digest = hashlib.sha256()
    for path in sorted(directory.glob("*.md")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


@dataclass(frozen=True)
class VersionConflict:
    """Several files claim to be the same policy (same ``doc_id``), newest first."""

    doc_id: str
    versions: tuple[Document, ...]

    @property
    def current(self) -> Document:
        """The version with the latest effective date."""
        return self.versions[0]

    @property
    def superseded(self) -> list[Document]:
        """Older versions that must be quarantined from the index."""
        return list(self.versions[1:])


def find_version_conflicts(documents: list[Document]) -> list[VersionConflict]:
    """Return every ``doc_id`` that more than one file claims, newest version first."""
    by_id: dict[str, list[Document]] = defaultdict(list)
    for doc in documents:
        by_id[doc.doc_id].append(doc)
    return [
        VersionConflict(doc_id, tuple(sorted(docs, key=lambda d: d.effective_date, reverse=True)))
        for doc_id, docs in sorted(by_id.items())
        if len(docs) > 1
    ]


def quarantine_superseded(documents: list[Document]) -> tuple[list[Document], list[str]]:
    """Leave superseded policy versions out: the ingestion gate.

    Returns:
        ``(kept, quarantined)``: documents to index in their original order, and the source
        files left out, so the caller can log and display them.
    """
    quarantined = sorted(
        doc.source_file
        for conflict in find_version_conflicts(documents)
        for doc in conflict.superseded
    )
    return [d for d in documents if d.source_file not in quarantined], quarantined


def find_section_codes(text: str) -> list[str]:
    """Return section codes like ``EQ-4.1`` mentioned in ``text``, uppercased, in order."""
    return [code.upper() for code in _SECTION_CODE_MENTION.findall(text)]


def _count_words(text: str) -> int:
    """Count tokens containing a letter or digit, so markdown like ``|`` or ``##`` is skipped."""
    return sum(1 for token in text.split() if any(char.isalnum() for char in token))


def _parse_sections(body: str) -> tuple[Section, ...]:
    """Split the body on ``##`` headings, reading optional scope lines under each."""
    headings = list(_SECTION_HEADING.finditer(body))
    sections = []
    for current, following in zip(headings, [*headings[1:], None], strict=True):
        end = following.start() if following else len(body)
        text, scope = _split_scope_lines(body[current.end() : end].strip())
        sections.append(
            Section(
                code=current["code"],
                title=current["title"].strip(),
                text=text,
                roles=scope.get("Roles", EVERYONE),
                locations=scope.get("Locations", EVERYONE),
            )
        )
    return tuple(sections)


def _split_scope_lines(text: str) -> tuple[str, dict[str, tuple[str, ...]]]:
    """Take leading ``Roles:``/``Locations:`` lines off a section body."""
    lines = text.splitlines()
    scope: dict[str, tuple[str, ...]] = {}
    while lines and (match := _SCOPE_LINE.match(lines[0].strip())):
        scope[match["key"]] = tuple(v.strip() for v in match["value"].split(","))
        lines.pop(0)
    return "\n".join(lines).strip(), scope
