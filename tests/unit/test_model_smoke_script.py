"""``scripts/model_smoke.py``: a paid smoke and caching check for one role's model (ADR 0014).

Without ``--confirm-paid`` it only prints what it would send and what it would cost.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "model_smoke.py"), *args],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},  # no credentials: any real call would fail loudly
        cwd=ROOT,
        check=False,
    )


def test_without_consent_it_describes_the_calls_and_stops() -> None:
    result = run("--role", "router")

    assert result.returncode == 2, result.stderr
    out = result.stdout
    assert "deployment claude-haiku-4-5" in out
    assert "effort: not sent" in out
    assert "cache minimum 4096" in out
    assert "Estimated cost" in out and "--confirm-paid" in out


def test_the_cached_prefix_clears_the_models_minimum() -> None:
    result = run("--role", "router")

    line = next(x for x in result.stdout.splitlines() if x.startswith("Cached prefix"))
    tokens = int(line.split("~", 1)[1].split()[0])
    assert tokens >= 4096 * 1.25  # margin: the estimate is 4 characters per token


def test_a_sonnet_role_sends_its_effort() -> None:
    result = run("--role", "conversation")

    assert "deployment claude-sonnet-5-5" in result.stdout
    assert "effort: low" in result.stdout


def test_an_unknown_role_fails() -> None:
    result = run("--role", "planner")

    assert result.returncode == 1
    assert "planner" in result.stderr
