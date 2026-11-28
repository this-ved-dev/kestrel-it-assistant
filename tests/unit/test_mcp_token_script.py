"""``scripts/mcp_token.py`` mints a local token for the CI checks and manual tests."""

from __future__ import annotations

import asyncio
import base64
import subprocess
import sys
from pathlib import Path

from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE, JwtTokenVerifier

ROOT = Path(__file__).resolve().parents[2]
RAW = bytes(range(32))
KEY = base64.urlsafe_b64encode(RAW).decode().rstrip("=")


def run(*args: str, key: str | None = KEY) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "KESTREL_DOTENV": "/nonexistent"}
    if key is not None:
        env["KESTREL_MCP_SIGNING_KEY"] = key
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "mcp_token.py"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        check=False,
    )


def verify(token: str):  # type: ignore[no-untyped-def]
    return asyncio.run(JwtTokenVerifier(RAW).verify_token(token))


def test_prints_only_a_token_with_the_requested_roles() -> None:
    result = run("--role", READ_ROLE, "--role", WRITE_ROLE)

    assert result.returncode == 0, result.stderr
    token = result.stdout.strip()
    assert "\n" not in token
    access = verify(token)
    assert access is not None and access.scopes == [READ_ROLE, WRITE_ROLE]


def test_negative_test_tokens_are_refused() -> None:
    expired = run("--role", READ_ROLE, "--expired").stdout.strip()
    other = run("--role", READ_ROLE, "--audience", "someone-else").stdout.strip()

    assert verify(expired) is None
    assert verify(other) is None


def test_a_missing_key_is_named_and_points_at_the_setup_step() -> None:
    result = run("--role", READ_ROLE, key=None)

    assert result.returncode == 1
    assert "KESTREL_MCP_SIGNING_KEY" in result.stderr
    assert "scripts/keys.py" in result.stderr


def test_an_unknown_role_is_refused() -> None:
    result = run("--role", "Admin")

    assert result.returncode != 0
    assert "Admin" in result.stderr


def test_a_token_for_one_run_names_its_employee_and_request() -> None:
    """The server refuses a token that names no run, so a usable token must name one."""
    result = run("--role", READ_ROLE, "--employee", "KES-1001", "--request", "REQ-000001")

    access = verify(result.stdout.strip())
    assert access is not None
    assert (access.claims["employee"], access.claims["request"]) == ("KES-1001", "REQ-000001")
