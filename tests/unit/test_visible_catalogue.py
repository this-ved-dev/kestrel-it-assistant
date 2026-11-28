"""The catalogue an employee's visibility class may see (for the extractor's prompt)."""

from __future__ import annotations

from kestrel.domain.entitlements import visible_catalogue
from tests.factories import entitlements


def test_standard_employees_never_see_executive_only_items() -> None:
    ids = {item.item_id for item in visible_catalogue(entitlements(), "standard")}

    assert "LAP-14-EXEC" not in ids
    assert {"MON-27", "DOCK-USBC", "LAP-14-STD"} <= ids


def test_executives_see_their_items() -> None:
    ids = {item.item_id for item in visible_catalogue(entitlements(), "executive")}

    assert "LAP-14-EXEC" in ids


def test_the_order_is_stable() -> None:
    first = [i.item_id for i in visible_catalogue(entitlements(), "standard")]

    assert first == sorted(first)
