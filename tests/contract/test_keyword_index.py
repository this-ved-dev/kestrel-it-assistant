"""KeywordIndex contract (ported from Week 6), plus the access filter before scoring."""

import pytest

from kestrel.adapters.keyword.substring import SubstringKeywordIndex
from kestrel.domain.retrieval import Chunk, ChunkFilter
from kestrel.ports.retrieval import KeywordIndex

ALL = ChunkFilter(frozenset({"all", "executive"}))


def chunk(chunk_id: str, text: str, code: str = "", visibility: str = "all") -> Chunk:
    return Chunk(
        chunk_id,
        text,
        {"section_code": code, "source_file": f"{chunk_id}.md"},
        visibility=visibility,
    )


MONITORS = chunk("monitors", "Engineers get up to two external monitors at home.", "EQ-5.1")
REFRESH = chunk("refresh", "Laptops are refreshed every 48 months.", "EQ-4.1")
FAULT = chunk("fault", "A confirmed hardware fault allows early replacement.", "EQ-4.2")


@pytest.fixture(params=["substring"])
def make_index(request: pytest.FixtureRequest):  # type: ignore[no-untyped-def]
    def build(*chunks: Chunk) -> KeywordIndex:
        index = SubstringKeywordIndex()
        index.index(list(chunks))
        return index

    return build


def ids(results) -> list[str]:  # type: ignore[no-untyped-def]
    return [r.chunk.chunk_id for r in results]


def test_satisfies_the_port(make_index) -> None:  # type: ignore[no-untyped-def]
    assert isinstance(make_index(), KeywordIndex)


def test_ranks_chunks_by_how_many_query_terms_they_contain(make_index) -> None:  # type: ignore[no-untyped-def]
    results = make_index(MONITORS, REFRESH, FAULT).search("external monitors at home", 3, ALL)

    assert ids(results) == ["monitors"]
    assert results[0].score == 3  # external, monitors, home


def test_stopwords_do_not_count_as_matches(make_index) -> None:  # type: ignore[no-untyped-def]
    assert make_index(MONITORS, REFRESH).search("what is the for to", 5, ALL) == []


def test_exact_section_code_outranks_word_overlap(make_index) -> None:  # type: ignore[no-untyped-def]
    results = make_index(MONITORS, REFRESH, FAULT).search(
        "What does EQ-4.2 say about monitors?", 3, ALL
    )

    assert ids(results)[0] == "fault"
    assert "monitors" in ids(results)


def test_section_codes_match_case_insensitively(make_index) -> None:  # type: ignore[no-untyped-def]
    assert ids(make_index(MONITORS, REFRESH).search("eq-4.1", 1, ALL)) == ["refresh"]


def test_code_must_match_exactly_not_as_a_prefix(make_index) -> None:  # type: ignore[no-untyped-def]
    """EQ-4 must not boost EQ-4.1, and EQ-4.1 must not boost EQ-4.10."""
    eq410 = chunk("eq410", "Related policies.", "EQ-4.10")

    assert make_index(eq410).search("EQ-4.1", 5, ALL) == []


def test_k_limits_results_and_ties_keep_index_order(make_index) -> None:  # type: ignore[no-untyped-def]
    same = [chunk(n, "laptop refresh policy") for n in ("first", "second", "third")]

    assert ids(make_index(*same).search("laptop refresh", 2, ALL)) == ["first", "second"]


def test_reindexing_replaces_the_previous_chunks(make_index) -> None:  # type: ignore[no-untyped-def]
    index = make_index(MONITORS)
    index.index([REFRESH])

    assert index.search("monitors", 5, ALL) == []


def test_filtered_out_chunks_are_never_scored(make_index) -> None:  # type: ignore[no-untyped-def]
    exec_refresh = chunk(
        "exec", "Executive laptops are refreshed every 36 months.", "EX-1.2", "executive"
    )
    index = make_index(exec_refresh, REFRESH)

    assert ids(index.search("executive laptops refreshed", 5, ChunkFilter(frozenset({"all"})))) == [
        "refresh"
    ]
    assert ids(index.search("What does EX-1.2 say?", 5, ChunkFilter(frozenset({"all"})))) == []
