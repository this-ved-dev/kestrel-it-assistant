"""A seeded SQLite database and the four tools' plain functions over it."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.files.entitlements import YamlEntitlementCatalog
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.adapters.sqlite.records import connect, initialise_database
from kestrel.adapters.sqlite.runs import SqliteRunStore
from kestrel.data.dataset import load_dataset
from kestrel.domain.ledger import LedgerDraft
from kestrel.domain.models import (
    Delivery,
    EquipmentRequest,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.requests import DecisionRecord, NewRequest, RequestStatus
from kestrel.mcp_server.functions import EquipmentFunctions

ROOT = Path(__file__).resolve().parents[2]
AS_OF = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)

PRIYA, MARCUS, AISHA, HANNAH, SAMUEL = (
    "KES-1001",
    "KES-1002",
    "KES-1003",
    "KES-1013",
    "KES-1008",
)
OWEN, VICTOR, MAYA, ETHAN = "KES-1010", "KES-1014", "KES-1017", "KES-1020"


class Env:
    """The functions and the stores behind them."""

    def __init__(self, path: Path) -> None:
        clock = FixedClock(AS_OF)
        self.path = path
        self.records = SqliteRecordAccess(path, clock)
        self.runs = SqliteRunStore(path, clock)
        self.entitlements = YamlEntitlementCatalog(ROOT / "policy" / "entitlements.yaml")
        self.functions = EquipmentFunctions(self.records, self.runs, self.entitlements, clock)
        self._keys = 0

    def request(
        self,
        employee_id: str,
        item_id: str | None,
        *,
        quantity: int = 1,
        replacement: bool = False,
        reason: str | None = None,
        description: str = "",
        delivery: Delivery = Delivery.OFFICE,
        request_type: RequestType = RequestType.IN_BUNDLE_REQUEST,
    ) -> str:
        """Start a run for one request and return its number."""
        self._keys += 1
        line = RequestLine(item_id, quantity, replacement, description)
        record, _ = self.runs.start(
            NewRequest(
                employee_id=employee_id,
                conversation_id=f"web:{self._keys}",
                summary="Equipment",
                idempotency_key=f"key-{self._keys}",
                request_type=request_type,
                request=EquipmentRequest(employee_id, (line,), delivery, reason),
            )
        )
        return record.request_number

    def decided(self, employee_id: str, item_id: str) -> str:
        """A request whose run has already approved it."""
        number = self.request(employee_id, item_id)
        self.runs.finalise(
            number,
            decision=DecisionRecord(
                outcome=Outcome.APPROVE,
                status=RequestStatus.APPROVED,
                clauses=("EQ-5.1",),
                reasons=(),
                pipeline="agent",
                strategy="react",
                trace_id=None,
                explanation="Approved.",
            ),
            steps=(),
            notes=(),
            ledger=LedgerDraft(
                event="decision",
                request_number=number,
                trace_id="0" * 32,
                recorded_at=AS_OF,
                actor="kestrel-agent",
                pipeline="agent",
                strategy="react",
                proposed="approve",
                final="approve",
                status="approved",
                clauses=("EQ-5.1",),
                reasons=(),
                rules_fired=(),
                override_reason=None,
                prompt_versions=(),
                run_cost_usd=0.0,
            ),
        )
        return number


@pytest.fixture
def env(tmp_path: Path) -> Env:
    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        initialise_database(conn, lambda: load_dataset(ROOT / "data" / "seed"))
    return Env(path)
