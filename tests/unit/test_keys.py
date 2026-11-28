"""Local signing key generation (brief section 10): the setup step writes it into ``.env``.

The key is appended to ``.env`` only when it's missing or blank. Nothing else in the file is
touched, the file stays private to the owner, and the key itself is never printed.
"""

from __future__ import annotations

import base64
import stat
from pathlib import Path

from kestrel.keys import KEY_VARIABLE, ensure_signing_key


def key_in(path: Path) -> str:
    lines = [ln for ln in path.read_text().splitlines() if ln.startswith(f"{KEY_VARIABLE}=")]
    assert len(lines) == 1
    return lines[0].split("=", 1)[1]


def test_appends_a_key_and_leaves_every_other_line_alone(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_FOUNDRY_API_KEY=secret\nOTHER=1")  # no trailing newline

    assert ensure_signing_key(env) is True

    lines = env.read_text().splitlines()
    assert lines[:2] == ["ANTHROPIC_FOUNDRY_API_KEY=secret", "OTHER=1"]
    assert len(base64.urlsafe_b64decode(key_in(env) + "==")) >= 32


def test_keeps_an_existing_key(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"{KEY_VARIABLE}=already-here\n")

    assert ensure_signing_key(env) is False
    assert env.read_text() == f"{KEY_VARIABLE}=already-here\n"


def test_fills_a_blank_key_in_place(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"A=1\n{KEY_VARIABLE}=\nB=2\n")

    assert ensure_signing_key(env) is True

    lines = env.read_text().splitlines()
    assert lines[0] == "A=1" and lines[2] == "B=2"
    assert lines[1].startswith(f"{KEY_VARIABLE}=") and len(lines[1]) > len(KEY_VARIABLE) + 40


def test_creates_env_from_the_example_when_missing(tmp_path: Path) -> None:
    example = tmp_path / ".env.example"
    example.write_text(f"# Example\nANTHROPIC_FOUNDRY_API_KEY=\n{KEY_VARIABLE}=\n")
    env = tmp_path / ".env"

    assert ensure_signing_key(env, example=example) is True

    assert env.read_text().startswith("# Example\nANTHROPIC_FOUNDRY_API_KEY=\n")
    assert key_in(env)
    assert example.read_text().endswith(f"{KEY_VARIABLE}=\n")  # the example is unchanged


def test_the_file_is_private_to_the_owner(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    env.chmod(0o644)

    ensure_signing_key(env)

    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_each_run_generates_a_different_key(tmp_path: Path) -> None:
    first, second = tmp_path / "a.env", tmp_path / "b.env"
    first.write_text("")
    second.write_text("")

    ensure_signing_key(first)
    ensure_signing_key(second)

    assert key_in(first) != key_in(second)
