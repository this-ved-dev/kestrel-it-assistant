"""``scripts/inspector_check.py``: the MCP Inspector CLI checks CI runs (brief section 4.4).

These test the plan and the command lines without Node. CI's ``mcp inspector`` job runs the
script itself against a real server.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.mcp_server.demo import DemoIds
from kestrel.mcp_server.tools import TOOL_NAMES, WRITE_TOOLS

ROOT = Path(__file__).resolve().parents[2]
DEMO = DemoIds("conv-a", "conv-b", "REQ-000001", "REQ-000002")


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "inspector_check", ROOT / "scripts" / "inspector_check.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["inspector_check"] = module
    spec.loader.exec_module(module)
    return module


def test_every_tool_is_called_successfully_once(check: ModuleType) -> None:
    successes = [c.tool for c in check.plan(DEMO) if c.expect == "ok"]

    assert sorted(successes) == sorted(TOOL_NAMES)


def test_each_call_has_only_the_role_it_needs(check: ModuleType) -> None:
    for call in check.plan(DEMO):
        if call.expect == "ok":
            needed = WRITE_ROLE if call.tool in WRITE_TOOLS else READ_ROLE
            assert call.roles == (needed,), call.name


def test_a_missing_role_is_checked_both_ways(check: ModuleType) -> None:
    refused = [c for c in check.plan(DEMO) if c.expect == "forbidden"]

    assert {c.tool in WRITE_TOOLS for c in refused} == {True, False}
    for call in refused:
        needed = WRITE_ROLE if call.tool in WRITE_TOOLS else READ_ROLE
        assert needed not in call.roles


def test_writes_run_in_an_order_that_can_succeed(check: ModuleType) -> None:
    order = [c.tool for c in check.plan(DEMO) if c.expect == "ok"]

    assert order.index("mark_checking_policy") < order.index("record_decision")
    assert order.index("create_equipment_request") < order.index("mark_checking_policy")


def test_the_brief_s_auth_rejections_are_all_checked(check: ModuleType) -> None:
    names = {r.name for r in check.rejections()}

    assert {"no_token", "wrong_audience", "expired", "wrong_issuer", "malformed"} <= names


def test_the_command_is_pinned_non_interactive_and_never_a_shell_string(
    check: ModuleType,
) -> None:
    argv = check.inspector_command(
        "http://127.0.0.1:1/mcp",
        method="tools/call",
        token="T",
        tool="get_my_profile",
        arguments={"conversation_id": "conv-a"},
    )

    assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
    assert "@modelcontextprotocol/inspector@2.17.0" in argv
    assert argv[argv.index("--transport") + 1] == "http"
    assert argv[argv.index("--format") + 1] == "json"
    assert "--stored-auth-only" in argv
    assert argv[argv.index("--header") + 1] == "Authorization: Bearer T"
    assert argv[argv.index("--tool-args-json") + 1] == '{"conversation_id": "conv-a"}'


def test_no_token_sends_no_authorization_header(check: ModuleType) -> None:
    argv = check.inspector_command("http://127.0.0.1:1/mcp", method="tools/list", token=None)

    assert "--header" not in argv


def test_inspector_state_stays_out_of_the_home_directory(check: ModuleType, tmp_path: Path) -> None:
    env = check.inspector_env({"PATH": "/usr/bin", "HOME": "/home/x"}, tmp_path)

    assert env["MCP_CATALOG_PATH"].startswith(str(tmp_path))
    assert env["MCP_CLIENT_CONFIG_PATH"].startswith(str(tmp_path))
    assert env["PATH"] == "/usr/bin"


def test_the_servers_demo_line_gives_the_ids(check: ModuleType) -> None:
    line = "demo data: conversations conv-a, conv-b; requests REQ-000001, REQ-000002"

    assert check.parse_demo(line) == DEMO


def test_the_server_never_touches_real_data_or_keys(
    check: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KESTREL_RECORDS", "sqlite")
    monkeypatch.setenv("KESTREL_VECTOR_STORE", "chroma")
    monkeypatch.setenv("KESTREL_DATA_DIR", str(ROOT / ".data"))
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "x")

    env = check._server_env("k", tmp_path)

    assert env["KESTREL_DATA_DIR"] == str(tmp_path)
    assert env["KESTREL_RECORDS"] == "memory"
    assert env["KESTREL_VECTOR_STORE"] == "memory"
    assert env["KESTREL_LLM_PROVIDER"] == "fake"
    assert env["KESTREL_DOTENV"] == os.devnull
    assert "ANTHROPIC_FOUNDRY_API_KEY" not in env
