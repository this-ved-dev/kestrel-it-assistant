"""The cached policy context for one visibility class (prompt segment 3, ADR 0004).

Built only from documents the class may see, so a restricted section can never sit in a
prefix shared with an employee who may not read it. The output is deterministic: the same
documents and grants always give the same bytes, which is what makes the prefix cacheable.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from kestrel.domain.policy_docs import EVERYONE, Document


def policy_context(documents: Sequence[Document], grants: Collection[str]) -> str:
    """Every coded section of the visible documents, by document ID then file order."""
    parts: list[str] = []
    for doc in sorted((d for d in documents if d.visibility in grants), key=lambda d: d.doc_id):
        parts.append(
            f"# {doc.title}\nDocument {doc.doc_id}, version {doc.version}, "
            f"effective {doc.effective_date.isoformat()}"
        )
        for section in doc.sections:
            if section.code is None:
                continue
            lines = [f"## {section.label}"]
            if section.roles != EVERYONE:
                lines.append("Applies to roles: " + ", ".join(section.roles))
            if section.locations != EVERYONE:
                lines.append("Applies to locations: " + ", ".join(section.locations))
            lines.append(section.text)
            parts.append("\n".join(lines))
    return "\n\n".join(parts)
