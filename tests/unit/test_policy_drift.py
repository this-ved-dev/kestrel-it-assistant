"""The two forms of policy must not drift (ADR 0008).

``policy/entitlements.yaml`` is the source of truth for every number and catalogue fact the
engine checks. The Markdown Equipment Standard is what employees read and what citations
point to. These tests fail when the Markdown states something the YAML doesn't.
"""

import copy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from kestrel.data.entitlements import load_entitlements, parse_entitlements
from kestrel.data.policy_sync import find_drift
from kestrel.domain.policy_docs import Document
from kestrel.retrieval.corpus import load_documents, quarantine_superseded

ROOT = Path(__file__).resolve().parents[2]
POLICY_DIR = ROOT / "policy"
ENTITLEMENTS = POLICY_DIR / "entitlements.yaml"


@pytest.fixture(scope="module")
def documents() -> list[Document]:
    kept, _ = quarantine_superseded(load_documents(POLICY_DIR))
    return kept


@pytest.fixture
def raw() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(ENTITLEMENTS.read_text(encoding="utf-8"))
    return data


def test_the_repo_policy_has_no_drift(documents: list[Document]) -> None:
    assert find_drift(documents, load_entitlements(ENTITLEMENTS)) == []


def test_the_superseded_copy_would_drift() -> None:
    """Proves the check has teeth: the 2023 copy states a 36-month refresh and one monitor."""
    stale = [d for d in load_documents(POLICY_DIR) if d.source_file != "equipment_standard.md"]

    problems = find_drift(stale, load_entitlements(ENTITLEMENTS))

    assert any("EQ-4.1" in p and "48 months" in p for p in problems)
    assert any("engineering" in p and "monitor" in p for p in problems)


def test_a_changed_monitor_limit_is_caught(documents: list[Document], raw: dict[str, Any]) -> None:
    raw["bundles"]["engineering"]["allowances"]["monitor"]["max"] = 3

    problems = find_drift(documents, parse_entitlements(raw))

    assert problems == [
        "EQ-3.1 (engineering): monitor allows 3 of MON-27 in entitlements.yaml, "
        "but the Markdown table says 2 of MON-27"
    ]


def test_a_changed_threshold_is_caught(documents: list[Document], raw: dict[str, Any]) -> None:
    raw["exception_threshold_usd"] = 3000

    problems = find_drift(documents, parse_entitlements(raw))

    assert problems == ["EQ-6.1: exception threshold $3,000 is not stated in the Markdown"]


def test_a_changed_refresh_cycle_is_caught(documents: list[Document], raw: dict[str, Any]) -> None:
    raw["bundles"]["sales"]["laptop_refresh_months"] = 36

    problems = find_drift(documents, parse_entitlements(raw))

    assert problems == ["EQ-4.1 (sales): refresh cycle 36 months is not stated in the Markdown"]


def test_a_changed_catalogue_price_is_caught(
    documents: list[Document], raw: dict[str, Any]
) -> None:
    item = next(i for i in raw["catalogue"] if i["id"] == "MON-27")
    item["cost_usd"] = 375

    problems = find_drift(documents, parse_entitlements(raw))

    assert problems == [
        "EQ-2.1: catalogue row for MON-27 differs: "
        "entitlements.yaml has (27-inch QHD monitor, monitor, $375, tracked), "
        "the Markdown has (27-inch QHD monitor, monitor, $350, tracked)"
    ]


def test_a_clause_missing_from_the_markdown_is_caught(raw: dict[str, Any]) -> None:
    kept, _ = quarantine_superseded(load_documents(POLICY_DIR))
    standard = next(d for d in kept if d.source_file == "equipment_standard.md")
    without_refresh = replace(
        standard, sections=tuple(s for s in standard.sections if s.code != "EQ-4.1")
    )
    others = [d for d in kept if d is not standard]

    problems = find_drift([without_refresh, *others], parse_entitlements(copy.deepcopy(raw)))

    assert "EQ-4.1: cited by entitlements.yaml but not in any current policy" in problems


def test_a_version_mismatch_is_caught(documents: list[Document], raw: dict[str, Any]) -> None:
    raw["version"] = "9.9"

    problems = find_drift(documents, parse_entitlements(raw))

    assert any("version 9.9" in p for p in problems)


def test_a_restricted_bundle_must_live_in_a_restricted_document(
    documents: list[Document], raw: dict[str, Any]
) -> None:
    raw["bundles"]["executive"]["visibility"] = "all"

    problems = find_drift(documents, parse_entitlements(raw))

    assert problems == [
        "EX-1.1 (executive): bundle visibility is 'all' but its section is in a "
        "'executive' document"
    ]
