"""The MCP server calls no model, so it starts with the default provider and no Foundry key.

``KESTREL_LLM_PROVIDER=foundry`` is the default. The server's container is built without a
model: ``factory.build_model_provider`` (the one place the Foundry key is read) is never
called, so the server neither needs nor holds the key.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel import factory
from kestrel.config import Settings
from kestrel.errors import ConfigurationError
from kestrel.factory import build_container, build_token_issuer
from kestrel.mcp_server.auth import READ_ROLE
from kestrel.mcp_server.tools import TOOL_NAMES

from .conftest import ENVIRON, ROOT, free_port
from .test_server_process import start, tools_list, wait_for

FOUNDRY_NO_KEY = {
    "KESTREL_LLM_PROVIDER": "foundry",
    "ANTHROPIC_FOUNDRY_API_KEY": "",
    "ANTHROPIC_FOUNDRY_RESOURCE": "",
}
OFFLINE_FOUNDRY = {
    "KESTREL_LLM_PROVIDER": "foundry",
    "KESTREL_RECORDS": "memory",
    "KESTREL_VECTOR_STORE": "memory",
    "KESTREL_RETRIEVAL_MODELS": "fake",
}


def foundry_settings(tmp_path: Path) -> Settings:
    return Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE_FOUNDRY}, ROOT)


def test_a_container_without_a_model_never_builds_a_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("build_model_provider must not be called")

    monkeypatch.setattr(factory, "build_model_provider", refuse)

    with build_container(foundry_settings(tmp_path), environ={}, with_model=False) as c:
        assert len(c.directory.all()) == 20
        with pytest.raises(ConfigurationError, match="without a model"):
            c.model_provider.complete(None, None)  # type: ignore[arg-type]


def test_with_a_model_the_foundry_key_is_still_required(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="ANTHROPIC_FOUNDRY_API_KEY"):
        build_container(foundry_settings(tmp_path), environ={})


def test_a_fake_responder_needs_a_model(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE_FOUNDRY, "KESTREL_LLM_PROVIDER": "fake"},
        ROOT,
    )
    with pytest.raises(ConfigurationError, match="responder"):
        build_container(settings, environ={}, with_model=False, fake_responder=lambda p: "")


def test_the_server_starts_with_the_foundry_provider_and_no_key(tmp_path: Path) -> None:
    port = free_port()
    process = start(tmp_path, "--port", str(port), "--demo-data", **FOUNDRY_NO_KEY)
    try:
        wait_for(port, process)
        token = build_token_issuer(ENVIRON)(subject="ci", roles=[READ_ROLE])
        assert set(tools_list(port, token)) == set(TOOL_NAMES)
    finally:
        process.terminate()
        output = process.communicate(timeout=20)[0]

    assert "ANTHROPIC_FOUNDRY" not in output
    assert "Kestrel MCP server stopped" in output
