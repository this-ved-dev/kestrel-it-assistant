"""config/app.yaml: orchestration thresholds and flags, validated on load."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from kestrel.domain.gate import GateLimits
from kestrel.domain.queue import RetryPolicy
from kestrel.domain.routing import RouteThresholds
from kestrel.errors import ConfigurationError
from kestrel.orchestration.app_config import (
    AgentSettings,
    AppConfig,
    QueueSettings,
    ServiceSettings,
    load_app_config,
)
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
QUEUE = QueueSettings(RetryPolicy(5, 2.0, 300.0), timedelta(seconds=300), 2)
GOOD = """
router:
  type_confidence: 0.6
  out_of_scope_confidence: 0.8
gate:
  run_cost_ceiling_usd: 0.5
  denial_signoff_required: true
  review_within: "2 working days"
agent:
  max_steps: 8
  max_revisions: 2
  model_timeout_s: 90
  model_max_retries: 1
  tool_timeout_s: 15
  run_deadline_s: 300
service:
  requests_per_hour: 20
  daily_spend_usd: 5
  draft_ttl_s: 1800
queue:
  max_attempts: 5
  base_delay_s: 2
  max_delay_s: 300
  lease_s: 300
  concurrency: 2
clarify:
  max_questions: 2
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "app.yaml"
    path.write_text(text)
    return path


def test_the_shipped_config() -> None:
    config = load_app_config(ROOT / "config" / "app.yaml")

    assert config.route == RouteThresholds(type_confidence=0.6, out_of_scope_confidence=0.8)
    assert config.run_cost_ceiling_usd == 0.5 and config.denial_signoff_required is True
    assert config.queue.retry == RetryPolicy(max_attempts=5, base_delay_s=2.0, max_delay_s=300.0)
    assert config.queue.lease_for == timedelta(seconds=300)
    assert config.queue.concurrency == 2


def test_the_shipped_agent_limits() -> None:
    """Brief section 6: at most 8 steps and 2 revisions, with explicit timeouts."""
    agent = load_app_config(ROOT / "config" / "app.yaml").agent

    assert (agent.max_steps, agent.max_revisions) == (8, 2)
    assert agent.model_timeout_s > 0 and agent.tool_timeout_s > 0
    assert agent.run_deadline_s > agent.model_timeout_s


def test_the_fixture_is_valid(tmp_path: Path) -> None:
    """So each broken variant below fails only because of what it breaks."""
    config = load_app_config(write(tmp_path, GOOD))

    assert config.agent == AgentSettings(8, 2, 90.0, 1, 15.0, 300.0)
    assert config.service == ServiceSettings(20, 5.0, 1800.0)


def test_the_shipped_service_limits() -> None:
    """Brief section 8: a per-employee rate limit and a daily model-spend cap."""
    service = load_app_config(ROOT / "config" / "app.yaml").service

    assert service.requests_per_hour >= 1 and service.daily_spend_usd > 0
    assert service.draft_ttl_s > 0


def test_the_clarification_limit_matches_the_golden_set() -> None:
    """The golden set's still-vague cases assume this many questions (golden-set.md)."""
    config = load_app_config(ROOT / "config" / "app.yaml")

    assert config.clarify_max_questions == 2  # the frozen still-vague cases ask twice


def test_gate_limits_take_the_cost_threshold_from_the_entitlements() -> None:
    config = AppConfig(RouteThresholds(0.6, 0.8), 0.5, denial_signoff_required=False, queue=QUEUE)

    limits = config.gate_limits(entitlements())

    assert limits == GateLimits(
        cost_threshold_usd=entitlements().exception_threshold_usd,
        run_cost_ceiling_usd=0.5,
        signoff_required=False,
    )


@pytest.mark.parametrize(
    "broken",
    [
        GOOD.replace("0.6", "1.5"),
        GOOD.replace("0.5", "-1"),
        GOOD.replace("true", '"yes"'),
        GOOD.replace("  out_of_scope_confidence: 0.8\n", ""),
        GOOD.replace("concurrency: 2", "concurrency: 0"),
        GOOD.replace("max_attempts: 5", "max_attempts: 1.5"),
        GOOD.replace("max_questions: 2", "max_questions: 0"),
        GOOD.replace("max_steps: 8", "max_steps: 0"),
        GOOD.replace("model_timeout_s: 90", "model_timeout_s: 0"),
        GOOD.replace("tool_timeout_s: 15", "tool_timeout_s: -1"),
        GOOD.replace("run_deadline_s: 300", "run_deadline_s: 60"),
        GOOD.replace("model_max_retries: 1", "model_max_retries: -1"),
        GOOD.replace("  max_revisions: 2\n", ""),
        GOOD.replace("requests_per_hour: 20", "requests_per_hour: 0"),
        GOOD.replace("daily_spend_usd: 5", "daily_spend_usd: 0"),
        GOOD.replace("draft_ttl_s: 1800", "draft_ttl_s: -5"),
        GOOD.split("queue:")[0],
        "gate: {}\n",
        "[]\n",
    ],
)
def test_bad_config_is_refused(tmp_path: Path, broken: str) -> None:
    with pytest.raises(ConfigurationError):
        load_app_config(write(tmp_path, broken))
