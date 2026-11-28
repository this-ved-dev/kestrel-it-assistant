"""``scripts/answerability_eval.py``: offline by default; a paid run needs explicit consent."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "KESTREL_DATA_DIR": str(tmp_path),
        "KESTREL_RETRIEVAL_MODELS": "fake",  # no model download in unit tests
    }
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

    result = run(tmp_path, "--fake-mode", "eager", "--limit", "10", "--out", str(out))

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
