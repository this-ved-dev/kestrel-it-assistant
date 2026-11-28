"""``scripts/reindex.py``: sync the policy index incrementally and say what changed."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin",
        "KESTREL_DATA_DIR": str(tmp_path),
        "KESTREL_RETRIEVAL_MODELS": "fake",  # no model download in unit tests
    }
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "reindex.py")],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        check=False,
    )


def test_first_run_indexes_everything_and_a_second_run_changes_nothing(tmp_path: Path) -> None:
    first = run(tmp_path)
    second = run(tmp_path)

    assert first.returncode == 0, first.stderr
    assert "added 57" in first.stdout  # 49 sections, 7 revision histories, EQ-2.1 windowed
    assert "quarantined: none" in first.stdout
    assert second.returncode == 0, second.stderr
    assert "added 0, updated 0, removed 0, unchanged 57" in second.stdout
    assert (tmp_path / "chroma").is_dir()
