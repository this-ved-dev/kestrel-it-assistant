"""Runtime settings come from KESTREL_* variables, are validated, and never hold credentials."""

from datetime import date
from pathlib import Path

import pytest

from kestrel.config import Settings
from kestrel.errors import ConfigurationError

ROOT = Path("/repo")


def test_defaults_run_the_real_local_stack() -> None:
    s = Settings.from_env({}, ROOT)

    assert (s.env, s.llm_provider, s.records, s.vector_store, s.retrieval_models) == (
        "local",
        "foundry",
        "sqlite",
        "chroma",
        "local",
    )
    assert s.as_of is None
    assert not hasattr(s, "phoenix_url")  # ADR 0037: no Phoenix


def test_all_local_data_lives_under_the_data_directory() -> None:
    s = Settings.from_env({}, ROOT)

    assert s.data_dir == ROOT / ".data"
    assert s.database_path == ROOT / ".data" / "kestrel.db"
    assert s.traces_path == ROOT / ".data" / "traces.db"
    assert s.chroma_dir == ROOT / ".data" / "chroma"


def test_repository_paths() -> None:
    s = Settings.from_env({}, ROOT)

    assert (s.policy_dir, s.prompts_dir, s.seed_dir) == (
        ROOT / "policy",
        ROOT / "prompts",
        ROOT / "data" / "seed",
    )
    assert s.models_config == ROOT / "config" / "models.yaml"
    assert s.retrieval_config == ROOT / "config" / "retrieval_profiles.yaml"


def test_every_variable_is_read() -> None:
    s = Settings.from_env(
        {
            "KESTREL_ENV": "eval",
            "KESTREL_LLM_PROVIDER": "fake",
            "KESTREL_RECORDS": "memory",
            "KESTREL_VECTOR_STORE": "memory",
            "KESTREL_RETRIEVAL_MODELS": "fake",
            "KESTREL_AS_OF": "2026-11-27",
            "KESTREL_DATA_DIR": "/tmp/k",
        },
        ROOT,
    )

    assert (s.env, s.llm_provider, s.records, s.vector_store, s.retrieval_models) == (
        "eval",
        "fake",
        "memory",
        "memory",
        "fake",
    )
    assert s.as_of == date(2026, 11, 27)
    assert s.data_dir == Path("/tmp/k")
    assert s.traces_path == Path("/tmp/k/traces.db")


@pytest.mark.parametrize("provider", ["replay", "record"])
def test_recorded_response_providers_are_gone(provider: str) -> None:
    """ADR 0035: the demo runs live, CI on the fake model; cassettes were removed."""
    with pytest.raises(ConfigurationError, match="KESTREL_LLM_PROVIDER"):
        Settings.from_env({"KESTREL_LLM_PROVIDER": provider}, ROOT)


@pytest.mark.parametrize(
    "name",
    [
        "KESTREL_ENV",
        "KESTREL_LLM_PROVIDER",
        "KESTREL_RECORDS",
        "KESTREL_VECTOR_STORE",
        "KESTREL_RETRIEVAL_MODELS",
        "KESTREL_AS_OF",
    ],
)
def test_invalid_values_name_the_variable(name: str) -> None:
    with pytest.raises(ConfigurationError, match=name):
        Settings.from_env({name: "nonsense"}, ROOT)


def test_settings_never_hold_credentials() -> None:
    """The Foundry key and resource are read only where the model client is built."""
    env = {"ANTHROPIC_FOUNDRY_API_KEY": "sk-not-a-real-key", "ANTHROPIC_FOUNDRY_RESOURCE": "res-x"}

    s = Settings.from_env(env, ROOT)

    assert "sk-not-a-real-key" not in repr(s) and "res-x" not in repr(s)
    assert not [f for f in vars(s) if any(w in f for w in ("key", "secret", "token", "resource"))]
