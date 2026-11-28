"""Direct lookups of the employee's own records: which one a message needs (no model).

Entitlement questions ("What am I entitled to?", "How many monitors can I have?") are
answered from the HR record and the structured bundle, not by retrieval: retrieval can't
know which bundle is "mine" (ADR 0012, A02). Questions about what the employee holds now
go to the asset register.
"""

from __future__ import annotations

import re
from enum import StrEnum

_EQUIPMENT = re.compile(
    r"\b(do i (have|hold|own)|have i got|registered to me|assigned to me|issued to me"
    r"|my (current )?(equipment|devices|assets|kit|hardware))\b",
    re.IGNORECASE,
)
_REQUEST_NUMBER = re.compile(r"\bREQ-\d{6}\b", re.IGNORECASE)


class LookupKind(StrEnum):
    """Which of the employee's records answers the message."""

    ENTITLEMENT = "entitlement"
    EQUIPMENT = "equipment"


def lookup_kind(text: str) -> LookupKind:
    """Equipment when the message asks what they hold now; otherwise their entitlement."""
    return LookupKind.EQUIPMENT if _EQUIPMENT.search(text) else LookupKind.ENTITLEMENT


def request_numbers(text: str) -> tuple[str, ...]:
    """Request numbers in the text, upper-cased, first mention first, without repeats."""
    return tuple(dict.fromkeys(m.upper() for m in _REQUEST_NUMBER.findall(text)))
