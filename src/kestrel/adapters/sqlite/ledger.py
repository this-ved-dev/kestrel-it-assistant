"""The decision ledger in SQLite: one table, append-only, sealed inside a write lock.

- Each append opens its own connection and takes the write lock (``BEGIN IMMEDIATE``)
  before reading the last row, so concurrent appends from threads or processes can't
  fork the chain.
- Triggers make SQLite refuse ``UPDATE`` and ``DELETE``. Anyone who can drop them can edit
  the file, which is what the hash chain and ``scripts/verify_ledger.py`` catch.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from kestrel.adapters.sqlite.records import connect
from kestrel.domain.ledger import GENESIS_HASH, LedgerDraft, LedgerEntry, seal

SCHEMA = """
CREATE TABLE IF NOT EXISTS decision_ledger (
    seq INTEGER PRIMARY KEY,
    prev_hash TEXT NOT NULL,
    row_hash TEXT NOT NULL UNIQUE,
    event TEXT NOT NULL,
    request_number TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    pipeline TEXT NOT NULL,
    strategy TEXT NOT NULL,
    proposed TEXT NOT NULL,
    final TEXT NOT NULL,
    status TEXT NOT NULL,
    clauses TEXT NOT NULL,
    reasons TEXT NOT NULL,
    rules_fired TEXT NOT NULL,
    override_reason TEXT,
    prompt_versions TEXT NOT NULL,
    run_cost_usd REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS decision_ledger_by_request ON decision_ledger (request_number);
CREATE TRIGGER IF NOT EXISTS decision_ledger_no_update BEFORE UPDATE ON decision_ledger
BEGIN SELECT RAISE(ABORT, 'decision_ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS decision_ledger_no_delete BEFORE DELETE ON decision_ledger
BEGIN SELECT RAISE(ABORT, 'decision_ledger is append-only'); END;
"""
_LISTS = ("clauses", "reasons", "rules_fired", "prompt_versions")
_COLUMNS = (
    "seq",
    "prev_hash",
    "row_hash",
    "event",
    "request_number",
    "trace_id",
    "recorded_at",
    "actor",
    "pipeline",
    "strategy",
    "proposed",
    "final",
    "status",
    *_LISTS,
    "override_reason",
    "run_cost_usd",
)


class SqliteDecisionLedger:
    """The ledger table in the records database."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with connect(path) as conn:
            conn.executescript(SCHEMA)

    def append(self, draft: LedgerDraft) -> LedgerEntry:
        """Seal the draft after the last row, under the write lock."""
        conn = connect(self._path)
        conn.isolation_level = None  # explicit transactions
        try:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(
                "SELECT seq, row_hash FROM decision_ledger ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq, prev = (last["seq"] + 1, last["row_hash"]) if last else (1, GENESIS_HASH)
            entry = seal(draft, seq=seq, prev_hash=prev)
            conn.execute(
                f"INSERT INTO decision_ledger ({', '.join(_COLUMNS)}) "
                f"VALUES ({', '.join('?' * len(_COLUMNS))})",
                _row(entry),
            )
            conn.execute("COMMIT")
            return entry
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def entries(self) -> list[LedgerEntry]:
        """Every row, in sequence order."""
        return self._select("", ())

    def for_request(self, request_number: str) -> list[LedgerEntry]:
        """One request's rows, in sequence order."""
        return self._select("WHERE request_number = ?", (request_number,))

    def _select(self, where: str, args: tuple[str, ...]) -> list[LedgerEntry]:
        with connect(self._path) as conn:
            rows = conn.execute(f"SELECT * FROM decision_ledger {where} ORDER BY seq", args)
            return [_entry(r) for r in rows]


def _row(entry: LedgerEntry) -> tuple[object, ...]:
    d = entry.draft
    return (
        entry.seq,
        entry.prev_hash,
        entry.row_hash,
        d.event,
        d.request_number,
        d.trace_id,
        d.recorded_at.isoformat(),
        d.actor,
        d.pipeline,
        d.strategy,
        d.proposed,
        d.final,
        d.status,
        *(json.dumps(list(getattr(d, name))) for name in _LISTS),
        d.override_reason,
        d.run_cost_usd,
    )


def _entry(row: sqlite3.Row) -> LedgerEntry:
    draft = LedgerDraft(
        event=row["event"],
        request_number=row["request_number"],
        trace_id=row["trace_id"],
        recorded_at=datetime.fromisoformat(row["recorded_at"]),
        actor=row["actor"],
        pipeline=row["pipeline"],
        strategy=row["strategy"],
        proposed=row["proposed"],
        final=row["final"],
        status=row["status"],
        clauses=tuple(json.loads(row["clauses"])),
        reasons=tuple(json.loads(row["reasons"])),
        rules_fired=tuple(json.loads(row["rules_fired"])),
        override_reason=row["override_reason"],
        prompt_versions=tuple(json.loads(row["prompt_versions"])),
        run_cost_usd=float(row["run_cost_usd"]),
    )
    return LedgerEntry(row["seq"], row["prev_hash"], row["row_hash"], draft)
