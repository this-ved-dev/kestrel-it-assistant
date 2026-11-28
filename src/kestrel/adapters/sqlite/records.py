"""Systems of record in SQLite: employees, assets, requests, notes and conversation bindings.

Structured values (the equipment request, the decision) are stored as JSON text. Every
timestamp is an ISO 8601 string with its UTC offset. Read tools reach it through
:class:`~kestrel.adapters.sqlite.access.SqliteRecordAccess`, which opens it with
``read_only=True``, enforced by SQLite itself (``mode=ro``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

from kestrel.data.dataset import Dataset, asset_from_dict, asset_to_dict, employee_from_dict
from kestrel.data.dataset import employee_to_dict as _employee_dict
from kestrel.domain.conversations import check_binding, rebinding_error
from kestrel.domain.models import (
    Asset,
    Delivery,
    Employee,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.requests import (
    DecisionRecord,
    LineDecision,
    NewRequest,
    RequestKind,
    RequestRecord,
    RequestStatus,
    UnknownRequestError,
    WorkNote,
    format_request_number,
)
from kestrel.ports.clock import Clock

_EMPLOYEE_COLUMNS = (
    "employee_id",
    "name",
    "title",
    "bundle_id",
    "department",
    "manager_id",
    "office",
    "work_arrangement",
    "employment_type",
    "status",
    "hire_date",
    "end_date",
    "pending_bundle_id",
    "is_reviewer",
)
_ASSET_COLUMNS = (
    "asset_tag",
    "serial_number",
    "item_id",
    "category",
    "model",
    "cost_usd",
    "purchase_date",
    "warranty_end",
    "state",
    "assigned_to",
    "location",
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS employees (
    {", ".join(c + (" TEXT PRIMARY KEY" if c == "employee_id" else "") for c in _EMPLOYEE_COLUMNS)}
);
CREATE TABLE IF NOT EXISTS assets (
    {", ".join(c + (" TEXT PRIMARY KEY" if c == "asset_tag" else "") for c in _ASSET_COLUMNS)}
);
CREATE INDEX IF NOT EXISTS assets_by_holder ON assets (assigned_to);
CREATE INDEX IF NOT EXISTS assets_by_serial ON assets (serial_number);
CREATE TABLE IF NOT EXISTS faults (
    asset_tag TEXT NOT NULL REFERENCES assets (asset_tag),
    seq INTEGER NOT NULL,
    logged_on TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (asset_tag, seq)
);
CREATE TABLE IF NOT EXISTS requests (
    seq INTEGER PRIMARY KEY,
    request_number TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL UNIQUE,
    employee_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    request_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    request_json TEXT,
    asset_tag TEXT,
    decision_json TEXT,
    decided_at TEXT,
    assigned_to TEXT
);
CREATE INDEX IF NOT EXISTS requests_by_employee ON requests (employee_id);
CREATE TABLE IF NOT EXISTS work_notes (
    request_number TEXT NOT NULL REFERENCES requests (request_number),
    seq INTEGER NOT NULL,
    at TEXT NOT NULL,
    author TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (request_number, seq)
);
CREATE TABLE IF NOT EXISTS conversations (
    conversation_id TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL,
    bound_at TEXT NOT NULL
);
"""


class _Connection(sqlite3.Connection):
    """A connection whose ``with`` block commits (or rolls back) and then closes it."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open the database. ``read_only=True`` makes SQLite refuse every write.

    Raises:
        sqlite3.OperationalError: If a read-only open finds no database file.
    """
    if read_only:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, factory=_Connection)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, factory=_Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    """Create any missing tables. Safe to run on an existing database."""
    conn.executescript(SCHEMA)
    conn.commit()


def seed_records(conn: sqlite3.Connection, data: Dataset) -> None:
    """Replace the HR and asset tables with the dataset. Requests are left alone."""
    conn.execute("DELETE FROM faults")
    conn.execute("DELETE FROM assets")
    conn.execute("DELETE FROM employees")
    conn.executemany(
        f"INSERT INTO employees VALUES ({', '.join('?' * len(_EMPLOYEE_COLUMNS))})",
        [tuple(_employee_dict(e)[c] for c in _EMPLOYEE_COLUMNS) for e in data.employees],
    )
    for asset in data.assets:
        raw = asset_to_dict(asset)
        conn.execute(
            f"INSERT INTO assets VALUES ({', '.join('?' * len(_ASSET_COLUMNS))})",
            tuple(raw[c] for c in _ASSET_COLUMNS),
        )
        conn.executemany(
            "INSERT INTO faults VALUES (?, ?, ?, ?, ?)",
            [
                (asset.asset_tag, i, f["logged_on"], f["summary"], f["status"])
                for i, f in enumerate(raw["faults"])
            ],
        )
    conn.commit()


