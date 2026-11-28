"""The container image and compose file keep the lab's safety rules.

The MCP server listens on 127.0.0.1 only and the app calls it only there (ADR 0002), so
the app container joins the MCP container's network namespace instead of opening a
network between them. Only the Streamlit port is published, and only on the host's
loopback. The Foundry key reaches the app container and never the MCP container.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
SERVICES: dict[str, dict[str, Any]] = COMPOSE["services"]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def final_stage() -> str:
    return re.split(r"(?m)^FROM ", DOCKERFILE)[-1]


def test_only_the_ui_is_published_and_only_on_the_hosts_loopback() -> None:
    assert {name: s.get("ports", []) for name, s in SERVICES.items()} == {
        "mcp": ["127.0.0.1:8501:8501"],  # the app's port: the app shares this namespace
        "app": [],
    }
    assert SERVICES["app"]["network_mode"] == "service:mcp"


def test_the_foundry_key_reaches_the_app_and_never_the_mcp_server() -> None:
    mcp, app = SERVICES["mcp"], SERVICES["app"]

    assert not [k for k in mcp.get("environment", {}) if k.startswith("ANTHROPIC_")]
    assert {"ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE"} <= set(app["environment"])
    for service in (mcp, app):  # .env is read for interpolation only, never passed whole
        assert ".env" not in [Path(f).name for f in service.get("env_file", [])]


def test_the_app_waits_for_a_healthy_mcp_server_and_checks_its_configuration() -> None:
    app = SERVICES["app"]

    assert app["depends_on"] == {"mcp": {"condition": "service_healthy"}}
    assert "python -m kestrel.check &&" in " ".join(app["command"])
    assert all("healthcheck" in s for s in SERVICES.values())


@pytest.mark.parametrize("name", ["mcp", "app"])
def test_each_container_is_locked_down(name: str) -> None:
    service = SERVICES[name]

    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["volumes"] == ["kestrel-data:/data"]


def test_the_image_runs_as_a_non_root_user_with_the_models_inside_and_offline() -> None:
    stage = final_stage()
    users = re.findall(r"(?m)^USER (\S+)", stage)

    assert users and users[-1] not in ("root", "0")
    assert "HF_HUB_OFFLINE=1" in stage
    assert "KESTREL_DOTENV=/dev/null" in stage  # no .env inside the image
    assert "uv sync --frozen --no-dev" in DOCKERFILE


def test_the_build_context_leaves_out_secrets_and_local_state() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()

    assert {".env", ".data", ".git", ".venv"} <= set(ignored)


def load_fetch_models() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fetch_models", ROOT / "scripts/fetch_models.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_image_fetches_each_model_at_its_pinned_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = load_fetch_models()
    fetched: list[tuple[str, str]] = []

    def download(*, repo_id: str, revision: str, allow_patterns: list[str]) -> None:
        assert "model.safetensors" in allow_patterns and "*.onnx" not in allow_patterns
        fetched.append((repo_id, revision))

    monkeypatch.setattr(module, "snapshot_download", download)

    assert module.main() == 0
    assert fetched == [
        ("sentence-transformers/all-MiniLM-L6-v2", "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"),
        ("cross-encoder/ms-marco-MiniLM-L-6-v2", "233902d25c440f23af6f7d6e94d2946bac0bee0a"),
    ]
