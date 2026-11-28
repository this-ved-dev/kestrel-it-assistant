"""RunStore and UsageLog: one decision run's writes, atomic and compare-and-set (ADR 0038).

The new service runs in one process and the MCP server in another, so every write takes
SQLite's write lock before it reads what it is about to change. Run times come from the real
clock (``timer``): the demo pins the policy clock, which would never let a run go stale.
"""

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.sqlite import runs as sqlite_runs
from kestrel.adapters.sqlite.ledger import SqliteDecisionLedger
from kestrel.adapters.sqlite.records import SqliteTicketingSystem, connect
from kestrel.adapters.sqlite.runs import SqliteRunStore, SqliteUsageLog
from kestrel.domain.ledger import LedgerDraft, verify_chain
from kestrel.domain.models import (
    Delivery,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.requests import (
    DecisionRecord,
    NewRequest,
    RequestRecord,
    RequestStateError,
    RequestStatus,
    Step,
    UnknownRequestError,
)
from kestrel.ports.runs import RunStore, UsageLog

from .conftest import START

REAL_START = datetime(2027, 3, 1, 12, 0, tzinfo=START.tzinfo)


class Timer:
    """A real-time clock a test can move."""

    def __init__(self) -> None:
        self.at = REAL_START

    def now(self) -> datetime:
        return self.at

    def today(self):  # type: ignore[no-untyped-def]
        return self.at.date()

    def advance(self, **delta: float) -> None:
        self.at += timedelta(**delta)


@pytest.fixture
def timer() -> Timer:
    return Timer()


@pytest.fixture
def store(sqlite_path: Path, timer: Timer) -> SqliteRunStore:
    return SqliteRunStore(sqlite_path, FixedClock(START), timer=timer)


def new(key: str = "k1", *, private: bool = False, text: str | None = "A monitor") -> NewRequest:
    return NewRequest(
        employee_id="KES-1001",
        conversation_id=f"web:{key}",
        summary="27-inch QHD monitor",
        idempotency_key=key,
        request_type=RequestType.SENSITIVE if private else RequestType.IN_BUNDLE_REQUEST,
        request=None
        if private
        else EquipmentRequest("KES-1001", (RequestLine("MON-27"),), Delivery.OFFICE),
        request_text=None if private else text,
        private=private,
    )


def decision(outcome: Outcome = Outcome.APPROVE) -> DecisionRecord:
    status = {
        Outcome.APPROVE: RequestStatus.APPROVED,
        Outcome.DENY: RequestStatus.AWAITING_SIGNOFF,
        Outcome.ESCALATE: RequestStatus.ESCALATED,
    }[outcome]
    return DecisionRecord(
        outcome=outcome,
        status=status,
        clauses=("EQ-5.1",),
        reasons=(EscalationReason.OFF_CATALOGUE,) if outcome is Outcome.ESCALATE else (),
        pipeline="agent",
        strategy="react",
        trace_id=None,
        explanation="Within the monitor limit.",
    )


def draft(number: str, final: str = "approve", event: str = "decision") -> LedgerDraft:
    return LedgerDraft(
        event=event,
        request_number=number,
        trace_id="0" * 32,
        recorded_at=START,
        actor="kestrel-agent",
        pipeline="agent",
        strategy="react",
        proposed=final,
        final=final,
        status="approved",
        clauses=("EQ-5.1",),
        reasons=(),
        rules_fired=(),
        override_reason=None,
        prompt_versions=("react@v3",),
        run_cost_usd=0.01,
    )


STEPS = (
    Step(
        kind="tool",
        thought="Check the limit.",
        action="check_request_eligibility",
        arguments={"item": "MON-27"},
        observation='{"outcome": "approve"}',
    ),
)


def finish(store: RunStore, number: str, outcome: Outcome = Outcome.APPROVE) -> RequestRecord:
    return store.finalise(
        number,
        decision=decision(outcome),
        steps=STEPS,
        notes=("Approved by the agent.",),
        ledger=draft(number, outcome.value),
    )


def read(sqlite_path: Path, number: str) -> RequestRecord:
    with connect(sqlite_path) as conn:
        record = SqliteTicketingSystem(conn, FixedClock(START)).get(number)
    assert record is not None
    return record


class TestPorts:
    def test_the_adapters_satisfy_the_ports(self, store: SqliteRunStore, sqlite_path: Path) -> None:
        assert isinstance(store, RunStore)
        assert isinstance(SqliteUsageLog(sqlite_path, Timer()), UsageLog)


class TestStart:
    def test_a_new_request_starts_a_run(self, store: SqliteRunStore) -> None:
        record, started = store.start(new())

        assert started
        assert record.request_number == "REQ-000001"
        assert record.status is RequestStatus.CHECKING_POLICY
        assert record.request_text == "A monitor"
        assert record.created_at == START
        assert record.run_started_at == REAL_START
        assert record.run_finished_at is None

    def test_the_same_key_returns_the_same_request_and_starts_nothing(
        self, store: SqliteRunStore
    ) -> None:
        first, _ = store.start(new())
        again, started = store.start(new())

        assert not started
        assert again.request_number == first.request_number

    def test_concurrent_starts_get_distinct_numbers(self, sqlite_path: Path, timer: Timer) -> None:
        stores = [SqliteRunStore(sqlite_path, FixedClock(START), timer=timer) for _ in range(8)]

        numbers = _together(
            [lambda s=s, i=i: s.start(new(f"k{i}"))[0].request_number for i, s in enumerate(stores)]
        )

        assert sorted(numbers) == [f"REQ-{i:06d}" for i in range(1, 9)]

    def test_concurrent_starts_with_one_key_start_one_run(
        self, sqlite_path: Path, timer: Timer
    ) -> None:
        stores = [SqliteRunStore(sqlite_path, FixedClock(START), timer=timer) for _ in range(8)]

        results = _together([lambda s=s: s.start(new())[1] for s in stores])

        assert results.count(True) == 1


class TestFlag:
    def test_flagging_escalates_the_request(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number

        record = store.flag(number, "Not in the bundle.", by="agent")

        assert record.status is RequestStatus.ESCALATED
        assert record.flag is not None
        assert (record.flag.reason, record.flag.by, record.flag.at) == (
            "Not in the bundle.",
            "agent",
            START,
        )

    def test_flagging_again_changes_nothing(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number
        first = store.flag(number, "First reason.", by="agent")

        again = store.flag(number, "Second reason.", by="code")

        assert again.flag == first.flag

    def test_a_flag_survives_finalising(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number
        store.flag(number, "Not in the bundle.", by="agent")

        finish(store, number, Outcome.ESCALATE)

        assert store.flag(number, "Late.", by="agent").flag.reason == "Not in the bundle."  # type: ignore[union-attr]

    def test_a_decided_request_cannot_be_flagged(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number
        finish(store, number)

        with pytest.raises(RequestStateError):
            store.flag(number, "Too late.", by="agent")

    def test_an_unknown_request_cannot_be_flagged(self, store: SqliteRunStore) -> None:
        with pytest.raises(UnknownRequestError):
            store.flag("REQ-999999", "Nothing there.", by="agent")


class TestFinalise:
    def test_writes_decision_steps_note_and_ledger(
        self, store: SqliteRunStore, sqlite_path: Path, timer: Timer
    ) -> None:
        number = store.start(new())[0].request_number
        timer.advance(seconds=30)

        finish(store, number)

        record = read(sqlite_path, number)
        assert record.status is RequestStatus.APPROVED
        assert record.decision == decision()
        assert record.decided_at == START
        assert record.run_finished_at == REAL_START + timedelta(seconds=30)
        assert record.steps == STEPS
        assert [n.text for n in record.work_notes] == ["Approved by the agent."]
        entries = SqliteDecisionLedger(sqlite_path).for_request(number)
        assert [e.draft.final for e in entries] == ["approve"]
        assert verify_chain(SqliteDecisionLedger(sqlite_path).entries()) == ()

    def test_a_run_is_finalised_once(self, store: SqliteRunStore, sqlite_path: Path) -> None:
        number = store.start(new())[0].request_number
        finish(store, number)

        with pytest.raises(RequestStateError):
            finish(store, number, Outcome.ESCALATE)

        assert read(sqlite_path, number).status is RequestStatus.APPROVED
        assert len(SqliteDecisionLedger(sqlite_path).for_request(number)) == 1

    def test_concurrent_finalises_write_one_decision(self, sqlite_path: Path, timer: Timer) -> None:
        stores = [SqliteRunStore(sqlite_path, FixedClock(START), timer=timer) for _ in range(6)]
        number = stores[0].start(new())[0].request_number

        def attempt(s: SqliteRunStore) -> bool:
            try:
                finish(s, number)
            except RequestStateError:
                return False
            return True

        results = _together([lambda s=s: attempt(s) for s in stores])

        assert results.count(True) == 1
        assert len(SqliteDecisionLedger(sqlite_path).for_request(number)) == 1

    @pytest.mark.parametrize("outcome", [Outcome.APPROVE, Outcome.DENY])
    def test_a_flagged_request_can_only_end_escalated(
        self, store: SqliteRunStore, sqlite_path: Path, outcome: Outcome
    ) -> None:
        number = store.start(new())[0].request_number
        store.flag(number, "Not sure.", by="agent")

        with pytest.raises(RequestStateError):
            finish(store, number, outcome)

        assert read(sqlite_path, number).status is RequestStatus.ESCALATED
        assert SqliteDecisionLedger(sqlite_path).for_request(number) == []

    def test_a_failed_ledger_write_changes_nothing(
        self, store: SqliteRunStore, sqlite_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        number = store.start(new())[0].request_number

        def boom(*args: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(sqlite_runs, "append_row", boom)

        with pytest.raises(OSError, match="disk full"):
            finish(store, number)

        record = read(sqlite_path, number)
        assert record.status is RequestStatus.CHECKING_POLICY
        assert record.decision is None and record.work_notes == () and record.steps == ()

    def test_a_private_request_stores_no_steps(
        self, store: SqliteRunStore, sqlite_path: Path
    ) -> None:
        number = store.start(new(private=True))[0].request_number

        with pytest.raises(ValueError, match="private"):
            finish(store, number, Outcome.ESCALATE)

        assert read(sqlite_path, number).steps == ()

    def test_the_ledger_row_must_be_for_this_request(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number

        with pytest.raises(ValueError, match="REQ-000099"):
            store.finalise(
                number, decision=decision(), steps=(), notes=(), ledger=draft("REQ-000099")
            )


class TestReview:
    def _escalated(self, store: SqliteRunStore) -> str:
        number = store.start(new())[0].request_number
        finish(store, number, Outcome.ESCALATE)
        return number

    def _review(self, store: SqliteRunStore, number: str, expected: RequestStatus) -> RequestRecord:
        return store.review(
            number,
            expected=expected,
            decision=decision(),
            reviewer_id="KES-1004",
            note="Agreed with the manager.",
            ledger=draft(number, event="override"),
        )

    def test_writes_the_decision_note_and_ledger(
        self, store: SqliteRunStore, sqlite_path: Path
    ) -> None:
        number = self._escalated(store)

        record = self._review(store, number, RequestStatus.ESCALATED)

        assert record.status is RequestStatus.APPROVED
        assert record.work_notes[-1].author == "KES-1004"
        assert record.steps == STEPS
        assert len(SqliteDecisionLedger(sqlite_path).for_request(number)) == 2

    def test_a_stale_view_is_refused(self, store: SqliteRunStore, sqlite_path: Path) -> None:
        number = self._escalated(store)
        self._review(store, number, RequestStatus.ESCALATED)

        with pytest.raises(RequestStateError):
            self._review(store, number, RequestStatus.ESCALATED)

        assert len(SqliteDecisionLedger(sqlite_path).for_request(number)) == 2

    def test_a_running_request_cannot_be_reviewed(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number
        store.flag(number, "Not sure.", by="agent")

        with pytest.raises(RequestStateError):
            self._review(store, number, RequestStatus.ESCALATED)

    def test_a_case_can_be_closed(self, store: SqliteRunStore) -> None:
        number = self._escalated(store)

        record = store.review(
            number,
            expected=RequestStatus.ESCALATED,
            decision=DecisionRecord(
                outcome=Outcome.ESCALATE,
                status=RequestStatus.CLOSED,
                clauses=(),
                reasons=(),
                pipeline="review",
                strategy="close",
                trace_id=None,
                explanation="Closed by a reviewer.",
            ),
            reviewer_id="KES-1004",
            note="Handled by phone.",
            ledger=draft(number, "escalate", event="close"),
        )

        assert record.status is RequestStatus.CLOSED


class TestUnfinished:
    def test_lists_runs_that_started_before_the_cutoff_and_never_finished(
        self, store: SqliteRunStore, timer: Timer
    ) -> None:
        stuck = store.start(new("stuck"))[0].request_number
        flagged = store.start(new("flagged"))[0].request_number
        store.flag(flagged, "Not sure.", by="agent")
        done = store.start(new("done"))[0].request_number
        finish(store, done)
        timer.advance(minutes=10)
        store.start(new("fresh"))

        found = store.unfinished_since_before(timer.now() - timedelta(minutes=5))

        assert [r.request_number for r in found] == [stuck, flagged]

    def test_a_run_cannot_finish_after_it_was_taken_over(self, store: SqliteRunStore) -> None:
        number = store.start(new())[0].request_number
        finish(store, number, Outcome.ESCALATE)  # the reaper

        with pytest.raises(RequestStateError):
            finish(store, number)


class TestUsage:
    @pytest.fixture
    def usage(self, sqlite_path: Path, timer: Timer) -> SqliteUsageLog:
        return SqliteUsageLog(sqlite_path, timer)

    def test_allows_uses_up_to_the_limit(self, usage: SqliteUsageLog, timer: Timer) -> None:
        since = timer.now() - timedelta(hours=1)

        allowed = [usage.try_use("KES-1001", "request", limit=2, since=since) for _ in range(3)]

        assert allowed == [True, True, False]

    def test_limits_are_per_employee_and_per_kind(
        self, usage: SqliteUsageLog, timer: Timer
    ) -> None:
        since = timer.now() - timedelta(hours=1)
        usage.try_use("KES-1001", "request", limit=1, since=since)

        assert usage.try_use("KES-1002", "request", limit=1, since=since)
        assert usage.try_use("KES-1001", "question", limit=1, since=since)

    def test_old_uses_stop_counting(self, usage: SqliteUsageLog, timer: Timer) -> None:
        usage.try_use("KES-1001", "request", limit=1, since=timer.now() - timedelta(hours=1))
        timer.advance(hours=2)

        assert usage.try_use("KES-1001", "request", limit=1, since=timer.now() - timedelta(hours=1))

    def test_concurrent_uses_never_pass_the_limit(self, sqlite_path: Path, timer: Timer) -> None:
        logs = [SqliteUsageLog(sqlite_path, timer) for _ in range(10)]
        since = timer.now() - timedelta(hours=1)

        results = _together(
            [lambda u=u: u.try_use("KES-1001", "request", limit=3, since=since) for u in logs]
        )

        assert results.count(True) == 3

    def test_adds_up_model_spend(self, usage: SqliteUsageLog, timer: Timer) -> None:
        usage.add_cost("KES-1001", 0.25)
        usage.add_cost("KES-1002", 0.5)
        since = timer.now() - timedelta(hours=1)

        assert usage.cost_since(since) == pytest.approx(0.75)
        timer.advance(hours=2)
        assert usage.cost_since(timer.now() - timedelta(hours=1)) == 0


def _together[T](calls: list[Callable[[], T]]) -> list[T]:
    """Run the calls on threads that all start at once; re-raise the first failure."""
    barrier = threading.Barrier(len(calls))
    results: list[T] = []
    errors: list[BaseException] = []

    def run(call: Callable[[], T]) -> None:
        barrier.wait()
        try:
            results.append(call())
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(c,)) for c in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]
    return results
