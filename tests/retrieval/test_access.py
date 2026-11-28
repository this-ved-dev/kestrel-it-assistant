"""Access filtering is enforced from the employee record, never self-declared (brief 4.2).

Week 6's ``Scope`` was picked by the asker and its README said it was not access control.
Here the filter is built by the backend from the HR record and the entitlement data.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from kestrel.data.dataset import Dataset, load_dataset
from kestrel.domain.access import access_filter
from kestrel.domain.retrieval import Chunk, RetrievalProfile
from kestrel.retrieval.chunking import chunk_document
from kestrel.retrieval.corpus import load_documents, quarantine_superseded
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
ENT = entitlements()


def profile(**overrides: object) -> RetrievalProfile:
    values: dict[str, object] = {
        "name": "p",
        "description": "",
        "mode": "hybrid",
        "rerank": True,
        "top_n": 5,
        "candidate_k": 20,
        "max_chunks_per_doc": 5,
        "min_score": None,
        "filter_role": False,
        "filter_location": False,
        "section_groups": None,
    }
    values.update(overrides)
    return RetrievalProfile(**values)  # type: ignore[arg-type]


POLICY_ALL = profile(name="policy_all")
FOR_ROLE = profile(name="policy_for_role", filter_role=True, filter_location=True)
#: policy_for_role narrowed to section groups (the optional ``section_groups`` key).
FOR_ROLE_IN_GROUPS = replace(FOR_ROLE, section_groups=("EQ-2", "EQ-3", "EX-1"))


@pytest.fixture(scope="module")
def data() -> Dataset:
    return load_dataset(ROOT / "data" / "seed")


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    return [c for d in kept for c in chunk_document(d)]


def visible(data: Dataset, chunks: list[Chunk], emp_id: str, prof: RetrievalProfile) -> set[str]:
    allowed = access_filter(data.employee(emp_id), ENT, prof)
    return {c.section_code for c in chunks if allowed.allows(c)}


class TestVisibility:
    @pytest.mark.parametrize("emp", ["KES-1001", "KES-1002", "KES-1014", "KES-1015", "KES-1017"])
    def test_standard_employees_never_see_the_executive_standard(
        self, data: Dataset, chunks: list[Chunk], emp: str
    ) -> None:
        for prof in (POLICY_ALL, FOR_ROLE, FOR_ROLE_IN_GROUPS):
            assert not {c for c in visible(data, chunks, emp, prof) if c.startswith("EX-")}

    @pytest.mark.parametrize("emp", ["KES-1008", "KES-1004", "KES-1005"])
    def test_executives_and_it_staff_do(self, data: Dataset, chunks: list[Chunk], emp: str) -> None:
        assert {"EX-1.1", "EX-1.2"} <= visible(data, chunks, emp, POLICY_ALL)


class TestRoleAndLocation:
    def test_policy_all_ignores_role_and_location(self, data: Dataset, chunks: list[Chunk]) -> None:
        codes = visible(data, chunks, "KES-1002", POLICY_ALL)

        assert {"EQ-3.1", "EQ-3.4", "EQ-8.2"} <= codes

    def test_policy_for_role_keeps_only_the_employees_bundle(
        self, data: Dataset, chunks: list[Chunk]
    ) -> None:
        codes = visible(data, chunks, "KES-1002", FOR_ROLE)  # Marcus, sales, Austin

        assert "EQ-3.4" in codes
        assert not {"EQ-3.1", "EQ-3.2", "EQ-3.8"} & codes
        assert "EQ-8.2" not in codes  # Dublin only
        assert "EQ-4.1" in codes  # sections for everyone stay

    def test_dublin_staff_get_the_dublin_section(self, data: Dataset, chunks: list[Chunk]) -> None:
        assert "EQ-8.2" in visible(data, chunks, "KES-1003", FOR_ROLE)  # Aisha, Dublin

    def test_employee_without_a_bundle_sees_no_bundle_section(
        self, data: Dataset, chunks: list[Chunk]
    ) -> None:
        maya = data.employee("KES-1017")
        unbundled = replace(maya, bundle_id=None)

        allowed = access_filter(unbundled, ENT, FOR_ROLE)

        codes = {c.section_code for c in chunks if allowed.allows(c)}
        assert not any(c.startswith("EQ-3.") for c in codes)
        assert "EQ-4.1" in codes


@pytest.mark.parametrize(
    ("emp", "own"),
    [
        (
            "KES-1008",
            {"EX-1.1", "EX-1.2", "EX-1.3", "EX-1.4"},
        ),  # the executive addendum is group EX-1
        ("KES-1003", {"EQ-3.3"}),
        ("KES-1002", {"EQ-3.4"}),
    ],
)
def test_section_groups_keep_only_those_groups_and_the_employees_own_bundle(
    data: Dataset, chunks: list[Chunk], emp: str, own: set[str]
) -> None:
    codes = visible(data, chunks, emp, FOR_ROLE_IN_GROUPS)

    assert codes == {"EQ-2.1", "EQ-2.2"} | own