class SqliteEmployeeDirectory:
    """EmployeeDirectory over the ``employees`` table."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get(self, employee_id: str) -> Employee | None:
        """Return the employee, or None."""
        row = self._conn.execute(
            "SELECT * FROM employees WHERE employee_id = ?", (employee_id,)
        ).fetchone()
        return None if row is None else _employee(row)

    def all(self) -> list[Employee]:
        """Every employee, in ID order."""
        rows = self._conn.execute("SELECT * FROM employees ORDER BY employee_id")
        return [_employee(r) for r in rows]

    def reviewers(self) -> list[Employee]:
        """Reviewers, in ID order."""
        rows = self._conn.execute("SELECT * FROM employees WHERE is_reviewer ORDER BY employee_id")
        return [_employee(r) for r in rows]


class SqliteAssetInventory:
    """AssetInventory over the ``assets`` and ``faults`` tables."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def assets_of(self, employee_id: str) -> list[Asset]:
        """The employee's asset records, in tag order."""
        return self._select("assigned_to = ?", employee_id)

    def get(self, asset_tag: str) -> Asset | None:
        """Return the asset, or None."""
        found = self._select("asset_tag = ?", asset_tag)
        return found[0] if found else None

    def with_serial(self, serial_number: str) -> list[Asset]:
        """Records sharing this serial, in tag order."""
        return self._select("serial_number = ?", serial_number)

    def _select(self, where: str, value: str) -> list[Asset]:
        rows = self._conn.execute(
            f"SELECT * FROM assets WHERE {where} ORDER BY asset_tag", (value,)
        ).fetchall()
        return [self._asset(r) for r in rows]

    def _asset(self, row: sqlite3.Row) -> Asset:
        faults = self._conn.execute(
            "SELECT logged_on, summary, status FROM faults WHERE asset_tag = ? ORDER BY seq",
            (row["asset_tag"],),
        )
        return asset_from_dict({**dict(row), "faults": [dict(f) for f in faults]})


