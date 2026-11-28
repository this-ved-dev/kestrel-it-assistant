"""``scripts/answerability_eval.py``: offline by default; a paid run needs explicit consent."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def run(
    tmp_path: Path,
    *args: str,
    as_of: str | None = "2026-11-27",
    phoenix: str = "http://127.0.0.1:9",
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "KESTREL_DATA_DIR": str(tmp_path),
        "KESTREL_RETRIEVAL_MODELS": "fake",  # no model download in unit tests
    }
    if as_of is not None:
        env["KESTREL_AS_OF"] = as_of  # evaluation runs pin the clock (ADR 0013)
    env["KESTREL_PHOENIX_URL"] = phoenix
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "answerability_eval.py"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        check=False,
    )


def test_the_offline_run_reports_wrong_answers_and_wrong_refusals(tmp_path: Path) -> None:
    out = tmp_path / "result.json"

    result = run(tmp_path, "--fake-mode", "eager", "--limit", "10", "--out", str(out), "--no-trace")

    assert result.returncode == 0, result.stderr
    assert "Wrong answers" in result.stdout and "Wrong refusals" in result.stdout
    saved = json.loads(out.read_text())
    assert saved["provider"] == "fake" and saved["fake_mode"] == "eager"
    assert saved["summary"]["total"] == 10


def test_foundry_without_consent_prints_an_estimate_and_calls_nothing(tmp_path: Path) -> None:
    """No credentials are set, so any attempt to build a Foundry client would fail loudly."""
    result = run(tmp_path, "--provider", "foundry", "--limit", "5")

    assert result.returncode == 2, result.stderr
    assert "Estimated cost" in result.stdout
    assert "--confirm-paid" in result.stdout


@pytest.mark.parametrize(("as_of", "message"), [(None, "unset"), ("2026-12-01", "2026-12-01")])
@pytest.mark.parametrize("provider", ["fake", "foundry"])
def test_an_unpinned_clock_fails_before_anything_runs(
    tmp_path: Path, provider: str, as_of: str | None, message: str
) -> None:
    result = run(tmp_path, "--provider", provider, "--limit", "3", as_of=as_of)

    assert result.returncode == 1
    assert "KESTREL_AS_OF" in result.stderr and message in result.stderr
    assert "Estimated cost" not in result.stdout and "Questions:" not in result.stdout
    assert not (tmp_path / "eval").exists()


def test_tracing_is_on_by_default_and_a_down_phoenix_only_warns(tmp_path: Path) -> None:
    """Port 9 (discard) is closed locally, so Phoenix is unreachable; the run still completes."""
    out = tmp_path / "result.json"

    result = run(tmp_path, "--limit", "3", "--out", str(out), phoenix="http://127.0.0.1:9")

    assert result.returncode == 0, result.stderr
    assert "Phoenix is not reachable" in result.stdout
    saved = json.loads(out.read_text())
    assert saved["tracing"] == {
        "phoenix": None,
        "project": "kestrel-eval",
        "run_id": saved["run_id"],
    }
    assert saved["run_id"].startswith("answerability-fake-")
