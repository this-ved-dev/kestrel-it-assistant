"""The decision ledger's hash chain: every decision and sign-off, tamper-evident.

Each entry's ``row_hash`` is the SHA-256 of its sequence number, the previous entry's hash
and the canonical JSON of its fields. Changing a field breaks that row's hash, and
recomputing it breaks the next row's link, so the only undetectable edit is rewriting
every later row too. ``scripts/verify_ledger.py`` runs :func:`verify_chain` over the store.

Pure Python: the adapters store entries, this module seals and checks them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal

GENESIS_HASH = "0" * 64
EVENTS = ("decision", "signoff", "override", "handoff", "close")

type ProblemKind = Literal["seq_gap", "broken_link", "hash_mismatch"]


@dataclass(frozen=True)
class LedgerDraft:
    """One ledger event before it is sealed.

    Attributes:
        event: ``decision`` (the gate's result), ``signoff``, ``override`` or ``close`` (a
            reviewer's action), or ``handoff`` (a guarded hand-off).
        request_number: The request it concerns.
        trace_id: The OpenTelemetry trace of the run (32 hex characters).
        recorded_at: When, timezone-aware.
        actor: ``kestrel-agent``, or the reviewer's employee ID.
        pipeline: The pipeline that proposed, or ``review`` for a reviewer's action.
        strategy: How it decided, e.g. ``rules-first``.
        proposed: The proposed outcome.
        final: The final outcome after the gate or the reviewer.
        status: The request status it led to.
        clauses: Cited section IDs.
        reasons: Escalation reasons.
        rules_fired: Gate rules that fired.
        override_reason: Why the gate or a reviewer changed the proposal, if it did.
        prompt_versions: ``template_id@version`` for every prompt the run used.
        run_cost_usd: Model spend for the run.

    Raises:
        ValueError: On an unknown event or a naive timestamp.
    """

    event: str
    request_number: str
    trace_id: str
    recorded_at: datetime
    actor: str
    pipeline: str
    strategy: str
    proposed: str
    final: str
    status: str
    clauses: tuple[str, ...]
    reasons: tuple[str, ...]
    rules_fired: tuple[str, ...]
    override_reason: str | None
    prompt_versions: tuple[str, ...]
    run_cost_usd: float

    def __post_init__(self) -> None:
        if self.event not in EVENTS:
            raise ValueError(f"event must be one of {EVENTS}, got {self.event!r}")
        if self.recorded_at.tzinfo is None:
            raise ValueError("recorded_at must be timezone-aware")


@dataclass(frozen=True)
class LedgerEntry:
    """A sealed ledger row."""

    seq: int
    prev_hash: str
    row_hash: str
    draft: LedgerDraft


@dataclass(frozen=True)
class LedgerProblem:
    """Something verification found wrong at one row."""

    seq: int
    kind: ProblemKind
    detail: str


def canonical(draft: LedgerDraft) -> str:
    """The fields as compact JSON with sorted keys and an ISO timestamp: what gets hashed."""
    data = asdict(draft)
    data["recorded_at"] = draft.recorded_at.isoformat()
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def entry_hash(seq: int, prev_hash: str, draft: LedgerDraft) -> str:
    """The row hash for a draft at a position in the chain."""
    payload = f"{seq}\n{prev_hash}\n{canonical(draft)}".encode()
    return hashlib.sha256(payload).hexdigest()


def seal(draft: LedgerDraft, *, seq: int, prev_hash: str) -> LedgerEntry:
    """Seal a draft as row ``seq`` after the row whose hash is ``prev_hash``."""
    return LedgerEntry(seq, prev_hash, entry_hash(seq, prev_hash, draft), draft)


def verify_chain(entries: Sequence[LedgerEntry]) -> tuple[LedgerProblem, ...]:
    """Every problem in the chain, in row order; empty when it is intact.

    Checks, per row: the sequence number follows the previous one, ``prev_hash`` is the
    previous row's ``row_hash`` (``GENESIS_HASH`` for the first), and ``row_hash`` matches
    the row's own contents.
    """
    problems: list[LedgerProblem] = []
    expected_prev, expected_seq = GENESIS_HASH, 1
    for entry in entries:
        if entry.seq != expected_seq:
            problems.append(
                LedgerProblem(
                    entry.seq, "seq_gap", f"expected seq {expected_seq}, found {entry.seq}"
                )
            )
        if entry.prev_hash != expected_prev:
            problems.append(
                LedgerProblem(entry.seq, "broken_link", "prev_hash is not the previous row's hash")
            )
        if entry.row_hash != entry_hash(entry.seq, entry.prev_hash, entry.draft):
            problems.append(
                LedgerProblem(entry.seq, "hash_mismatch", "row contents don't match row_hash")
            )
        expected_prev, expected_seq = entry.row_hash, entry.seq + 1
    return tuple(problems)
