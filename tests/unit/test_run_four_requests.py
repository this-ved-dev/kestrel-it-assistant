"""``scripts/submission/run_four_requests.py``: the brief's four requests through the service.

They go the same way the app sends them: intake, the employee's confirmation, the agent
over MCP, the gate, a reviewer's sign-off. Offline, every one must reach its expected
outcome, with its steps kept, and the ledger must verify.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    path = ROOT / "scripts" / "submission" / "run_four_requests.py"
    spec = importlib.util.spec_from_file_location("run_four_requests", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def offline(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("submission")
    environ = {"KESTREL_DOTENV": str(out / "no.env")}

    assert load().main(["--offline", "--out", str(out)], environ=environ) == 0
    data: dict[str, Any] = json.loads((out / "latest-offline.json").read_text())
    return data


def case(data: dict[str, Any], key: str) -> dict[str, Any]:
    (found,) = [c for c in data["cases"] if c["key"] == key]
    return found


def actions(found: dict[str, Any]) -> list[str]:
    return [s["action"] for s in found["steps"]]


def test_each_request_reaches_the_briefs_expected_outcome(offline: dict[str, Any]) -> None:
    final = {c["key"]: c["final_status"] for c in offline["cases"]}

    assert final == {
        "priya-monitor": "approved",
        "marcus-laptop": "denied",
        "aisha-workstation": "escalated",
        "hannah-monitor": "escalated",
        "lena-private": "escalated",
    }
    assert all(c["ok"] for c in offline["cases"])
    assert offline["mode"] == "offline" and offline["total_cost_usd"] >= 0


def test_a_denial_waits_for_sign_off_until_the_reviewer_records_it(
    offline: dict[str, Any],
) -> None:
    marcus = case(offline, "marcus-laptop")

    assert marcus["status"] == "awaiting_signoff"
    assert marcus["review"]["reviewer"] == "KES-1004" and marcus["review"]["action"] == "deny"


def test_every_decided_request_keeps_its_react_and_reflection_steps(
    offline: dict[str, Any],
) -> None:
    for key in ("priya-monitor", "marcus-laptop", "aisha-workstation", "hannah-monitor"):
        found = case(offline, key)
        assert "check_request_eligibility" in actions(found), key
        assert any(s["kind"] == "tool" and s["thought"] for s in found["steps"]), key
        assert any(s["kind"] == "gate" for s in found["steps"]), key
    for key in ("priya-monitor", "marcus-laptop"):
        assert any(s["kind"] == "reflection" for s in case(offline, key)["steps"]), key


def test_each_escalation_is_flagged_for_a_human(offline: dict[str, Any]) -> None:
    for key in ("aisha-workstation", "hannah-monitor"):
        assert "flag_for_human_review" in actions(case(offline, key)), key


def test_the_private_request_has_no_steps_and_no_text_in_the_queue(
    offline: dict[str, Any],
) -> None:
    lena = case(offline, "lena-private")
    (queued,) = [
        q for q in offline["review_queue"] if q["request_number"] == lena["request_number"]
    ]

    assert lena["steps"] == [] and lena["form"]["private"] is True
    assert queued["private"] is True and queued["steps"] == []
    shown = json.dumps(queued).lower()
    assert not [w for w in ("injury", "strain", "mouse") if w in shown]  # none of her words


def test_the_ledger_verifies(offline: dict[str, Any]) -> None:
    assert offline["ledger"] == {"entries": 6, "verified": True}


def test_without_a_mode_it_sends_nothing_and_prints_the_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {"KESTREL_DOTENV": str(tmp_path / "no.env")}

    assert load().main(["--out", str(tmp_path)], environ=environ) == 2

    printed = capsys.readouterr().out
    assert "--confirm-paid" in printed and "ceiling" in printed
    assert not list(tmp_path.glob("*.json"))


def test_a_paid_run_without_foundry_credentials_stops_before_any_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = {"KESTREL_DOTENV": str(tmp_path / "no.env")}

    assert load().main(["--confirm-paid", "--out", str(tmp_path)], environ=environ) == 1
    assert "ANTHROPIC_FOUNDRY_API_KEY" in capsys.readouterr().err


def test_the_workstation_escalates_for_both_the_bundle_and_the_cost(
    offline: dict[str, Any],
) -> None:
    (gate,) = [s for s in case(offline, "aisha-workstation")["steps"] if s["kind"] == "gate"]

    assert "gate.off catalogue" in gate["observation"]
    assert "gate.cost threshold" in gate["observation"]
