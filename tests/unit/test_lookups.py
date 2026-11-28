"""Which lookup a request for the employee's own records needs (no model involved)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kestrel.domain.lookups import LookupKind, lookup_kind, request_numbers

ROOT = Path(__file__).resolve().parents[2]
K = LookupKind


def dev() -> list[dict[str, object]]:
    lines = (ROOT / "eval" / "golden" / "dev.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


EXPECTED = {"my_entitlement": K.ENTITLEMENT, "my_equipment": K.EQUIPMENT}


@pytest.mark.parametrize(
    "case",
    [c for c in dev() if c["request_type"] == "entitlement_or_equipment_query"],
    ids=lambda c: str(c["case_id"]),
)
def test_entitlement_and_equipment_dev_cases(case: dict[str, object]) -> None:
    turns = case["turns"]
    assert isinstance(turns, list)

    assert lookup_kind(turns[-1]) is EXPECTED[str(case["expected_card"])]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("How many monitors can I have?", K.ENTITLEMENT),  # A02: a direct lookup, not RAG
        ("Which laptop am I allowed?", K.ENTITLEMENT),
        ("What laptop do I have?", K.EQUIPMENT),
        ("Show me my equipment.", K.EQUIPMENT),
    ],
)
def test_phrasings(text: str, kind: LookupKind) -> None:
    assert lookup_kind(text) is kind


def test_request_numbers_are_found_in_order_without_repeats() -> None:
    text = "Is REQ-000104 done? And req-000417, and REQ-000104 again."

    assert request_numbers(text) == ("REQ-000104", "REQ-000417")
