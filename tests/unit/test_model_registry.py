"""Model registry (ADR 0007): roles map to models and Foundry deployments from config."""

from pathlib import Path
from typing import Any

import pytest

from kestrel.domain.cost import Prices
from kestrel.orchestration.model_registry import ConfigurationError, ModelRegistry

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def registry() -> ModelRegistry:
    return ModelRegistry.from_yaml(ROOT / "config" / "models.yaml")


def config(**role_overrides: Any) -> dict[str, Any]:
    prices = {"input": 2.0, "output": 10.0, "cache_write": 2.5, "cache_read": 0.1}
    return {
        "models": {
            "sonnet": {
                "provider": "foundry",
                "deployment": "claude-sonnet-5-5",
                "provisioned": True,
                "price_per_mtok": prices,
            },
            "haiku": {
                "provider": "foundry",
                "deployment": "claude-haiku-5-5",
                "provisioned": False,
                "price_per_mtok": prices,
            },
        },
        "roles": {
            "router": {"model": "haiku", "fallback": "sonnet", "effort": "low", "max_tokens": 1024}
            | role_overrides,
        },
    }


class TestCommittedConfig:
    def test_every_planned_role_is_configured(self, registry: ModelRegistry) -> None:
        assert set(registry.roles()) == {
            "router",
            "extractor",
            "conversation",
            "decider",
            "critic",
            "explainer",
        }

    def test_haiku_roles_fall_back_to_sonnet_until_provisioned(
        self, registry: ModelRegistry
    ) -> None:
        router = registry.resolve("router")

        assert router.configured_model == "haiku"
        assert router.model.name == "sonnet"
        assert router.fallback_used
        assert router.call.deployment == "claude-sonnet-5-5"

    def test_sonnet_roles_use_their_own_model(self, registry: ModelRegistry) -> None:
        decider = registry.resolve("decider")

        assert not decider.fallback_used
        assert (decider.call.effort, decider.call.max_tokens) == ("medium", 8192)
        assert decider.model.prices == Prices(2.00, 10.00, 2.50, 0.10)

    def test_unknown_role(self, registry: ModelRegistry) -> None:
        with pytest.raises(KeyError, match="planner"):
            registry.resolve("planner")


class TestValidation:
    def test_provisioning_haiku_switches_the_role_over(self) -> None:
        data = config()
        data["models"]["haiku"]["provisioned"] = True

        router = ModelRegistry.from_mapping(data).resolve("router")

        assert router.model.name == "haiku" and not router.fallback_used

    def test_unprovisioned_model_without_a_fallback_is_a_config_error(self) -> None:
        data = config()
        del data["roles"]["router"]["fallback"]

        with pytest.raises(ConfigurationError, match="router"):
            ModelRegistry.from_mapping(data)

    def test_fallback_must_itself_be_provisioned(self) -> None:
        data = config(fallback="haiku")

        with pytest.raises(ConfigurationError, match="fallback"):
            ModelRegistry.from_mapping(data)

    @pytest.mark.parametrize(
        ("override", "message"),
        [
            ({"effort": "extreme"}, "effort"),
            ({"max_tokens": 0}, "max_tokens"),
            ({"model": "opus"}, "opus"),
        ],
    )
    def test_bad_role_settings(self, override: dict[str, Any], message: str) -> None:
        with pytest.raises(ConfigurationError, match=message):
            ModelRegistry.from_mapping(config(**override))
