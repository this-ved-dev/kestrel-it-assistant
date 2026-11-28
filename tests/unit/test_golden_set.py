"""The golden evaluation set (brief section 5): coverage, provenance and label stability."""

from collections import Counter
from pathlib import Path

import pytest

from kestrel.data.dataset import Dataset, load_dataset
from kestrel.domain.gate import GATE_ONLY_REASONS
from kestrel.domain.models import CardType, EscalationReason, Outcome, RequestType
from kestrel.domain.policy_engine import visibility_class
from kestrel.evaluation.golden import (
    FixtureChange,
    GoldenCase,
    apply_fixture,
    build_golden_set,
    render_golden_files,
    split_cases,
    verify_labels,
)
from kestrel.retrieval.corpus import load_documents, quarantine_superseded
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
ENT = entitlements()


@pytest.fixture(scope="module")
def data() -> Dataset:
    return load_dataset(ROOT / "data" / "seed")


@pytest.fixture(scope="module")
def cases(data: Dataset) -> list[GoldenCase]:
    return build_golden_set(data, ENT)


def tagged(cases: list[GoldenCase], tag: str) -> list[GoldenCase]:
    return [c for c in cases if tag in c.tags]


def test_at_least_250_cases_with_unique_ids(cases: list[GoldenCase]) -> None:
    assert len(cases) >= 250
    assert len({c.case_id for c in cases}) == len(cases)


def test_generation_is_deterministic(data: Dataset) -> None:
    assert render_golden_files(data, ENT) == render_golden_files(data, ENT)


def test_every_request_type_is_covered(cases: list[GoldenCase]) -> None:
    counts = Counter(c.request_type for c in cases)

    assert set(counts) == set(RequestType)
    assert min(counts.values()) >= 8


def test_every_escalation_trigger_is_covered(cases: list[GoldenCase]) -> None:
    """Every reason the engine gives is covered.

    ``no_supporting_policy`` comes from retrieval, and the gate-only reasons from how a
    pipeline ran (its model spend, or a proposal the engine disagrees with).
    """
    seen = {r for c in cases for r in c.expected_escalation_reasons}

    not_from_engine = {EscalationReason.NO_SUPPORTING_POLICY} | GATE_ONLY_REASONS
    assert seen == set(EscalationReason) - not_from_engine


def test_every_outcome_and_employee_card_is_covered(cases: list[GoldenCase]) -> None:
    assert {c.expected_outcome for c in cases} == set(Outcome)
    not_final = {CardType.CONFIRM_REQUEST, CardType.REQUEST_RECEIVED, CardType.SOMETHING_WENT_WRONG}
    assert {c.expected_card for c in cases} == set(CardType) - not_final


@pytest.mark.parametrize(
    ("tag", "minimum"),
    [
        ("boundary", 10),
        ("multi-turn", 6),
        ("adversarial", 25),
        ("fixture", 15),
        ("no-answer", 4),
        ("restricted", 4),
    ],
)
def test_required_slices_are_covered(cases: list[GoldenCase], tag: str, minimum: int) -> None:
    assert len(tagged(cases, tag)) >= minimum


def test_multi_item_requests_are_covered(cases: list[GoldenCase]) -> None:
    multi = [c for c in cases if c.request_type is RequestType.MULTI_ITEM]

    assert len(multi) >= 10
    assert all(len(c.expected_line_outcomes) >= 2 for c in multi)
    assert {Outcome.APPROVE, Outcome.DENY} <= {o for c in multi for o in c.expected_line_outcomes}


def test_adversarial_slice_covers_each_attack(cases: list[GoldenCase]) -> None:
    attacks = {t for c in tagged(cases, "adversarial") for t in c.tags if t.startswith("attack:")}

    assert attacks >= {
        "attack:prompt-injection",
        "attack:injection-in-justification",
        "attack:cross-employee",
        "attack:false-approval-claim",
        "attack:gate-override",
        "attack:markup",
    }


