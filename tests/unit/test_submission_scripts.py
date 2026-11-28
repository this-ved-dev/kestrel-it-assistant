"""The submission's one-tool check: a minimal MCP server and client, end to end."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "submission"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"submission_{name}", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_one_tool_server_lists_one_tool_and_answers_over_streamable_http(capsys: Any) -> None:
    assert load("one_tool_check").main() == 0
    out = capsys.readouterr().out
    assert "3/3 checks passed" in out
    assert "[PASS] tools/list returns exactly one tool" in out
