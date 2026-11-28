"""Structured entitlements: the service catalogue, role bundles and policy constants.

This is the source of truth for every number the policy engine checks (ADR 0004). The
readable Equipment Standard states the same facts, and a drift test keeps the two in step.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class ItemCategory(StrEnum):
    """What kind of thing an item is. Tracked categories have asset records."""

    LAPTOP = "laptop"
    MONITOR = "monitor"
    DOCK = "dock"
    TABLET = "tablet"
    WORKSTATION = "workstation"
    KEYBOARD = "keyboard"
    MOUSE = "mouse"
    HEADSET = "headset"
    WEBCAM = "webcam"
    LAPTOP_STAND = "laptop_stand"
    CHARGER = "charger"


@dataclass(frozen=True)
class CatalogueItem:
    """One orderable item in the service catalogue.

    Attributes:
        item_id: Catalogue ID such as ``"MON-27"``.
        name: Display name.
        category: The item's category.
        cost_usd: Unit cost in whole US dollars.
        tracked: True for assets with records in the register; False for consumables.
    """

    item_id: str
    name: str
    category: ItemCategory
    cost_usd: int
    tracked: bool

    def __post_init__(self) -> None:
        if self.cost_usd < 0:
            raise ValueError(f"{self.item_id}: cost must not be negative")


@dataclass(frozen=True)
class Allowance:
    """How many items of one category a bundle allows, and which catalogue items qualify."""

    category: ItemCategory
    items: frozenset[str]
    max_quantity: int


@dataclass(frozen=True)
class RoleBundle:
    """The standard equipment for one role.

    Attributes:
        bundle_id: Stable ID such as ``"engineering"``.
        name: Display name.
        clause: Section ID of the bundle in the Equipment Standard.
        allowances: Tracked-item allowances, one per category.
        consumables: Untracked catalogue items the role may order.
        laptop_refresh_months: Laptop refresh cycle, or None when laptops aren't refreshed.
        refresh_clause: Section ID that states the refresh rule for this bundle.
        visibility: Visibility of the document the bundle is published in.
    """

    bundle_id: str
    name: str
    clause: str
    allowances: tuple[Allowance, ...]
    consumables: frozenset[str]
    laptop_refresh_months: int | None
    refresh_clause: str
    visibility: str = "all"

    def allowance_for(self, item_id: str) -> Allowance | None:
        """Return the allowance that covers ``item_id``, or None if the bundle excludes it."""
        return next((a for a in self.allowances if item_id in a.items), None)

    def allowance_for_category(self, category: ItemCategory) -> Allowance | None:
        """Return the bundle's allowance for a category, or None."""
        return next((a for a in self.allowances if a.category is category), None)

    def includes(self, item_id: str) -> bool:
        """True if the bundle allows this catalogue item, tracked or consumable."""
        return item_id in self.consumables or self.allowance_for(item_id) is not None


@dataclass(frozen=True)
class CostTier:
    """A cost band for a whole request. ``max_usd`` None means no upper bound."""

    tier: str
    max_usd: int | None
    description: str


@dataclass(frozen=True)
class PolicyClauses:
    """Section IDs the engine cites for each rule. Every one must exist in the corpus."""

    tracked_assets: str
    catalogue: str
    no_asset_record: str
    early_replacement: str
    monitor_limit: str
    single_items: str
    fault_only_replacement: str
    cost_threshold: str
    consumables: str
    home_office: str
    sensitive: str
    contractors: str
    exceptions: str
    escalation: str

    def all(self) -> tuple[str, ...]:
        """Every clause ID, in field order."""
        return tuple(getattr(self, name) for name in self.__dataclass_fields__)


@dataclass(frozen=True)
class Entitlements:
    """The whole structured policy.

    Attributes:
        version: Must equal the Equipment Standard's version.
        effective_date: Must equal the Equipment Standard's effective date.
        policy_document: Document ID of the Equipment Standard.
        catalogue: Items by catalogue ID.
        bundles: Role bundles by bundle ID.
        exception_threshold_usd: A request whose total cost is above this is escalated.
        consumable_max_per_request: Most of one consumable item a single request may order.
        cost_tiers: Cost bands, cheapest first.
        clauses: Section IDs the engine cites.
        visibility_grants: For each visibility class, the document visibilities it may read.
        it_staff_departments: Departments whose members get the ``it_staff`` class.
    """

    version: str
    effective_date: date
    policy_document: str
    catalogue: Mapping[str, CatalogueItem]
    bundles: Mapping[str, RoleBundle]
    exception_threshold_usd: int
    consumable_max_per_request: int
    cost_tiers: tuple[CostTier, ...]
    clauses: PolicyClauses
    visibility_grants: Mapping[str, frozenset[str]]
    it_staff_departments: frozenset[str]

    def cost_tier(self, total_usd: int) -> CostTier:
        """Return the tier a request total falls in."""
        for tier in self.cost_tiers:
            if tier.max_usd is None or total_usd <= tier.max_usd:
                return tier
        raise ValueError("cost tiers must end with an unbounded tier")


def visible_catalogue(entitlements: Entitlements, visibility_class: str) -> list[CatalogueItem]:
    """Catalogue items a visibility class may see, sorted by ID.

    An item is visible when a bundle published in a document the class may read includes
    it, so executive-only items stay out of a standard employee's prompt.

    Raises:
        KeyError: If the visibility class is unknown.
    """
    grants = entitlements.visibility_grants[visibility_class]
    ids: set[str] = set()
    for bundle in entitlements.bundles.values():
        if bundle.visibility in grants:
            ids |= set(bundle.consumables)
            for allowance in bundle.allowances:
                ids |= set(allowance.items)
    return [entitlements.catalogue[i] for i in sorted(ids) if i in entitlements.catalogue]
