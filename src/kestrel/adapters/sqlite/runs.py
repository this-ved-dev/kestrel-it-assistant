"""RunStore and UsageLog over SQLite: one ``BEGIN IMMEDIATE`` transaction per write.

Each call opens its own connection, so the stores are safe to share between threads. Run
times come from ``timer``, the real clock: the demo pins the policy clock, which would never
let a run go stale or a rate limit expire.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from kestrel.adapters.clock import SystemClock
from kestrel.adapters.sqlite.ledger import SCHEMA as LEDGER_SCHEMA
from kestrel.adapters.sqlite.ledger import append_row
from kestrel.adapters.sqlite.records import (
    SqliteTicketingSystem,
    connect,
    decision_json,
    flag_json,
    insert_request,
    insert_work_note,
    steps_json,
    write_transaction,
)
from kestrel.domain.ledger import LedgerDraft
from kestrel.domain.requests import (
    DecisionRecord,
    NewRequest,
    RequestRecord,
    RequestStateError,
    RequestStatus,
    ReviewFlag,
    Step,
    UnknownRequestError,
)
from kestrel.ports.clock import Clock

_RUNNING = (RequestStatus.RECEIVED, RequestStatus.CHECKING_POLICY, RequestStatus.ESCALATED)
_REVIEWABLE = (RequestStatus.ESCALATED, RequestStatus.AWAITING_SIGNOFF)

USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_log (
    employee_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    at REAL NOT NULL,
    cost_usd REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS usage_log_by_time ON usage_log (at);
"""
_SPEND = "model_spend"


class SqliteRunStore:
    """Decision-run writes in the records database, which must already have its schema."""

    def __init__(self, path: Path, clock: Clock, *, timer: Clock | None = None) -> None:
        self._path = path
        self._clock = clock
        self._timer = timer or SystemClock()
        with closing(connect(path)) as conn:
            conn.executescript(LEDGER_SCHEMA)

    def start(self, new: NewRequest) -> tuple[RequestRecord, bool]:
        """Create the request and start its run, once per idempotency key."""
        with self._writing() as (conn, tickets):
            row = conn.execute(
                "SELECT request_number FROM requests WHERE idempotency_key = ?",
                (new.idempotency_key,),
            ).fetchone()
            if row is not None:
                return _require(tickets, row["request_number"]), False
            number = insert_request(conn, new, self._clock.now()).request_number
            conn.execute(
                "UPDATE requests SET status = ?, run_started_at = ? WHERE request_number = ?",
                (RequestStatus.CHECKING_POLICY.value, self._timer.now().isoformat(), number),
            )
            return _require(tickets, number), True

    def flag(self, request_number: str, reason: str, *, by: str) -> RequestRecord:
        """Flag a running request, which escalates it. Repeats change nothing."""
        with self._writing() as (conn, tickets):
            record = _require(tickets, request_number)
            if record.flag is not None:
                return record
            _require_running(record)
            conn.execute(
                "UPDATE requests SET flag_json = ?, status = ? WHERE request_number = ?",
                (
                    flag_json(ReviewFlag(reason, self._clock.now(), by)),
                    RequestStatus.ESCALATED.value,
                    request_number,
                ),
            )
            return _require(tickets, request_number)

    def finalise(
        self,
        request_number: str,
        *,
        decision: DecisionRecord,
        steps: Sequence[Step],
        notes: Sequence[str],
        ledger: LedgerDraft,
    ) -> RequestRecord:
        """End the run: decision, steps, notes and ledger row together, once."""
        _same_request(request_number, ledger)
        with self._writing() as (conn, tickets):
            record = _require(tickets, request_number)
            _require_running(record)
            if record.flag is not None and decision.status is not RequestStatus.ESCALATED:
                raise RequestStateError(
                    f"{request_number} is flagged for review and can only end escalated"
                )
            if record.private and steps:
                raise ValueError("a private request stores no steps")
            self._decide(conn, request_number, decision)
            conn.execute(
                "UPDATE requests SET steps_json = ?, run_finished_at = ? WHERE request_number = ?",
                (steps_json(tuple(steps)), self._timer.now().isoformat(), request_number),
            )
            for note in notes:
                insert_work_note(conn, request_number, self._clock.now(), "kestrel-agent", note)
            append_row(conn, ledger)
            return _require(tickets, request_number)

    def review(
        self,
        request_number: str,
        *,
        expected: RequestStatus,
        decision: DecisionRecord,
        reviewer_id: str,
        note: str,
        ledger: LedgerDraft,
    ) -> RequestRecord:
        """Write a reviewer's decision if the run has ended and the status is ``expected``."""
        _same_request(request_number, ledger)
        with self._writing() as (conn, tickets):
            record = _require(tickets, request_number)
            if record.run_finished_at is None:
                raise RequestStateError(f"{request_number} is still being decided")
            if record.status is not expected or expected not in _REVIEWABLE:
                raise RequestStateError(
                    f"{request_number} is {record.status.value}, not {expected.value}"
                )
            self._decide(conn, request_number, decision)
            insert_work_note(conn, request_number, self._clock.now(), reviewer_id, note)
            append_row(conn, ledger)
            return _require(tickets, request_number)

    def unfinished_since_before(self, cutoff: datetime) -> list[RequestRecord]:
        """Runs that started before ``cutoff`` and never ended, oldest first."""
        with closing(connect(self._path)) as conn:
            rows = conn.execute(
                "SELECT request_number, run_started_at FROM requests "
                "WHERE run_started_at IS NOT NULL AND run_finished_at IS NULL ORDER BY seq"
            ).fetchall()
            tickets = SqliteTicketingSystem(conn, self._clock)
            return [
                _require(tickets, r["request_number"])
                for r in rows
                if datetime.fromisoformat(r["run_started_at"]) < cutoff
            ]

    def _decide(
        self, conn: sqlite3.Connection, request_number: str, decision: DecisionRecord
    ) -> None:
        conn.execute(
            "UPDATE requests SET decision_json = ?, decided_at = ?, status = ? "
            "WHERE request_number = ?",
            (
                decision_json(decision),
                self._clock.now().isoformat(),
                decision.status.value,
                request_number,
            ),
        )

    @contextmanager
    def _writing(self) -> Iterator[tuple[sqlite3.Connection, SqliteTicketingSystem]]:
        with closing(connect(self._path)) as conn, write_transaction(conn):
            yield conn, SqliteTicketingSystem(conn, self._clock)


