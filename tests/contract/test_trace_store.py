"""Contract for the TraceStore port: every adapter passes this suite unchanged (ADR 0037)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from kestrel.adapters.memory.traces import InMemoryTraceStore
from kestrel.adapters.sqlite.traces import SqliteTraceStore
from kestrel.domain.activity import SpanRecord
from kestrel.ports.traces import TraceStore


def span(
    span_id: str,
    trace_id: str = "t1",
    *,
    start: int = 0,
    conversation: str | None = None,
    number: str | None = None,
    parent: str | None = None,
    **attributes: object,
) -> SpanRecord:
    return SpanRecord(
        trace_id=trace_id.ljust(32, "0"),
        span_id=span_id.ljust(16, "0"),
        parent_id=parent.ljust(16, "0") if parent else None,
        name=f"span {span_id}",
        start_ns=start,
        end_ns=start + 1_000_000,
        status="OK",
        attributes=dict(attributes),  # type: ignore[arg-type]
        conversation_id=conversation,
        request_number=number,
    )


@pytest.fixture(params=["memory", "sqlite"])
def make_store(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[], TraceStore]:
    if request.param == "memory":
        store = InMemoryTraceStore()
        return lambda: store
    return lambda: SqliteTraceStore(tmp_path / "traces.db")


def test_a_conversation_gets_every_span_of_the_traces_that_touch_it(make_store) -> None:
    store = make_store()
    store.add(
        [
            span("a", "t1", start=2, conversation="c1"),
            span("b", "t1", start=1, parent="a"),  # same trace, no conversation stamped
            span("c", "t2", start=3, conversation="c2"),
        ]
    )

    found = store.for_conversation("c1")

    assert [s.span_id[:1] for s in found] == ["b", "a"]  # oldest first
    assert store.for_conversation("nobody") == []


def test_a_request_gets_every_span_of_the_traces_that_touch_it(make_store) -> None:
    store = make_store()
    store.add(
        [
            span("a", "t1", start=1, number="REQ-000001"),
            span("b", "t1", start=2),
            span("c", "t2", start=3, number="REQ-000002"),
        ]
    )

    assert [s.span_id[:1] for s in store.for_request("REQ-000001")] == ["a", "b"]


def test_a_span_round_trips_with_its_attributes(make_store) -> None:
    store = make_store()
    original = span(
        "a",
        conversation="c1",
        number="REQ-000001",
        parent="p",
        **{"tool.name": "check_policy", "kestrel.react.step": 2, "ok": True, "rules": ["x", "y"]},
    )
    store.add([original])

    [found] = make_store().for_conversation("c1")  # a fresh handle on the same store

    assert found == original


def test_a_span_added_twice_is_stored_once(make_store) -> None:
    store = make_store()
    store.add([span("a", conversation="c1")])
    store.add([span("a", conversation="c1"), span("b", conversation="c1")])
    store.add([])

    assert len(store.for_conversation("c1")) == 2


def test_writers_on_several_threads_lose_nothing(make_store) -> None:
    store = make_store()

    def write(n: int) -> None:
        make_store().add([span(f"{n:02d}{i}", f"t{n}", conversation="c1") for i in range(10)])

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(store.for_conversation("c1")) == 80
