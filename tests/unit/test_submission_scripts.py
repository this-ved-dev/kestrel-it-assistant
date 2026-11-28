"""The submission scripts: the one-tool MCP check, the paid run's guard, and the PDF builder."""

from __future__ import annotations

import importlib.util
import subprocess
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


def test_the_paid_run_sends_nothing_without_confirmation() -> None:
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / "run_four_requests.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2
    assert "No calls made" in done.stdout
    for case in ("G-0062", "G-0109", "G-0153", "G-0074", "G-0219"):
        assert case in done.stdout


def test_long_terminal_output_is_cut_with_a_visible_marker() -> None:
    build = load("build_pdf")
    text = "\n".join(f"line {n}" for n in range(200))
    clipped = build.clip(text, max_lines=30)
    assert len(clipped.splitlines()) == 30
    assert "lines cut here for length" in clipped
    assert clipped.splitlines()[0] == "line 0" and clipped.splitlines()[-1] == "line 199"
    assert build.clip("short", max_lines=30) == "short"


def test_long_observations_are_cut_and_say_so() -> None:
    build = load("build_pdf")
    shown = build.pretty_obs('{"a": "' + "x" * 2000 + '"}', limit=100)
    assert "more characters, cut for length" in shown
    assert build.pretty_obs("not json") == "not json"


def _call(role: str, **fields: Any) -> dict[str, Any]:
    base = {
        "role": role,
        "template_id": "react.v2" if role == "decider" else "react_critic.v1",
        "thinking": [],
        "text": "",
        "tool_calls": [],
        "observations": [],
        "input_tokens": 1,
        "output_tokens": 1,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.001,
    }
    return {**base, **fields}


def test_a_transcript_shows_thought_action_observation_and_reflection() -> None:
    build = load("build_pdf")
    result = {
        "cost_usd": 0.003,
        "calls": [
            _call(
                "decider",
                text="Thought: check the engine first.",
                tool_calls=[{"id": "t1", "name": "check_policy", "input": {}}],
            ),
            _call(
                "decider",
                tool_calls=[{"id": "t2", "name": "propose_decision", "input": {"outcome": "deny"}}],
                observations=[
                    {"tool_use_id": "t1", "content": '{"outcome": "deny"}', "is_error": False}
                ],
            ),
            _call("critic", text='{"verdict": "accept", "problems": [], "feedback": "Sound."}'),
        ],
    }
    page = build.react_transcript(result)
    assert "<b>Thought</b> check the engine first." in page  # the label isn't doubled
    assert "<b>Action</b> <code>check_policy</code>" in page
    assert "<b>Observation</b> (check_policy)" in page
    assert "the model wrote no text this turn" in page  # step 2 had no thought
    assert "verdict <b>accept</b>" in page and "Sound." in page


def test_snippets_quote_real_line_numbers() -> None:
    build = load("build_pdf")
    start, end = build.symbol_lines(SCRIPTS / "one_tool_check.py", "build_one_tool_server")
    lines = (SCRIPTS / "one_tool_check.py").read_text().splitlines()
    assert lines[start - 1].startswith("def build_one_tool_server")
    assert end > start


def test_an_output_path_outside_the_repo_is_shown_whole(tmp_path: Path) -> None:
    build = load("build_pdf")
    outside = tmp_path / "out.pdf"
    assert build.shown(outside) == str(outside)
    assert build.shown(ROOT / ".data" / "x.pdf") == ".data/x.pdf"


def test_the_server_section_shows_the_one_tool_check_not_the_inspector(monkeypatch: Any) -> None:
    build = load("build_pdf")
    ran: list[str] = []

    def fake_sh(cmd: str, **_: Any) -> tuple[int, str]:
        ran.append(cmd)
        return 0, "3/3 checks passed"

    monkeypatch.setattr(build, "sh", fake_sh)
    shots = build.Shots()
    page = build.section_server(shots)
    assert ran == ["uv run python scripts/submission/one_tool_check.py"]
    assert [title for _, title, _ in shots.terminals] == ran
    assert "inspector" not in page.lower()
