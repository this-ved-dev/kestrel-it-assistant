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
            "intake",
            "conversation",
            "decider",
            "critic",
            "explainer",
        }

    @pytest.mark.parametrize("role", ["router", "extractor", "intake"])
    def test_router_and_extractor_use_haiku_4_5_with_no_effort(
        self, registry: ModelRegistry, role: str
    ) -> None:
        """The owner provisioned Haiku 4.5 on 2026-11-27 (ADR 0014). It rejects ``effort``."""
        settings = registry.resolve(role)

        assert settings.configured_model == "haiku45"
        assert not settings.fallback_used
        assert settings.call.deployment == "claude-haiku-4-5"
        assert settings.call.effort is None
        assert settings.model.prices == Prices(1.00, 5.00, 1.25, 0.10)
        assert settings.model.supports_effort is False
        assert settings.model.cache_min_tokens == 4096

    def test_haiku_5_5_stays_a_placeholder(self, registry: ModelRegistry) -> None:
        haiku55 = registry.model("haiku")

        assert (haiku55.deployment, haiku55.provisioned) == ("claude-haiku-5-5", False)
        assert haiku55.supports_effort and haiku55.cache_min_tokens == 512

    def test_sonnet_keeps_explicit_effort(self, registry: ModelRegistry) -> None:
        sonnet = registry.model("sonnet")

        assert sonnet.supports_effort and sonnet.cache_min_tokens == 512
        assert registry.resolve("conversation").call.effort == "low"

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


class TestEffortSupport:
    def test_a_model_without_effort_gets_none_whatever_the_role_says(self) -> None:
        data = config()
        data["models"]["haiku"] |= {"provisioned": True, "supports_effort": False}

        assert ModelRegistry.from_mapping(data).resolve("router").call.effort is None

    def test_the_fallback_keeps_its_effort(self) -> None:
        data = config()
        data["models"]["haiku"]["supports_effort"] = False  # still unprovisioned

        router = ModelRegistry.from_mapping(data).resolve("router")
        assert router.fallback_used and router.call.effort == "low"

    def test_defaults_are_effort_supported_and_a_512_token_cache_minimum(self) -> None:
        spec = ModelRegistry.from_mapping(config()).model("sonnet")

        assert spec.supports_effort and spec.cache_min_tokens == 512

    @pytest.mark.parametrize(
        ("field", "value"), [("supports_effort", "no"), ("cache_min_tokens", 0)]
    )
    def test_bad_model_capabilities(self, field: str, value: object) -> None:
        data = config()
        data["models"]["sonnet"][field] = value

        with pytest.raises(ConfigurationError, match=f"sonnet.*{field}"):
            ModelRegistry.from_mapping(data)
