"""``config/app.yaml``: the router's confidence thresholds and the gate's limits and flags."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import GateLimits
from kestrel.domain.routing import RouteThresholds
from kestrel.errors import ConfigurationError


@dataclass(frozen=True)
class AppConfig:
    """Orchestration settings that aren't policy."""

    route: RouteThresholds
    run_cost_ceiling_usd: float
    denial_signoff_required: bool

    def gate_limits(self, entitlements: Entitlements) -> GateLimits:
        """The gate's limits; the cost threshold comes from the policy's own numbers."""
        return GateLimits(
            cost_threshold_usd=entitlements.exception_threshold_usd,
            run_cost_ceiling_usd=self.run_cost_ceiling_usd,
            signoff_required=self.denial_signoff_required,
        )


def load_app_config(path: Path) -> AppConfig:
    """Read and check the file.

    Raises:
        ConfigurationError: On a missing key or a value out of range.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    try:
        router, gate = data["router"], data["gate"]
        config = AppConfig(
            route=RouteThresholds(
                type_confidence=_probability(router["type_confidence"]),
                out_of_scope_confidence=_probability(router["out_of_scope_confidence"]),
            ),
            run_cost_ceiling_usd=_non_negative(gate["run_cost_ceiling_usd"]),
            denial_signoff_required=_flag(gate["denial_signoff_required"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigurationError(f"{path.name}: {exc}") from exc
    return config


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"expected a number, got {value!r}")
    return float(value)


def _probability(value: Any) -> float:
    number = _number(value)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"a confidence must be between 0 and 1, got {number}")
    return number


def _non_negative(value: Any) -> float:
    number = _number(value)
    if number < 0:
        raise ValueError(f"must not be negative, got {number}")
    return number


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"expected true or false, got {value!r}")
    return value