class SqliteUsageLog:
    """The ``usage_log`` table."""

    def __init__(self, path: Path, timer: Clock | None = None) -> None:
        self._path = path
        self._timer = timer or SystemClock()
        with closing(connect(path)) as conn:
            conn.executescript(USAGE_SCHEMA)

    def try_use(self, employee_id: str, kind: str, *, limit: int, since: datetime) -> bool:
        """Record one use unless the limit is already reached."""
        with closing(connect(self._path)) as conn, write_transaction(conn):
            (used,) = conn.execute(
                "SELECT COUNT(*) FROM usage_log WHERE employee_id = ? AND kind = ? AND at >= ?",
                (employee_id, kind, since.astimezone(UTC).timestamp()),
            ).fetchone()
            if used >= limit:
                return False
            self._insert(conn, employee_id, kind, 0.0)
            return True

    def add_cost(self, employee_id: str, usd: float) -> None:
        """Record model spend."""
        with closing(connect(self._path)) as conn, write_transaction(conn):
            self._insert(conn, employee_id, _SPEND, usd)

    def cost_since(self, since: datetime) -> float:
        """Model spend by everyone since then."""
        with closing(connect(self._path)) as conn:
            (total,) = conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM usage_log WHERE at >= ?",
                (since.astimezone(UTC).timestamp(),),
            ).fetchone()
        return float(total)

    def _insert(self, conn: sqlite3.Connection, employee_id: str, kind: str, usd: float) -> None:
        conn.execute(
            "INSERT INTO usage_log VALUES (?, ?, ?, ?)",
            (employee_id, kind, self._timer.now().astimezone(UTC).timestamp(), usd),
        )


def _require(tickets: SqliteTicketingSystem, request_number: str) -> RequestRecord:
    record = tickets.get(request_number)
    if record is None:
        raise UnknownRequestError(f"no request {request_number}")
    return record


def _require_running(record: RequestRecord) -> None:
    if record.run_finished_at is not None or record.status not in _RUNNING:
        raise RequestStateError(f"{record.request_number} has already been decided")


def _same_request(request_number: str, ledger: LedgerDraft) -> None:
    if ledger.request_number != request_number:
        raise ValueError(f"the ledger row is for {ledger.request_number}, not {request_number}")
