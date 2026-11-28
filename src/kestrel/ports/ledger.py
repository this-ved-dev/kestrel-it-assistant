"""The decision ledger port: append-only, hash-chained (``kestrel.domain.ledger``)."""

from __future__ import annotations

from typing import Protocol

from kestrel.domain.ledger import LedgerDraft, LedgerEntry


class DecisionLedger(Protocol):
    """Where decisions and reviewer actions are recorded. Nothing is ever updated or removed."""

    def append(self, draft: LedgerDraft) -> LedgerEntry:
        """Seal the draft after the current last entry and store it, atomically."""
        ...

    def entries(self) -> list[LedgerEntry]:
        """Every entry, in sequence order."""
        ...

    def for_request(self, request_number: str) -> list[LedgerEntry]:
        """One request's entries, in sequence order."""
        ...
