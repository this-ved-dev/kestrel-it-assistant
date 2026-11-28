"""``config/app.yaml``: router thresholds, the gate's limits, the agent's limits, the queue."""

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


@dataclass(frozen=True)
class AgentSettings:
    """The decision agent's limits (brief section 6).

    Attributes:
        max_steps: Decider model calls per run, revisions included.
        max_revisions: Times the critic may send a proposal back.
        model_timeout_s: Each model request's timeout.
        model_max_retries: Retries the model client makes after a failed request.
        tool_timeout_s: Each MCP tool call's timeout, end to end.
        run_deadline_s: The whole run's deadline; no model call starts after it.
    """

    max_steps: int
    max_revisions: int
    model_timeout_s: float
    model_max_retries: int
    tool_timeout_s: float
    run_deadline_s: float


DEFAULT_AGENT = AgentSettings(8, 2, 90.0, 1, 15.0, 300.0)


@dataclass(frozen=True)
class ServiceSettings:
    """The service's limits (brief section 8).

    Attributes:
        requests_per_hour: Model-backed actions one employee may take per hour (reading a
            request and asking a policy question each count once).
        daily_spend_usd: Model spend by everyone per UTC day; past it, nothing calls a model.
        draft_ttl_s: How long a read request waits, in memory, to be confirmed.
    """

    requests_per_hour: int
    daily_spend_usd: float
    draft_ttl_s: float


DEFAULT_SERVICE = ServiceSettings(20, 5.0, 1800.0)


@dataclass(frozen=True)
class AppConfig:
    """Orchestration settings that aren't policy."""

    route: RouteThresholds
    run_cost_ceiling_usd: float
    denial_signoff_required: bool
    queue: QueueSettings
    review_within: str = "2 working days"
    clarify_max_questions: int = 2
    agent: AgentSettings = DEFAULT_AGENT
    service: ServiceSettings = DEFAULT_SERVICE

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
        clarify, agent, service = data["clarify"], data["agent"], data["service"]
        config = AppConfig(
            route=RouteThresholds(
                type_confidence=_probability(router["type_confidence"]),
                out_of_scope_confidence=_probability(router["out_of_scope_confidence"]),
            ),
            run_cost_ceiling_usd=_non_negative(gate["run_cost_ceiling_usd"]),
            denial_signoff_required=_flag(gate["denial_signoff_required"]),
            review_within=_text(gate["review_within"]),
            clarify_max_questions=_positive_int(clarify["max_questions"]),
            agent=_agent(agent),
            service=ServiceSettings(
                requests_per_hour=_positive_int(service["requests_per_hour"]),
                daily_spend_usd=_positive(service["daily_spend_usd"]),
                draft_ttl_s=_positive(service["draft_ttl_s"]),
            ),
            queue=QueueSettings(
                retry=RetryPolicy(
                    max_attempts=_positive_int(queue["max_attempts"]),
                    base_delay_s=_non_negative(queue["base_delay_s"]),
                    max_delay_s=_non_negative(queue["max_delay_s"]),
                ),
                lease_for=timedelta(seconds=_non_negative(queue["lease_s"])),
                concurrency=_positive_int(queue["concurrency"]),
            ),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigurationError(f"{path.name}: {exc}") from exc
    return config


def _agent(raw: Any) -> AgentSettings:
    settings = AgentSettings(
        max_steps=_positive_int(raw["max_steps"]),
        max_revisions=_whole(raw["max_revisions"]),
        model_timeout_s=_positive(raw["model_timeout_s"]),
        model_max_retries=_whole(raw["model_max_retries"]),
        tool_timeout_s=_positive(raw["tool_timeout_s"]),
        run_deadline_s=_positive(raw["run_deadline_s"]),
    )
    if settings.run_deadline_s <= settings.model_timeout_s:
        raise ValueError("agent.run_deadline_s must be longer than agent.model_timeout_s")
    return settings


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


def _positive(value: Any) -> float:
    number = _number(value)
    if number <= 0:
        raise ValueError(f"must be more than 0, got {number}")
    return number


def _whole(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"expected a whole number of at least 0, got {value!r}")
    return value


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
