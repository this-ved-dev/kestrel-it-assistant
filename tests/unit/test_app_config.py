"""config/app.yaml: orchestration thresholds and flags, validated on load."""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.domain.gate import GateLimits
from kestrel.domain.routing import RouteThresholds
from kestrel.errors import ConfigurationError
from kestrel.orchestration.app_config import AppConfig, load_app_config
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
GOOD = """
router:
  type_confidence: 0.6
  out_of_scope_confidence: 0.8
gate:
  run_cost_ceiling_usd: 0.5
  denial_signoff_required: true
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "app.yaml"
    path.write_text(text)
    return path


def test_the_shipped_config() -> None:
    config = load_app_config(ROOT / "config" / "app.yaml")

    assert config.route == RouteThresholds(type_confidence=0.6, out_of_scope_confidence=0.8)
    assert config.run_cost_ceiling_usd == 0.5 and config.denial_signoff_required is True


def test_gate_limits_take_the_cost_threshold_from_the_entitlements() -> None:
    config = AppConfig(RouteThresholds(0.6, 0.8), 0.5, denial_signoff_required=False)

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
        "gate: {}\n",
        "[]\n",
    ],
)
def test_bad_config_is_refused(tmp_path: Path, broken: str) -> None:
    with pytest.raises(ConfigurationError):
        load_app_config(write(tmp_path, broken))
