"""EntitlementCatalog and Clock contracts."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock, SystemClock
from kestrel.adapters.files.entitlements import YamlEntitlementCatalog
from kestrel.adapters.memory.records import InMemoryEntitlementCatalog
from kestrel.ports.clock import Clock
from kestrel.ports.records import EntitlementCatalog
from tests.factories import entitlements

from .conftest import ROOT

POLICY = ROOT / "policy" / "entitlements.yaml"


@pytest.fixture(params=["memory", "yaml"])
def catalog(request: pytest.FixtureRequest) -> Iterator[EntitlementCatalog]:
    if request.param == "memory":
        yield InMemoryEntitlementCatalog(entitlements())
    else:
        yield YamlEntitlementCatalog(POLICY)


def test_catalog_serves_the_current_entitlements(catalog: EntitlementCatalog) -> None:
    ent = catalog.entitlements()

    assert ent == entitlements()
    assert ent.version == "3.2"


def test_yaml_catalog_picks_up_an_edit(tmp_path: Path) -> None:
    """Re-indexing (brief section 4.2) relies on seeing entitlement changes without a restart."""
    path = tmp_path / "entitlements.yaml"
    path.write_text(POLICY.read_text())
    catalog = YamlEntitlementCatalog(path)
    assert catalog.entitlements().exception_threshold_usd == 2500

    path.write_text(
        POLICY.read_text().replace("exception_threshold_usd: 2500", "exception_threshold_usd: 3000")
    )

    assert catalog.entitlements().exception_threshold_usd == 3000


@pytest.fixture(params=["fixed", "system"])
def clock(request: pytest.FixtureRequest) -> Clock:
    if request.param == "fixed":
        return FixedClock(datetime(2026, 11, 27, 23, 30, tzinfo=UTC))
    return SystemClock()


def test_now_is_timezone_aware_and_today_matches(clock: Clock) -> None:
    now = clock.now()

    assert now.tzinfo is not None
    assert clock.today() in (now.date(), clock.now().date())


def test_fixed_clock_advances_only_when_told() -> None:
    clock = FixedClock(datetime(2026, 11, 27, 9, tzinfo=UTC))
    clock.advance(timedelta(days=1))

    assert clock.today() == date(2026, 11, 28)


def test_fixed_clock_rejects_naive_times() -> None:
    with pytest.raises(ValueError, match="timezone"):
        FixedClock(datetime(2026, 11, 27, 9))
