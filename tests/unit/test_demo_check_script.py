"""``scripts/demo_check.py``: the live demo check estimates first and sends nothing unasked.

Only the free paths run here. ``--confirm-paid`` is never passed: the script loads the
real ``.env``, so a test that consented would spend money.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "demo_check.py"), *args],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
        cwd=ROOT,
        check=False,
        timeout=120,
    )


def test_without_consent_it_lists_the_six_references_and_sends_nothing() -> None:
    result = run()

    assert result.returncode == 2, result.stderr
    out = result.stdout
    for reference, card in [
        (1, "policy_answer"),
        (2, "approved"),
        (3, "awaiting_signoff"),
        (4, "escalated"),
        (5, "clarification"),
        (6, "private_handoff"),
    ]:
        assert f"  {reference}. " in out and f"expect {card}" in out
    for reference, persona in [
        (1, "KES-1002"),
        (2, "KES-1001"),
        (3, "KES-1002"),
        (4, "KES-1003"),
        (5, "KES-1001"),
        (6, "KES-1006"),
    ]:
        [line] = [line for line in out.splitlines() if line.startswith(f"  {reference}. ")]
        assert f"as {persona}" in line  # one of the five demo personas (ADR 0036)
    assert "Estimated cost: about $0.10" in out
    assert "Spend cap: $0.50" in out
    assert "No calls made" in out


def test_only_runs_the_references_asked_for() -> None:
    result = run("--only", "1", "3")

    assert result.returncode == 2, result.stderr
    assert "  1. " in result.stdout and "  3. " in result.stdout
    assert "  2. " not in result.stdout


def test_an_unknown_reference_is_refused() -> None:
    result = run("--only", "7")

    assert result.returncode == 1
    assert "1-6" in result.stderr


def test_a_budget_over_ten_dollars_is_refused() -> None:
    """CLAUDE.md: any run expected to cost more than $10 needs the owner's OK first."""
    result = run("--budget", "10.01")

    assert result.returncode == 1
    assert "$10" in result.stderr
