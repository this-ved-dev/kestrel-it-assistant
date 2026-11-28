"""config/app.yaml: the app's limits and flags, validated on load."""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.app_config import (
    AgentSettings,
    AppConfig,
    ServiceSettings,
    load_app_config,
)
from kestrel.domain.gate import GateLimits
from kestrel.errors import ConfigurationError
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
GOOD = """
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
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "app.yaml"
    path.write_text(text)
    return path


def test_the_shipped_config() -> None:
    config = load_app_config(ROOT / "config" / "app.yaml")

    assert config.run_cost_ceiling_usd == 0.5 and config.denial_signoff_required is True
    assert config.review_within == "2 working days"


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


def test_gate_limits_take_the_cost_threshold_from_the_entitlements() -> None:
    config = AppConfig(0.5, denial_signoff_required=False)

    limits = config.gate_limits(entitlements())

    assert limits == GateLimits(
        cost_threshold_usd=entitlements().exception_threshold_usd,
        run_cost_ceiling_usd=0.5,
        signoff_required=False,
    )


@pytest.mark.parametrize(
    "broken",
    [
        GOOD.replace("0.5", "-1"),
        GOOD.replace("true", '"yes"'),
        GOOD.replace("max_steps: 8", "max_steps: 0"),
        GOOD.replace("model_timeout_s: 90", "model_timeout_s: 0"),
        GOOD.replace("tool_timeout_s: 15", "tool_timeout_s: -1"),
        GOOD.replace("run_deadline_s: 300", "run_deadline_s: 60"),
        GOOD.replace("model_max_retries: 1", "model_max_retries: -1"),
        GOOD.replace("  max_revisions: 2\n", ""),
        GOOD.replace("requests_per_hour: 20", "requests_per_hour: 0"),
        GOOD.replace("daily_spend_usd: 5", "daily_spend_usd: 0"),
        GOOD.replace("draft_ttl_s: 1800", "draft_ttl_s: -5"),
        GOOD.split("service:")[0],
        "gate: {}\n",
        "[]\n",
    ],
)
def test_bad_config_is_refused(tmp_path: Path, broken: str) -> None:
    with pytest.raises(ConfigurationError):
        load_app_config(write(tmp_path, broken))
