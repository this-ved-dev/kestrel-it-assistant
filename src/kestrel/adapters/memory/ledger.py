"""An in-memory decision ledger for tests and the offline demo."""

from __future__ import annotations

import threading

from kestrel.domain.ledger import GENESIS_HASH, LedgerDraft, LedgerEntry, seal


class InMemoryDecisionLedger:
    """A list behind a lock."""

    def __init__(self) -> None:
        self._entries: list[LedgerEntry] = []
        self._lock = threading.Lock()

    def append(self, draft: LedgerDraft) -> LedgerEntry:
        """Seal and store the draft."""
        with self._lock:
            prev = self._entries[-1].row_hash if self._entries else GENESIS_HASH
            entry = seal(draft, seq=len(self._entries) + 1, prev_hash=prev)
            self._entries.append(entry)
            return entry

    def entries(self) -> list[LedgerEntry]:
        """Every entry, in order."""
        with self._lock:
            return list(self._entries)

    def for_request(self, request_number: str) -> list[LedgerEntry]:
        """One request's entries, in order."""
        return [e for e in self.entries() if e.draft.request_number == request_number]
