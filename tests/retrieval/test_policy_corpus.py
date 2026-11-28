"""The policy corpus: seven documents that state what the engine checks (ADR 0036).

``policy/entitlements.yaml`` is the source of every number the engine uses (ADR 0008).
The Markdown restates those numbers for employees, retrieval and citations. ADR 0035
removed the old drift checker, so this guard checks what a citation would show: the
catalogue, the bundles, the threshold, the consumable limit and the refresh cycles. It
also checks that each section fits one retrieval chunk, and that the corpus stays small
enough for the ReAct prompt, which carries all of it.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

from kestrel.data.entitlements import load_entitlements
from kestrel.domain.entitlements import Entitlements, RoleBundle
from kestrel.domain.policy_docs import Document, Section
from kestrel.retrieval.chunking import DEFAULT_MAX_WORDS
from kestrel.retrieval.corpus import load_documents, quarantine_superseded

POLICY_DIR = Path(__file__).resolve().parents[2] / "policy"
DOCUMENTS = {
    "equipment_standard.md": ("KES-IT-EQ-001", "all"),
    "role_bundles.md": ("KES-IT-EQ-003", "all"),
    "refresh_and_replacement.md": ("KES-IT-LC-001", "all"),
    "remote_and_travel.md": ("KES-IT-WP-001", "all"),
    "accessibility_and_ergonomics.md": ("KES-IT-AC-001", "all"),
    "joiners_movers_leavers.md": ("KES-IT-PE-001", "all"),
    "executive_equipment.md": ("KES-IT-EQ-002", "executive"),
}
MAX_CORPUS_WORDS = 6000  # every visible section goes into the ReAct prompt (ADR 0004)
TABLE_SECTIONS = {"EQ-2.1"}  # the 13-row catalogue table; it is windowed like any long one
_ROW = re.compile(r"^\|(?P<cells>.+)\|$", re.MULTILINE)


@cache
def entitlements() -> Entitlements:
    return load_entitlements(POLICY_DIR / "entitlements.yaml")


@cache
def corpus() -> tuple[Document, ...]:
    documents = load_documents(POLICY_DIR)
    kept, quarantined = quarantine_superseded(documents)
    assert quarantined == [] and kept == documents
    return tuple(kept)


def sections() -> dict[str, tuple[Document, Section]]:
    return {s.code: (d, s) for d in corpus() for s in d.sections if s.code}


def section(code: str) -> Section:
    return sections()[code][1]


def rows(text: str) -> list[list[str]]:
    """Table body rows as cells, without the header and the divider."""
    found = [[c.strip() for c in m["cells"].split("|")] for m in _ROW.finditer(text)]
    return [r for r in found[1:] if not set("".join(r)) <= set("-: ")]


def test_the_corpus_is_the_seven_documents_with_nothing_superseded() -> None:
    found = {d.source_file: (d.doc_id, d.visibility) for d in corpus()}

    assert found == DOCUMENTS


def test_no_section_id_is_in_two_documents() -> None:
    codes = [s.code for d in corpus() for s in d.sections if s.code]

    assert len(codes) == len(set(codes))


def test_the_core_standard_carries_the_entitlements_version() -> None:
    data = entitlements()
    [core] = [d for d in corpus() if d.doc_id == data.policy_document]

    assert (core.version, core.effective_date) == (data.version, data.effective_date)


def test_every_clause_the_engine_cites_exists() -> None:
    data = entitlements()
    cited = set(data.clauses.all())
    for bundle in data.bundles.values():
        cited |= {bundle.clause, bundle.refresh_clause}

    assert cited - set(sections()) == set()


def test_the_catalogue_table_matches_the_entitlements() -> None:
    catalogue = entitlements().catalogue
    table = {r[0]: r[1:] for r in rows(section(entitlements().clauses.catalogue).text)}

    assert set(table) == set(catalogue)
    for item_id, item in catalogue.items():
        name, category, cost, tracked = table[item_id]
        assert (name, category) == (item.name, item.category.value), item_id
        assert cost == f"${item.cost_usd:,}", item_id
        assert tracked == ("Yes" if item.tracked else "No"), item_id


@pytest.mark.parametrize(
    "bundle_id", sorted(load_entitlements(POLICY_DIR / "entitlements.yaml").bundles)
)
def test_each_bundle_table_matches_its_entitlements(bundle_id: str) -> None:
    bundle: RoleBundle = entitlements().bundles[bundle_id]
    document, found = sections()[bundle.clause]
    table = {r[0]: (r[1], r[2]) for r in rows(found.text)}

    assert found.roles == (bundle_id,)
    assert document.visibility == bundle.visibility
    expected = {
        a.category.value.capitalize(): (", ".join(sorted(a.items)), str(a.max_quantity))
        for a in bundle.allowances
    }
    limit = f"{entitlements().consumable_max_per_request} of each per request"
    expected["Consumables"] = (", ".join(sorted(bundle.consumables)), limit)
    assert {k: (", ".join(sorted(v[0].split(", "))), v[1]) for k, v in table.items()} == expected


def test_the_threshold_tiers_and_consumable_limit_are_stated_where_cited() -> None:
    data = entitlements()
    threshold = section(data.clauses.cost_threshold).text
    consumables = section(data.clauses.consumables).text

    assert f"The exception threshold is ${data.exception_threshold_usd:,}." in threshold
    assert [r[0] for r in rows(threshold)] == [t.tier for t in data.cost_tiers]
    assert f"up to {data.consumable_max_per_request} of each item per request" in consumables


def test_each_refresh_cycle_is_stated_in_its_clause() -> None:
    for bundle in entitlements().bundles.values():
        if bundle.laptop_refresh_months is not None:
            text = section(bundle.refresh_clause).text
            assert f"every {bundle.laptop_refresh_months} months" in text, bundle.bundle_id


def test_each_section_fits_one_retrieval_chunk() -> None:
    too_long = {
        code: len(s.text.split())
        for code, (_, s) in sections().items()
        if code not in TABLE_SECTIONS and len(s.text.split()) > DEFAULT_MAX_WORDS
    }

    assert too_long == {}


def test_the_corpus_fits_the_react_prompt_budget() -> None:
    assert sum(len(s.text.split()) for _, s in sections().values()) <= MAX_CORPUS_WORDS
