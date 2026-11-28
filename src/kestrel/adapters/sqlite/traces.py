"""The trace store in SQLite: one table of redacted spans, in its own file (ADR 0037).

- Every process (the API, the worker, the MCP server) appends to the same file, each
  write on its own connection, so the API's threadpool and the exporter's thread never
  share one.
- The file is ``.data/traces.db``, apart from the records, so span writes never wait on
  a decision's write lock.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from kestrel.adapters.sqlite.records import connect
from kestrel.domain.activity import SpanRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
    span_id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    parent_id TEXT,
    name TEXT NOT NULL,
    start_ns INTEGER NOT NULL,
    end_ns INTEGER NOT NULL,
    status TEXT NOT NULL,
    attributes TEXT NOT NULL,
    conversation_id TEXT,
    request_number TEXT
);
CREATE INDEX IF NOT EXISTS spans_by_trace ON spans (trace_id);
CREATE INDEX IF NOT EXISTS spans_by_conversation ON spans (conversation_id);
CREATE INDEX IF NOT EXISTS spans_by_request ON spans (request_number);
"""
_COLUMNS = (
    "span_id, trace_id, parent_id, name, start_ns, end_ns, status, attributes, "
    "conversation_id, request_number"
)


class SqliteTraceStore:
    """The ``spans`` table."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with connect(path) as conn:
            conn.execute("PRAGMA journal_mode = WAL")  # readers never block the writers
            conn.executescript(SCHEMA)

    def add(self, spans: Sequence[SpanRecord]) -> None:
        """Insert the spans; a span ID already stored is left as it was."""
        if not spans:
            return
        rows = [
            (
                s.span_id,
                s.trace_id,
                s.parent_id,
                s.name,
                s.start_ns,
                s.end_ns,
                s.status,
                json.dumps(dict(s.attributes), sort_keys=True),
                s.conversation_id,
                s.request_number,
            )
            for s in spans
        ]
        conn = connect(self._path)
        try:
            with conn:
                conn.executemany(
                    f"INSERT OR IGNORE INTO spans ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?)", rows
                )
        finally:
            conn.close()

    def for_conversation(self, conversation_id: str) -> list[SpanRecord]:
        """Every span of the traces that touch this conversation."""
        return self._traces("conversation_id", conversation_id)

    def for_request(self, request_number: str) -> list[SpanRecord]:
        """Every span of the traces that touch this request."""
        return self._traces("request_number", request_number)

    def _traces(self, column: str, value: str) -> list[SpanRecord]:
        conn = connect(self._path)
        try:
            found = conn.execute(
                f"SELECT {_COLUMNS} FROM spans WHERE trace_id IN "  # noqa: S608 (fixed column)
                f"(SELECT trace_id FROM spans WHERE {column} = ?) ORDER BY start_ns",
                (value,),
            ).fetchall()
        finally:
            conn.close()
        return [_record(row) for row in found]


def _record(row: sqlite3.Row) -> SpanRecord:
    return SpanRecord(
        trace_id=row["trace_id"],
        span_id=row["span_id"],
        parent_id=row["parent_id"],
        name=row["name"],
        start_ns=row["start_ns"],
        end_ns=row["end_ns"],
        status=row["status"],
        attributes=json.loads(row["attributes"]),
        conversation_id=row["conversation_id"],
        request_number=row["request_number"],
    )
