"""``config/app.yaml``: router thresholds, the gate's limits and flags, clarification, the queue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import GateLimits
from kestrel.domain.queue import RetryPolicy
from kestrel.domain.routing import RouteThresholds
from kestrel.errors import ConfigurationError


@dataclass(frozen=True)
class QueueSettings:
    """How decision runs are queued, leased and retried."""

    retry: RetryPolicy
    lease_for: timedelta
    concurrency: int
    safety_net_after: timedelta


@dataclass(frozen=True)
class AppConfig:
    """Orchestration settings that aren't policy."""

    route: RouteThresholds
    run_cost_ceiling_usd: float
    denial_signoff_required: bool
    queue: QueueSettings
    review_within: str = "2 working days"
    clarify_max_questions: int = 2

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
        router, gate, queue = data["router"], data["gate"], data["queue"]
        clarify = data["clarify"]
        config = AppConfig(
            route=RouteThresholds(
                type_confidence=_probability(router["type_confidence"]),
                out_of_scope_confidence=_probability(router["out_of_scope_confidence"]),
            ),
            run_cost_ceiling_usd=_non_negative(gate["run_cost_ceiling_usd"]),
            denial_signoff_required=_flag(gate["denial_signoff_required"]),
            review_within=_text(gate["review_within"]),
            clarify_max_questions=_positive_int(clarify["max_questions"]),
            queue=QueueSettings(
                retry=RetryPolicy(
                    max_attempts=_positive_int(queue["max_attempts"]),
                    base_delay_s=_non_negative(queue["base_delay_s"]),
                    max_delay_s=_non_negative(queue["max_delay_s"]),
                ),
                lease_for=timedelta(seconds=_non_negative(queue["lease_s"])),
                concurrency=_positive_int(queue["concurrency"]),
                safety_net_after=timedelta(seconds=_non_negative(queue["safety_net_after_s"])),
            ),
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


def _positive_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"expected a whole number of at least 1, got {value!r}")
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"expected a non-blank string, got {value!r}")
    return value.strip()


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"expected true or false, got {value!r}")
    return value