class SqliteTicketingSystem:
    """TicketingSystem over the ``requests`` and ``work_notes`` tables."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def create(self, new: NewRequest) -> RequestRecord:
        """Open a request, or return the one with the same idempotency key."""
        existing = self._by_key(new.idempotency_key)
        if existing is not None:
            return existing
        with self._transaction():
            seq = self._conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM requests").fetchone()[0]
            record = RequestRecord.open(new, format_request_number(seq), self._clock.now())
            try:
                self._conn.execute(
                    """INSERT INTO requests (seq, request_number, idempotency_key, employee_id,
                    conversation_id, kind, request_type, summary, created_at, status,
                    request_json, asset_tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        seq,
                        record.request_number,
                        record.idempotency_key,
                        record.employee_id,
                        record.conversation_id,
                        record.kind.value,
                        record.request_type.value,
                        record.summary,
                        record.created_at.isoformat(),
                        record.status.value,
                        None
                        if record.request is None
                        else json.dumps(_request_dict(record.request)),
                        record.asset_tag,
                    ),
                )
            except sqlite3.IntegrityError:
                # Another writer used the same key between our check and the insert.
                raced = self._by_key(new.idempotency_key)
                if raced is None:
                    raise
                return raced
        return record

    def get(self, request_number: str) -> RequestRecord | None:
        """Return the request, or None."""
        found = self._select("request_number = ?", (request_number,))
        return found[0] if found else None

    def list_for_employee(self, employee_id: str) -> list[RequestRecord]:
        """The employee's requests, newest first."""
        return self._select("employee_id = ?", (employee_id,), "created_at DESC, seq DESC")

    def list_by_status(self, statuses: Collection[RequestStatus]) -> list[RequestRecord]:
        """Requests in these statuses, oldest first."""
        values = tuple(s.value for s in statuses)
        if not values:
            return []
        marks = ", ".join("?" * len(values))
        return self._select(f"status IN ({marks})", values, "created_at, seq")

    def set_status(self, request_number: str, status: RequestStatus) -> RequestRecord:
        """Move the request to ``status``."""
        return self._write(
            request_number, "UPDATE requests SET status = ? WHERE request_number = ?", status.value
        )

    def record_decision(self, request_number: str, decision: DecisionRecord) -> RequestRecord:
        """Write the decision back."""
        return self._write(
            request_number,
            "UPDATE requests SET decision_json = ?, decided_at = ?, status = ? "
            "WHERE request_number = ?",
            json.dumps(_decision_dict(decision)),
            self._clock.now().isoformat(),
            decision.status.value,
        )

    def add_work_note(self, request_number: str, author: str, text: str) -> RequestRecord:
        """Append a work note."""
        self._require(request_number)
        with self._transaction():
            self._conn.execute(
                """INSERT INTO work_notes VALUES (?, (SELECT COALESCE(MAX(seq), 0) + 1
                FROM work_notes WHERE request_number = ?), ?, ?, ?)""",
                (request_number, request_number, self._clock.now().isoformat(), author, text),
            )
        return self._require(request_number)

    def assign(self, request_number: str, assignee: str) -> RequestRecord:
        """Assign the request."""
        return self._write(
            request_number,
            "UPDATE requests SET assigned_to = ? WHERE request_number = ?",
            assignee,
        )

    def _write(self, request_number: str, sql: str, *values: Any) -> RequestRecord:
        self._require(request_number)
        with self._transaction():
            self._conn.execute(sql, (*values, request_number))
        return self._require(request_number)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Commit on success, roll back on error (``with conn`` would also close it)."""
        try:
            yield
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()

    def _require(self, request_number: str) -> RequestRecord:
        record = self.get(request_number)
        if record is None:
            raise UnknownRequestError(f"no request {request_number}")
        return record

    def _by_key(self, key: str) -> RequestRecord | None:
        found = self._select("idempotency_key = ?", (key,))
        return found[0] if found else None

    def _select(
        self, where: str, values: tuple[str, ...], order: str = "seq"
    ) -> list[RequestRecord]:
        rows = self._conn.execute(
            f"SELECT * FROM requests WHERE {where} ORDER BY {order}", values
        ).fetchall()
        return [self._record(r) for r in rows]

    def _record(self, row: sqlite3.Row) -> RequestRecord:
        notes = self._conn.execute(
            "SELECT at, author, text FROM work_notes WHERE request_number = ? ORDER BY seq",
            (row["request_number"],),
        )
        return RequestRecord(
            request_number=row["request_number"],
            employee_id=row["employee_id"],
            conversation_id=row["conversation_id"],
            kind=RequestKind(row["kind"]),
            request_type=RequestType(row["request_type"]),
            summary=row["summary"],
            idempotency_key=row["idempotency_key"],
            created_at=datetime.fromisoformat(row["created_at"]),
            status=RequestStatus(row["status"]),
            request=None
            if row["request_json"] is None
            else _request(json.loads(row["request_json"])),
            asset_tag=row["asset_tag"],
            decision=None
            if row["decision_json"] is None
            else _decision(json.loads(row["decision_json"])),
            decided_at=None
            if row["decided_at"] is None
            else datetime.fromisoformat(row["decided_at"]),
            assigned_to=row["assigned_to"],
            work_notes=tuple(
                WorkNote(datetime.fromisoformat(n["at"]), n["author"], n["text"]) for n in notes
            ),
        )


def _employee(row: sqlite3.Row) -> Employee:
    return employee_from_dict({**dict(row), "is_reviewer": bool(row["is_reviewer"])})


def _request_dict(request: EquipmentRequest) -> dict[str, Any]:
    return {
        "employee_id": request.employee_id,
        "delivery": request.delivery.value,
        "justification": request.justification,
        "lines": [
            {
                "item_id": ln.item_id,
                "quantity": ln.quantity,
                "replacement": ln.replacement,
                "description": ln.description,
                "replaces_asset_tag": ln.replaces_asset_tag,
            }
            for ln in request.lines
        ],
    }


def _request(raw: dict[str, Any]) -> EquipmentRequest:
    return EquipmentRequest(
        employee_id=raw["employee_id"],
        lines=tuple(RequestLine(**ln) for ln in raw["lines"]),
        delivery=Delivery(raw["delivery"]),
        justification=raw["justification"],
    )


def _decision_dict(decision: DecisionRecord) -> dict[str, Any]:
    return {
        "outcome": decision.outcome.value,
        "status": decision.status.value,
        "clauses": list(decision.clauses),
        "reasons": [r.value for r in decision.reasons],
        "pipeline": decision.pipeline,
        "strategy": decision.strategy,
        "trace_id": decision.trace_id,
        "explanation": decision.explanation,
        "lines": [
            {
                "outcome": row.outcome.value,
                "clauses": list(row.clauses),
                "reasons": [r.value for r in row.reasons],
            }
            for row in decision.lines
        ],
    }


def _decision(raw: dict[str, Any]) -> DecisionRecord:
    return DecisionRecord(
        outcome=Outcome(raw["outcome"]),
        status=RequestStatus(raw["status"]),
        clauses=tuple(raw["clauses"]),
        reasons=tuple(EscalationReason(r) for r in raw["reasons"]),
        pipeline=raw["pipeline"],
        strategy=raw["strategy"],
        trace_id=raw["trace_id"],
        explanation=raw["explanation"],
        lines=tuple(  # decisions stored before rows existed have no "lines"
            LineDecision(
                Outcome(row["outcome"]),
                tuple(row["clauses"]),
                tuple(EscalationReason(r) for r in row["reasons"]),
            )
            for row in raw.get("lines", [])
        ),
    )


class SqliteConversationDirectory:
    """ConversationDirectory over the ``conversations`` table (``bound_at`` is kept for audit)."""

    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def bind(self, conversation_id: str, employee_id: str) -> None:
        """Bind once; the same binding again is a no-op."""
        check_binding(conversation_id, employee_id)
        try:
            self._conn.execute(
                "INSERT OR IGNORE INTO conversations VALUES (?, ?, ?)",
                (conversation_id, employee_id, self._clock.now().isoformat()),
            )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        if self.employee_of(conversation_id) != employee_id:
            raise rebinding_error(conversation_id)

    def employee_of(self, conversation_id: str) -> str | None:
        """The bound employee, or None."""
        row = self._conn.execute(
            "SELECT employee_id FROM conversations WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        return None if row is None else str(row["employee_id"])
