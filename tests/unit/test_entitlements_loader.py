"""Loading the structured entitlements (policy/entitlements.yaml) into domain objects."""

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from kestrel.data.entitlements import load_entitlements, parse_entitlements
from kestrel.domain.entitlements import ItemCategory

ENTITLEMENTS = Path(__file__).resolve().parents[2] / "policy" / "entitlements.yaml"


@pytest.fixture(scope="module")
def raw() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(ENTITLEMENTS.read_text(encoding="utf-8"))
    return data


def test_repo_file_loads_with_at_least_eight_role_bundles() -> None:
    ent = load_entitlements(ENTITLEMENTS)

    assert len(ent.bundles) >= 8
    assert {"engineering", "sales", "design_ux", "data_science", "finance", "support"} <= set(
        ent.bundles
    )
    assert {"executive", "contractor"} <= set(ent.bundles)


def test_brief_numbers_are_in_the_structured_policy() -> None:
    ent = load_entitlements(ENTITLEMENTS)

    assert ent.exception_threshold_usd == 2500
    assert ent.bundles["engineering"].laptop_refresh_months == 48
    engineering_monitors = ent.bundles["engineering"].allowance_for("MON-27")
    sales_monitors = ent.bundles["sales"].allowance_for("MON-27")
    assert engineering_monitors is not None and engineering_monitors.max_quantity == 2
    assert sales_monitors is not None and sales_monitors.max_quantity == 1


def test_consumables_are_untracked_and_tracked_assets_are_tracked() -> None:
    ent = load_entitlements(ENTITLEMENTS)

    assert not ent.catalogue["MS-STD"].tracked
    assert ent.catalogue["LAP-16-PERF"].tracked
    assert ent.catalogue["LAP-16-PERF"].category is ItemCategory.LAPTOP


def test_visibility_class_grants(raw: dict[str, Any]) -> None:
    ent = parse_entitlements(raw)

    assert ent.visibility_grants["standard"] == frozenset({"all"})
    assert "executive" in ent.visibility_grants["executive"]


def test_allowance_naming_an_unknown_item_is_rejected(raw: dict[str, Any]) -> None:
    broken = copy.deepcopy(raw)
    broken["bundles"]["sales"]["allowances"]["monitor"]["items"] = ["MON-99"]

    with pytest.raises(ValueError, match=r"sales.*MON-99"):
        parse_entitlements(broken)


def test_allowance_item_in_the_wrong_category_is_rejected(raw: dict[str, Any]) -> None:
    broken = copy.deepcopy(raw)
    broken["bundles"]["sales"]["allowances"]["monitor"]["items"] = ["LAP-14-STD"]

    with pytest.raises(ValueError, match=r"LAP-14-STD.*monitor"):
        parse_entitlements(broken)


def test_tracked_item_listed_as_consumable_is_rejected(raw: dict[str, Any]) -> None:
    broken = copy.deepcopy(raw)
    broken["bundles"]["sales"]["consumables"].append("MON-27")

    with pytest.raises(ValueError, match=r"MON-27.*consumable"):
        parse_entitlements(broken)


def test_unknown_category_is_rejected(raw: dict[str, Any]) -> None:
    broken = copy.deepcopy(raw)
    broken["catalogue"][0]["category"] = "spaceship"

    with pytest.raises(ValueError, match="spaceship"):
        parse_entitlements(broken)


def test_unknown_key_is_rejected(raw: dict[str, Any]) -> None:
    """A typo such as ``max_quantty`` must fail loudly, not be ignored."""
    broken = copy.deepcopy(raw)
    broken["bundles"]["sales"]["allowances"]["monitor"]["max_quantty"] = 3

    with pytest.raises(ValueError, match="max_quantty"):
        parse_entitlements(broken)


def test_missing_key_is_rejected(raw: dict[str, Any]) -> None:
    broken = copy.deepcopy(raw)
    del broken["exception_threshold_usd"]

    with pytest.raises(ValueError, match="exception_threshold_usd"):
        parse_entitlements(broken)


def test_the_tracked_assets_clause_is_named() -> None:
    """My equipment cites the asset-register section, from config rather than code."""
    from tests.factories import entitlements

    assert entitlements().clauses.tracked_assets == "EQ-2.2"
