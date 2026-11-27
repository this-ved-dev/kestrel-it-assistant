"""Load ``policy/entitlements.yaml`` into :class:`~kestrel.domain.entitlements.Entitlements`.

Validation is strict: unknown keys, missing keys, unknown categories and allowances that
name items outside the catalogue (or in the wrong category) all fail loudly, because a
silent typo here changes what the engine approves.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from kestrel.domain.entitlements import (
    Allowance,
    CatalogueItem,
    CostTier,
    Entitlements,
    ItemCategory,
    PolicyClauses,
    RoleBundle,
)

_TOP = (
    "version",
    "effective_date",
    "policy_document",
    "exception_threshold_usd",
    "consumable_max_per_request",
    "cost_tiers",
    "clauses",
    "visibility_grants",
    "it_staff_departments",
    "catalogue",
    "bundles",
)
_ITEM = ("id", "name", "category", "cost_usd", "tracked")
_BUNDLE = (
    "name",
    "clause",
    "visibility",
    "laptop_refresh_months",
    "refresh_clause",
    "allowances",
    "consumables",
)
_ALLOWANCE = ("items", "max")
_TIER = ("tier", "max_usd", "description")


def load_entitlements(path: Path) -> Entitlements:
    """Read and validate the entitlements file.

    Raises:
        ValueError: If the file breaks any validation rule; the message names the field.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError(f"{path.name}: expected a mapping at the top level")
    return parse_entitlements(data)


def parse_entitlements(data: Mapping[str, Any]) -> Entitlements:
    """Validate an already-parsed entitlements mapping."""
    _check_keys(data, _TOP, "entitlements")

    catalogue = {item.item_id: item for item in map(_parse_item, data["catalogue"])}
    if len(catalogue) != len(data["catalogue"]):
        raise ValueError("catalogue: duplicate item id")

    bundles = {
        bundle_id: _parse_bundle(bundle_id, raw, catalogue)
        for bundle_id, raw in data["bundles"].items()
    }

    tiers = []
    for raw in data["cost_tiers"]:
        _check_keys(raw, _TIER, "cost_tiers")
        tiers.append(CostTier(str(raw["tier"]), raw["max_usd"], str(raw["description"])))
    if not tiers or tiers[-1].max_usd is not None:
        raise ValueError("cost_tiers: the last tier must have max_usd: null")

    clause_fields = tuple(PolicyClauses.__dataclass_fields__)
    _check_keys(data["clauses"], clause_fields, "clauses")

    effective = data["effective_date"]
    if not isinstance(effective, dt.date):
        effective = dt.date.fromisoformat(str(effective))

    return Entitlements(
        version=str(data["version"]),
        effective_date=effective,
        policy_document=str(data["policy_document"]),
        catalogue=catalogue,
        bundles=bundles,
        exception_threshold_usd=int(data["exception_threshold_usd"]),
        consumable_max_per_request=int(data["consumable_max_per_request"]),
        cost_tiers=tuple(tiers),
        clauses=PolicyClauses(**{k: str(data["clauses"][k]) for k in clause_fields}),
        visibility_grants={
            name: frozenset(map(str, grants)) for name, grants in data["visibility_grants"].items()
        },
        it_staff_departments=frozenset(map(str, data["it_staff_departments"])),
    )


def _parse_item(raw: Mapping[str, Any]) -> CatalogueItem:
    _check_keys(raw, _ITEM, f"catalogue item {raw.get('id', '?')}")
    return CatalogueItem(
        item_id=str(raw["id"]),
        name=str(raw["name"]),
        category=_category(raw["category"], f"catalogue item {raw['id']}"),
        cost_usd=int(raw["cost_usd"]),
        tracked=bool(raw["tracked"]),
    )


def _parse_bundle(
    bundle_id: str, raw: Mapping[str, Any], catalogue: Mapping[str, CatalogueItem]
) -> RoleBundle:
    where = f"bundle {bundle_id}"
    _check_keys(raw, _BUNDLE, where)

    allowances = []
    for category_name, allowance in raw["allowances"].items():
        category = _category(category_name, where)
        _check_keys(allowance, _ALLOWANCE, f"{where} allowance {category_name}")
        items = frozenset(map(str, allowance["items"]))
        for item_id in sorted(items):
            if item_id not in catalogue:
                raise ValueError(f"{where}: allowance names {item_id}, not in the catalogue")
            if catalogue[item_id].category is not category:
                raise ValueError(
                    f"{where}: {item_id} is a {catalogue[item_id].category}, "
                    f"not a {category} allowance"
                )
        allowances.append(Allowance(category, items, int(allowance["max"])))

    consumables = frozenset(map(str, raw["consumables"]))
    for item_id in sorted(consumables):
        if item_id not in catalogue:
            raise ValueError(f"{where}: consumable {item_id} is not in the catalogue")
        if catalogue[item_id].tracked:
            raise ValueError(f"{where}: {item_id} is tracked, so it can't be a consumable")

    refresh = raw["laptop_refresh_months"]
    return RoleBundle(
        bundle_id=bundle_id,
        name=str(raw["name"]),
        clause=str(raw["clause"]),
        allowances=tuple(allowances),
        consumables=consumables,
        laptop_refresh_months=None if refresh is None else int(refresh),
        refresh_clause=str(raw["refresh_clause"]),
        visibility=str(raw["visibility"]),
    )


def _category(value: object, where: str) -> ItemCategory:
    try:
        return ItemCategory(str(value))
    except ValueError:
        raise ValueError(f"{where}: unknown category {value!r}") from None


def _check_keys(raw: object, expected: tuple[str, ...], where: str) -> None:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}: expected a mapping")
    unknown = sorted(set(raw) - set(expected))
    missing = [key for key in expected if key not in raw]
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {', '.join(unknown)}")
    if missing:
        raise ValueError(f"{where}: missing key(s) {', '.join(missing)}")
