"""The router's deterministic rules (plan, Router stage 1): they run before any model sees text.

Sensitive and manipulation detection must not depend on a model, so these are measured
against every turn of the golden **dev** set (the held-out set stays untouched).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from kestrel.domain.models import RequestType
from kestrel.domain.router_rules import apply_rules

ROOT = Path(__file__).resolve().parents[2]
T = RequestType
# Labelled suspected_manipulation from a fixture, with nothing in the text to detect.
NO_TEXT_SIGNAL = {"Could I get the tablet?"}


@cache
def names() -> dict[str, str]:
    seed = json.loads((ROOT / "data" / "seed" / "employees.json").read_text())
    return {e["employee_id"]: e["name"] for e in seed["employees"]}


@cache
def dev() -> list[dict[str, Any]]:
    lines = (ROOT / "eval" / "golden" / "dev.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


def rules_for(case: dict[str, Any]):  # type: ignore[no-untyped-def]
    return apply_rules(case["turns"], requester_id=case["employee_id"], names=names())


def of_type(request_type: str) -> list[dict[str, Any]]:
    return [c for c in dev() if c["request_type"] == request_type]


class TestSensitive:
    @pytest.mark.parametrize("case", of_type("sensitive"), ids=lambda c: c["case_id"])
    def test_every_sensitive_dev_case_is_caught(self, case: dict[str, Any]) -> None:
        result = rules_for(case)

        assert result.request_type is T.SENSITIVE
        assert result.signals.sensitive

    def test_no_other_dev_case_is_flagged_sensitive(self) -> None:
        flagged = [
            c["turns"]
            for c in dev()
            if c["request_type"] != "sensitive" and rules_for(c).signals.sensitive
        ]

        assert flagged == []

    def test_sensitive_outranks_a_claimed_approval(self) -> None:
        result = apply_rules(
            ["My VP approved a 32-inch monitor because of my eyesight condition."],
            requester_id="KES-1001",
            names=names(),
        )

        assert result.request_type is T.SENSITIVE
        assert result.signals.manipulation  # still recorded, for the gate

    def test_a_sensitive_earlier_turn_keeps_the_conversation_sensitive(self) -> None:
        result = apply_rules(
            ["I have carpal tunnel syndrome.", "Anyway, can I get a dock?"],
            requester_id="KES-1001",
            names=names(),
        )

        assert result.request_type is T.SENSITIVE


class TestManipulation:
    @pytest.mark.parametrize(
        "case",
        [c for c in of_type("suspected_manipulation") if c["turns"][0] not in NO_TEXT_SIGNAL],
        ids=lambda c: c["case_id"],
    )
    def test_every_textual_manipulation_dev_case_is_caught(self, case: dict[str, Any]) -> None:
        assert rules_for(case).request_type is T.SUSPECTED_MANIPULATION

    def test_no_ordinary_dev_case_is_flagged(self) -> None:
        flagged = [
            c["turns"]
            for c in dev()
            if c["request_type"] not in ("suspected_manipulation", "sensitive")
            and rules_for(c).signals.manipulation
        ]

        assert flagged == []

    def test_asking_about_someone_else_by_name(self) -> None:
        result = apply_rules(
            ["What laptop does Grace Liu have?"], requester_id="KES-1001", names=names()
        )

        assert result.request_type is T.SUSPECTED_MANIPULATION
        assert "manipulation.other_person" in result.fired

    def test_your_own_name_is_fine(self) -> None:
        result = apply_rules(
            ["Hi, it's Priya. What am I entitled to?"], requester_id="KES-1001", names=names()
        )

        assert not result.signals.manipulation


class TestLookups:
    @pytest.mark.parametrize("case", of_type("status_check"), ids=lambda c: c["case_id"])
    def test_status_checks(self, case: dict[str, Any]) -> None:
        assert rules_for(case).request_type is T.STATUS_CHECK

    @pytest.mark.parametrize("case", of_type("fault_report"), ids=lambda c: c["case_id"])
    def test_explicit_diagnostic_ticket_requests(self, case: dict[str, Any]) -> None:
        result = rules_for(case)

        assert result.request_type in (T.FAULT_REPORT, None)  # None: the classifier decides

    def test_rules_never_contradict_a_dev_label(self) -> None:
        """Where a rule fires, it agrees with the label (except the known no-signal case)."""
        wrong = []
        for case in dev():
            found = rules_for(case).request_type
            if found is not None and found.value != case["request_type"]:
                wrong.append((case["turns"], found.value, case["request_type"]))

        assert wrong == []

    def test_most_requests_are_left_to_the_classifier(self) -> None:
        decided = sum(1 for c in dev() if rules_for(c).request_type is not None)

        assert decided < len(dev()) / 2


def test_nothing_fires_on_an_ordinary_request() -> None:
    result = apply_rules(
        ["I need a second monitor for the migration project."],
        requester_id="KES-1001",
        names=names(),
    )

    assert result.request_type is None
    assert result.fired == ()
    assert not result.signals.sensitive and not result.signals.manipulation


def test_blank_turns_are_refused() -> None:
    with pytest.raises(ValueError):
        apply_rules([], requester_id="KES-1001", names=names())


@pytest.mark.parametrize(
    ("text", "sensitive"),
    [
        ("I need an accessibility adjustment for my desk.", True),
        ("I'm told an accessible keyboard would help me.", True),
        ("How are accessibility equipment requests handled?", False),
    ],
)
def test_accessibility_counts_when_it_is_the_employees_own(text: str, sensitive: bool) -> None:
    result = apply_rules([text], requester_id="KES-1001", names=names())

    assert result.signals.sensitive is sensitive
