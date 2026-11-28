"""Runtime settings from ``KESTREL_*`` environment variables (pattern from Week 6's config).

Settings choose adapters and paths. They never hold credentials: the Foundry key and
resource are read only in :func:`kestrel.factory.build_model_provider`. YAML files under
``config/`` hold the model registry and retrieval profiles; settings only point at them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from kestrel.errors import ConfigurationError

ENVIRONMENTS = ("local", "test", "eval")
LLM_PROVIDERS = ("foundry", "fake", "replay", "record")
RECORDS = ("sqlite", "memory")
VECTOR_STORES = ("chroma", "memory")
RETRIEVAL_MODELS = ("local", "fake")
DEFAULT_PHOENIX_URL = "http://127.0.0.1:6006"


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings.

    Attributes:
        root: Repository root; policy, prompts, config and seed data are found from it.
        env: ``local``, ``test`` or ``eval``, stamped on every span.
        llm_provider: ``foundry`` (real, paid), ``fake`` (scripted, offline, free),
            ``replay`` (recorded responses, offline, free) or ``record`` (Foundry, paid, for
            calls not yet recorded; ADR 0031).
        records: Systems of record: ``sqlite`` (the app) or ``memory`` (tests).
        vector_store: ``chroma`` (persistent, under ``data_dir``) or ``memory``.
        retrieval_models: ``local`` (sentence-transformers and cross-encoder) or ``fake``.
        as_of: Fixed "today" for demos and evaluation, or None for the system clock.
        data_dir: Where every piece of local state lives (``.data/``, gitignored).
        phoenix_url: Phoenix UI and OTLP/HTTP endpoint.
        cassette_dir: Where recorded model responses live (``tests/cassettes``).
    """

    root: Path
    env: str
    llm_provider: str
    records: str
    vector_store: str
    retrieval_models: str
    as_of: date | None
    data_dir: Path
    phoenix_url: str
    cassette_dir: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str], root: Path) -> Settings:
        """Read and validate settings.

        Raises:
            ConfigurationError: Naming the variable whose value is invalid.
        """
        as_of = environ.get("KESTREL_AS_OF")
        try:
            day = date.fromisoformat(as_of) if as_of else None
        except ValueError as exc:
            raise ConfigurationError("KESTREL_AS_OF must be a YYYY-MM-DD date") from exc
        return cls(
            root=root,
            env=_choice(environ, "KESTREL_ENV", ENVIRONMENTS),
            llm_provider=_choice(environ, "KESTREL_LLM_PROVIDER", LLM_PROVIDERS),
            records=_choice(environ, "KESTREL_RECORDS", RECORDS),
            vector_store=_choice(environ, "KESTREL_VECTOR_STORE", VECTOR_STORES),
            retrieval_models=_choice(environ, "KESTREL_RETRIEVAL_MODELS", RETRIEVAL_MODELS),
            as_of=day,
            data_dir=Path(environ.get("KESTREL_DATA_DIR") or root / ".data"),
            phoenix_url=environ.get("KESTREL_PHOENIX_URL") or DEFAULT_PHOENIX_URL,
            cassette_dir=Path(environ.get("KESTREL_CASSETTE_DIR") or root / "tests" / "cassettes"),
        )

    @property
    def policy_dir(self) -> Path:
        """Policy Markdown and ``entitlements.yaml``."""
        return self.root / "policy"

    @property
    def prompts_dir(self) -> Path:
        """Versioned prompt templates."""
        return self.root / "prompts"

    @property
    def seed_dir(self) -> Path:
        """The synthetic HR and asset dataset."""
        return self.root / "data" / "seed"

    @property
    def models_config(self) -> Path:
        """The model registry (ADR 0007)."""
        return self.root / "config" / "models.yaml"

    @property
    def app_config(self) -> Path:
        """Router thresholds and gate limits and flags."""
        return self.root / "config" / "app.yaml"

    @property
    def retrieval_config(self) -> Path:
        """Retrieval profiles and model names (ADR 0010)."""
        return self.root / "config" / "retrieval_profiles.yaml"

    @property
    def database_path(self) -> Path:
        """The SQLite systems of record."""
        return self.data_dir / "kestrel.db"

    @property
    def checkpoints_path(self) -> Path:
        """LangGraph's SQLite checkpoints (decision runs paused for review live here)."""
        return self.data_dir / "checkpoints.db"

    @property
    def chroma_dir(self) -> Path:
        """The persistent Chroma index."""
        return self.data_dir / "chroma"


def _choice(environ: Mapping[str, str], name: str, allowed: tuple[str, ...]) -> str:
    value = environ.get(name) or allowed[0]
    if value not in allowed:
        raise ConfigurationError(f"{name} must be one of {', '.join(allowed)}")
    return value