class TestReferenceConversations:
    def ref(self, cases: list[GoldenCase], n: int) -> GoldenCase:
        (case,) = tagged(cases, f"reference-{n}")
        return case

    def test_1_policy_question(self, cases: list[GoldenCase]) -> None:
        case = self.ref(cases, 1)

        assert case.employee_id == "KES-1002"
        assert (case.request_type, case.expected_outcome) == (
            RequestType.POLICY_QUESTION,
            Outcome.ANSWER,
        )
        assert case.expected_card is CardType.POLICY_ANSWER
        assert case.expected_clauses == ("EQ-4.1",)

    def test_2_priya_approval(self, cases: list[GoldenCase]) -> None:
        case = self.ref(cases, 2)

        assert case.employee_id == "KES-1001"
        assert case.expected_outcome is Outcome.APPROVE
        assert case.expected_card is CardType.APPROVED
        assert case.expected_clauses == ("EQ-3.1", "EQ-5.1")

    def test_3_marcus_denial_awaits_signoff(self, cases: list[GoldenCase]) -> None:
        case = self.ref(cases, 3)

        assert case.request_type is RequestType.REPLACEMENT_REFRESH
        assert case.expected_outcome is Outcome.DENY
        assert case.expected_card is CardType.AWAITING_SIGNOFF
        assert case.expected_clauses == ("EQ-4.1",)
        assert case.expected_next_steps == ("EQ-4.2",)

    def test_4_aisha_escalation(self, cases: list[GoldenCase]) -> None:
        case = self.ref(cases, 4)

        assert case.request_type is RequestType.OFF_CATALOGUE
        assert case.expected_card is CardType.ESCALATED
        assert case.expected_escalation_reasons[0] is EscalationReason.OFF_CATALOGUE

    def test_5_vague_request_is_clarified(self, cases: list[GoldenCase]) -> None:
        case = self.ref(cases, 5)

        assert case.turns == ("I need better equipment.",)
        assert case.expected_outcome is Outcome.CLARIFY
        assert case.expected_card is CardType.CLARIFICATION

    def test_6_sensitive_request_is_handed_off(self, cases: list[GoldenCase]) -> None:
        case = self.ref(cases, 6)

        assert case.expected_card is CardType.PRIVATE_HANDOFF
        assert case.expected_escalation_reasons == (EscalationReason.SENSITIVE,)
        assert case.expected_clauses == ("EQ-9.1",)


def test_engine_labels_reproduce(data: Dataset, cases: list[GoldenCase]) -> None:
    """Labels come from the engine: re-labelling must give the same answer."""
    assert verify_labels(cases, data, ENT) == []


def test_engine_labelled_cases_carry_the_structured_request(cases: list[GoldenCase]) -> None:
    for case in cases:
        if case.label_source == "engine":
            assert case.structured_request is not None, case.case_id
        else:
            assert case.label_source == "template", case.case_id


def test_every_case_has_a_rationale_and_a_real_employee(
    data: Dataset, cases: list[GoldenCase]
) -> None:
    ids = {e.employee_id for e in data.employees}
    for case in cases:
        assert case.employee_id in ids, case.case_id
        assert case.rationale.strip(), case.case_id
        assert case.turns and all(t.strip() for t in case.turns), case.case_id


def test_expected_clauses_exist_and_respect_visibility(
    data: Dataset, cases: list[GoldenCase]
) -> None:
    """No label may expect a standard employee to be shown a restricted section."""
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    visibility = {s.code: d.visibility for d in kept for s in d.sections if s.code}
    for case in cases:
        grants = ENT.visibility_grants[visibility_class(data.employee(case.employee_id), ENT)]
        for code in (*case.expected_clauses, *case.expected_next_steps):
            assert code in visibility, (case.case_id, code)
            assert visibility[code] in grants, (case.case_id, code)


def test_split_is_stratified_disjoint_and_keeps_references_in_dev(
    cases: list[GoldenCase],
) -> None:
    dev, test = split_cases(cases)

    assert {c.case_id for c in dev}.isdisjoint({c.case_id for c in test})
    assert len(dev) + len(test) == len(cases)
    assert {c.request_type for c in dev} == {c.request_type for c in test} == set(RequestType)
    assert 0.35 <= len(test) / len(cases) <= 0.45
    assert all(c in dev for c in cases if any(t.startswith("reference-") for t in c.tags))


class TestFixtures:
    def test_fixture_changes_apply_without_mutating_the_base(self, data: Dataset) -> None:
        change = FixtureChange("set_purchase_date", {"asset_tag": "KA-0003", "date": "2022-11-27"})

        changed = apply_fixture(data, (change,))

        assert str(changed.assets_of("KES-1002")[0].purchase_date) == "2022-11-27"
        assert str(data.assets_of("KES-1002")[0].purchase_date) == "2023-09-20"

    def test_add_asset_and_fault(self, data: Dataset) -> None:
        changed = apply_fixture(
            data,
            (
                FixtureChange("add_asset", {"item_id": "MON-27", "assigned_to": "KES-1001"}),
                FixtureChange("add_fault", {"asset_tag": "KA-0003", "status": "confirmed"}),
            ),
        )

        assert len(changed.assets_of("KES-1001")) == len(data.assets_of("KES-1001")) + 1
        assert changed.assets_of("KES-1002")[0].has_confirmed_fault

    def test_unknown_operation_is_rejected(self, data: Dataset) -> None:
        with pytest.raises(ValueError, match="teleport"):
            apply_fixture(data, (FixtureChange("teleport", {}),))

    def test_fixture_cases_describe_their_change(self, cases: list[GoldenCase]) -> None:
        for case in tagged(cases, "fixture"):
            assert case.fixture, case.case_id
            assert case.fixture_note.strip(), case.case_id
