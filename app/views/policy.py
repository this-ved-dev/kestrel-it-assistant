"""Policy: the sections the signed-in employee may see, by document (brief 4.2; M6).

- Sections come from ``GET /v1/conversations/{id}/policy``. The API filters them by the
  employee's HR record (ADR 0010); nothing the page sends can widen that.
- Each section's heading is anchored at its section ID (``#EQ-4.1``), and its text is
  plain text (``st.text``): no Markdown or HTML in it renders.
- Citation chips open this page with ``?section=<section ID>``. That section is fetched
  from ``GET .../policy/{section ID}`` and shown first. A section that doesn't exist and
  one the employee may not see get the same message, so the page reveals neither.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import streamlit as st

from app import session
from app.api_client import ApiError, ApiUnavailableError

UNREACHABLE = "The policy can't be reached right now. Please try again in a moment."
EXPIRED = "This session has ended. Sign out and sign in again to read the policy."
SECTION_ID = re.compile(r"^[A-Z]{1,8}-\d{1,3}(\.\d{1,3}){0,3}$")


def not_found(section_id: str) -> str:
    """The same words for a missing section and a restricted one.

    The ID comes from the URL, and this message renders Markdown, so it's repeated only
    when it has the shape of a section ID.
    """
    which = f"Section {section_id}" if SECTION_ID.fullmatch(section_id) else "That section"
    return f"{which} isn't available. The sections you can read are below."


def heading(section: Mapping[str, Any]) -> str:
    """The heading: section ID and title, from the repository's corpus (as citation chips)."""
    return f"{section.get('section_id', '')} {section.get('title', '')}"


def requested() -> str | None:
    """The ``?section=`` a citation chip opened the page with."""
    value = st.query_params.get("section")
    return value if isinstance(value, str) and value else None


def fetch_section(conversation: str, section_id: str) -> dict[str, Any] | None:
    """The section, or None if it's missing, restricted or malformed (never sent then)."""
    if not SECTION_ID.fullmatch(section_id):
        return None
    try:
        return session.api().policy_section(conversation, section_id)
    except ApiError as exc:
        if exc.status == 404:
            return None
        raise


st.title("Policy")
employee, conversation = session.require_signed_in()
wanted = requested()
try:
    sections = session.api().policy(conversation)
    chosen = fetch_section(conversation, wanted) if wanted else None
except ApiUnavailableError:
    st.error(UNREACHABLE)
    st.stop()
except ApiError as exc:
    st.error(EXPIRED if exc.status == 404 else f"The policy couldn't be loaded ({exc.status}).")
    st.stop()

if wanted:
    if chosen is None:
        st.info(not_found(wanted))
    else:
        with st.container(border=True):
            st.subheader(heading(chosen), anchor=False)  # the anchor is on the copy below
            st.text(str(chosen.get("text", "")))
            st.caption(f"{chosen.get('document_title', '')}, version {chosen.get('version', '')}")

documents: dict[str, list[Mapping[str, Any]]] = {}
for row in sections:
    documents.setdefault(str(row.get("doc_id", "")), []).append(row)

for doc_id, found in documents.items():
    first = found[0]
    st.header(str(first.get("document_title") or doc_id), anchor=doc_id or False)
    st.caption(
        f"{doc_id}, version {first.get('version', '')}, effective {first.get('effective_date', '')}"
    )
    for section in found:
        st.subheader(heading(section), anchor=str(section.get("section_id", "")) or False)
        st.text(str(section.get("text", "")))
