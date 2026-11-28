"""``scripts/submission/build_pdf.py``: the parts that don't need a browser."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pdf() -> ModuleType:
    path = ROOT / "scripts" / "submission" / "build_pdf.py"
    spec = importlib.util.spec_from_file_location("build_pdf", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_run(root: Path, name: str) -> Path:
    run = root / "runs" / name
    run.mkdir(parents=True)
    (run / "result.json").write_text(json.dumps({"mode": name.rsplit("-", 1)[1]}))
    return run


def test_the_newest_live_run_is_chosen_and_offline_runs_are_not(
    pdf: ModuleType, tmp_path: Path
) -> None:
    write_run(tmp_path, "20261128T100000Z-live")
    newest = write_run(tmp_path, "20261128T120000Z-live")
    write_run(tmp_path, "20261128T130000Z-offline")

    assert pdf.find_run(tmp_path) == newest


def test_without_a_live_run_there_is_nothing_to_show(pdf: ModuleType, tmp_path: Path) -> None:
    write_run(tmp_path, "20261128T130000Z-offline")

    assert pdf.find_run(tmp_path) is None


def test_a_transcript_labels_each_step_and_escapes_what_the_model_wrote(
    pdf: ModuleType,
) -> None:
    steps = [
        {
            "kind": "tool",
            "thought": "Check <b>it</b>.",
            "action": "check_request_eligibility",
            "arguments": {"item": "MON-27"},
            "observation": "approve",
            "by": "agent",
        },
        {
            "kind": "tool",
            "thought": "",
            "action": "flag_for_human_review",
            "arguments": {},
            "observation": "Flagged.",
            "by": "code",
        },
    ]

    html = pdf.transcript(steps)

    assert "Thought" in html and "Action" in html and "Observation" in html
    assert "&lt;b&gt;it&lt;/b&gt;" in html and "<b>it</b>" not in html
    assert 'check_request_eligibility(item="MON-27")' in html
    assert "called by code" in html


def test_the_brief_excerpt_keeps_its_rules_table(pdf: ModuleType) -> None:
    html = pdf.brief_html("## 3. Policy rules", "## 4. Decision flow")

    assert "<table>" in html and "R15" in html and "Decision flow" not in html


def test_the_rubric_covers_every_criterion_for_100_points(pdf: ModuleType) -> None:
    assert len(pdf.RUBRIC) == 9
    assert sum(points for _, _, points in pdf.RUBRIC) == 100
