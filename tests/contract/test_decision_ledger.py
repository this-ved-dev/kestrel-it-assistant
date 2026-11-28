"""Contract for the DecisionLedger port: every adapter passes this suite unchanged."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kestrel.adapters.memory.ledger import InMemoryDecisionLedger
from kestrel.adapters.sqlite.ledger import SqliteDecisionLedger
from kestrel.domain.ledger import GENESIS_HASH, LedgerDraft, verify_chain
from kestrel.ports.ledger import DecisionLedger

AT = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


def draft(number: str = "REQ-000001", **overrides: object) -> LedgerDraft:
    base = LedgerDraft(
        event="decision",
        request_number=number,
        trace_id="a" * 32,
        recorded_at=AT,
        actor="kestrel-agent",
        pipeline="rules_first",
        strategy="rules-first",
        proposed="deny",
        final="deny",
        status="awaiting_signoff",
        clauses=("EQ-4.1",),
        reasons=(),
        rules_fired=("gate.cost_threshold",),
        override_reason=None,
        prompt_versions=("router.v1@0123456789ab",),
        run_cost_usd=0.0012,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


@pytest.fixture(params=["memory", "sqlite"])
def make(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[], DecisionLedger]:
    if request.param == "memory":
        ledger = InMemoryDecisionLedger()
        return lambda: ledger
    path = tmp_path / "kestrel.db"
    return lambda: SqliteDecisionLedger(path)


def test_entries_are_numbered_and_chained(make: Callable[[], DecisionLedger]) -> None:
    ledger = make()

    first = ledger.append(draft())
    second = ledger.append(draft("REQ-000002"))

    assert (first.seq, second.seq) == (1, 2)
    assert first.prev_hash == GENESIS_HASH and second.prev_hash == first.row_hash
    assert verify_chain(ledger.entries()) == ()


def test_what_goes_in_comes_back(make: Callable[[], DecisionLedger]) -> None:
    ledger = make()
    written = ledger.append(draft(override_reason="engine says deny", reasons=("sensitive",)))

    (read,) = make().entries()

    assert read == written and read.draft.recorded_at.tzinfo is not None


def test_entries_for_one_request(make: Callable[[], DecisionLedger]) -> None:
    ledger = make()
    ledger.append(draft("REQ-000001"))
    ledger.append(draft("REQ-000002"))
    ledger.append(
        draft("REQ-000001", event="signoff", actor="KES-1004", final="deny", status="denied")
    )

    found = ledger.for_request("REQ-000001")

    assert [(e.seq, e.draft.event) for e in found] == [(1, "decision"), (3, "signoff")]
    assert ledger.for_request("REQ-999999") == []


def test_concurrent_appends_keep_one_chain(make: Callable[[], DecisionLedger]) -> None:
    def work(i: int) -> None:
        for j in range(5):
            make().append(draft(f"REQ-{i:03d}{j:03d}"))

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    entries = make().entries()
    assert [e.seq for e in entries] == list(range(1, 21))
    assert verify_chain(entries) == ()
