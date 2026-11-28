"""The model registry (ADR 0007): logical roles -> models -> Foundry deployments.

Read from ``config/models.yaml``. No deployment name, effort or price is hard-coded
anywhere else. A role whose model isn't provisioned resolves to its fallback, and
:attr:`RoleSettings.fallback_used` says so, so spans can mark the fallback.

A model that doesn't accept ``output_config.effort`` (Haiku 4.5; ADR 0014) is configured
with ``supports_effort: false``. Its calls carry no effort, whatever the role says, and a
role that falls back to a model that does accept it keeps its effort.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings
from kestrel.errors import ConfigurationError

__all__ = ["ConfigurationError", "ModelRegistry", "ModelSpec", "RoleSettings"]

EFFORTS = ("low", "medium", "high", "xhigh", "max")
PROVIDERS = ("foundry",)


@dataclass(frozen=True)
class ModelSpec:
    """One model as configured."""

    name: str
    provider: str
    deployment: str
    provisioned: bool
    prices: Prices
    supports_effort: bool = True
    cache_min_tokens: int = 512


@dataclass(frozen=True)
class RoleSettings:
    """A role resolved to the model it will actually call."""

    role: str
    configured_model: str
    model: ModelSpec
    effort: str
    max_tokens: int

    @property
    def fallback_used(self) -> bool:
        """True when the role's own model isn't provisioned and its fallback is used."""
        return self.model.name != self.configured_model

    @property
    def call(self) -> CallSettings:
        """The per-call settings for the model provider."""
        effort = self.effort if self.model.supports_effort else None
        return CallSettings(self.model.deployment, effort, self.max_tokens)


class ModelRegistry:
    """Resolves roles to models, validating the whole configuration up front."""

    def __init__(self, models: Mapping[str, ModelSpec], roles: Mapping[str, RoleSettings]) -> None:
        self._models = dict(models)
        self._roles = dict(roles)

    @classmethod
    def from_yaml(cls, path: Path) -> ModelRegistry:
        """Load ``config/models.yaml``."""
        return cls.from_mapping(yaml.safe_load(path.read_text(encoding="utf-8")))

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> ModelRegistry:
        """Build from parsed YAML.

        Raises:
            ConfigurationError: Naming the model or role that is wrong.
        """
        models = {name: _model(name, raw) for name, raw in data["models"].items()}
        roles = {name: _role(name, raw, models) for name, raw in data["roles"].items()}
        return cls(models, roles)

    def roles(self) -> list[str]:
        """Configured role names."""
        return sorted(self._roles)

    def resolve(self, role: str) -> RoleSettings:
        """The settings a role calls with.

        Raises:
            KeyError: If the role isn't configured.
        """
        try:
            return self._roles[role]
        except KeyError:
            raise KeyError(f"no model role {role!r} in the configuration") from None

    def model(self, name: str) -> ModelSpec:
        """One configured model (for its prices)."""
        return self._models[name]


def _model(name: str, raw: Mapping[str, Any]) -> ModelSpec:
    if raw.get("provider") not in PROVIDERS:
        raise ConfigurationError(f"model {name}: provider must be one of {PROVIDERS}")
    try:
        prices = Prices(**raw["price_per_mtok"])
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"model {name}: bad price_per_mtok ({exc})") from None
    supports_effort = raw.get("supports_effort", True)
    if not isinstance(supports_effort, bool):
        raise ConfigurationError(f"model {name}: supports_effort must be true or false")
    cache_min = raw.get("cache_min_tokens", 512)
    if not isinstance(cache_min, int) or isinstance(cache_min, bool) or cache_min < 1:
        raise ConfigurationError(f"model {name}: cache_min_tokens must be a positive integer")
    return ModelSpec(
        name,
        raw["provider"],
        raw["deployment"],
        bool(raw["provisioned"]),
        prices,
        supports_effort=supports_effort,
        cache_min_tokens=cache_min,
    )


def _role(name: str, raw: Mapping[str, Any], models: Mapping[str, ModelSpec]) -> RoleSettings:
    configured = raw.get("model")
    if not isinstance(configured, str) or configured not in models:
        raise ConfigurationError(f"role {name}: unknown model {configured!r}")
    if raw.get("effort") not in EFFORTS:
        raise ConfigurationError(f"role {name}: effort must be one of {EFFORTS}")
    max_tokens = raw.get("max_tokens")
    if not isinstance(max_tokens, int) or max_tokens < 1:
        raise ConfigurationError(f"role {name}: max_tokens must be a positive integer")
    model = models[configured]
    if not model.provisioned:
        fallback = raw.get("fallback")
        if fallback is None:
            raise ConfigurationError(
                f"role {name}: model {configured} isn't provisioned and there's no fallback"
            )
        if fallback not in models or not models[fallback].provisioned:
            raise ConfigurationError(f"role {name}: fallback {fallback!r} isn't provisioned")
        model = models[fallback]
    return RoleSettings(name, configured, model, raw["effort"], max_tokens)
