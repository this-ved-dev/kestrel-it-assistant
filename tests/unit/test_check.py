"""``python -m kestrel.check``: every setting, file and credential, before anything starts."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path

import pytest

from kestrel.check import check, main
from kestrel.config import Settings
from kestrel.errors import ConfigurationError

ROOT = Path(__file__).resolve().parents[2]
KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
SIGNING = {"KESTREL_MCP_SIGNING_KEY": KEY}
OFFLINE = {"KESTREL_LLM_PROVIDER": "fake", "KESTREL_RETRIEVAL_MODELS": "fake"}
FOUNDRY = {"ANTHROPIC_FOUNDRY_API_KEY": "sk-not-a-real-key", "ANTHROPIC_FOUNDRY_RESOURCE": "r"}


def settings(tmp_path: Path, root: Path = ROOT, **env: str) -> Settings:
    return Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE, **env}, root)


def copy_of_the_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for part in ("config", "policy", "prompts", "data"):
        shutil.copytree(ROOT / part, root / part)
    return root


def test_the_shipped_configuration_passes_offline_and_writes_nothing(tmp_path: Path) -> None:
    check(settings(tmp_path / "data"), SIGNING)

    assert not (tmp_path / "data").exists()


def test_live_it_needs_the_foundry_credentials(tmp_path: Path) -> None:
    live = settings(tmp_path, KESTREL_LLM_PROVIDER="foundry")

    check(live, {**SIGNING, **FOUNDRY})
    with pytest.raises(ConfigurationError, match="ANTHROPIC_FOUNDRY_API_KEY") as caught:
        check(live, {**SIGNING, "ANTHROPIC_FOUNDRY_RESOURCE": "r"})
    assert "sk-not-a-real-key" not in str(caught.value)


def test_the_signing_key_is_required(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="KESTREL_MCP_SIGNING_KEY"):
        check(settings(tmp_path), {})


@pytest.mark.parametrize(
    ("path", "change", "message"),
    [
        ("prompts/intake.v1.md", None, "intake"),
        ("prompts/agent_critic.v1.md", None, "agent_critic"),
        ("config/app.yaml", "agent: {}\n", "app.yaml"),
        ("config/retrieval_profiles.yaml", "profiles: {}\n", "retrieval_profiles.yaml"),
        ("policy/entitlements.yaml", "[]\n", "entitlements"),
    ],
)
def test_a_missing_or_broken_file_is_named(
    tmp_path: Path, path: str, change: str | None, message: str
) -> None:
    root = copy_of_the_repo(tmp_path)
    target = root / path
    if change is None:
        target.unlink()
    else:
        target.write_text(change)

    with pytest.raises(ConfigurationError, match=message):
        check(settings(tmp_path / "data", root), SIGNING)


def test_main_prints_one_line_and_exits_non_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {
        "KESTREL_DATA_DIR": str(tmp_path),
        **OFFLINE,
        "KESTREL_DOTENV": str(tmp_path / "none"),
    }

    assert main(environ) == 1
    err = capsys.readouterr().err
    assert err.startswith("Kestrel is not configured: ") and "KESTREL_MCP_SIGNING_KEY" in err
    assert main({**environ, **SIGNING}) == 0
