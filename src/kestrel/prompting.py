"""Load versioned prompt templates from ``prompts/<name>.v<n>.md``.

The version recorded on traces is the content hash (:attr:`PromptTemplate.version`), so
any edit to a template is visible on the trace even if the file name stays the same.
"""

from __future__ import annotations

import re
from pathlib import Path

from kestrel.domain.prompts import PromptTemplate

_TEMPLATE_ID = re.compile(r"^[a-z][a-z0-9_]*\.v\d+$")


def load_template(directory: Path, template_id: str) -> PromptTemplate:
    """Read one template.

    Raises:
        ValueError: If the ID doesn't look like ``<name>.v<n>``.
        FileNotFoundError: If there's no such file.
    """
    if not _TEMPLATE_ID.match(template_id):
        raise ValueError(f"template IDs look like <name>.v<n>, got {template_id!r}")
    path = directory / f"{template_id}.md"
    if not path.is_file():
        raise FileNotFoundError(f"no prompt template {template_id} in {directory}")
    return PromptTemplate(template_id, path.read_text(encoding="utf-8").strip())
