"""Grounded answers (ported from Week 6's test_generation and test_citations).

Kept: numbered passages with lineage headers, ``[n]`` citations parsed back to sources,
invalid numbers dropped, a fixed not-found sentence. Changed: citations carry section IDs
(EQ-4.1) for the Policy page links; the prompt uses the cache layout with the question in
the delimited employee block; the template lives in ``prompts/grounded_answer.v1.md``.
"""

from pathlib import Path

import pytest

from kestrel.domain.prompts import TextBlock, wrap_untrusted
from kestrel.domain.retrieval import Candidate, Chunk, Citation
from kestrel.prompting import load_template
from kestrel.retrieval.generation import (
    NOT_FOUND_ANSWER,
    TEMPLATE_ID,
    grounded_prompt,
    is_not_found,
    parse_citations,
    read_answer,
)

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = load_template(ROOT / "prompts", TEMPLATE_ID)


def passage(code: str, title: str, text: str = "text", **meta: str) -> Candidate:
    metadata = {
        "doc_id": "KES-IT-EQ-001",
        "title": "Kestrel IT Equipment Standard",
        "section_code": code,
        "section_title": title,
        "version": "3.1",
        "effective_date": "2026-07-01",
        "source_file": "equipment_standard.md",
    } | meta
    body = f"Kestrel IT Equipment Standard > {code} {title}\n{text}"
    return Candidate(Chunk(f"equipment_standard.md#{code}#0", body, metadata), score=1.0)


PASSAGES = [
    passage("EQ-4.1", "Laptop refresh cycle", "Laptops are refreshed every 48 months."),
    passage("EQ-4.2", "Early replacement", "A confirmed fault qualifies."),
    passage("EQ-5.1", "Monitor limits", "Up to the bundle maximum."),
]


class TestPrompt:
    def test_passages_are_numbered_with_lineage_headers(self) -> None:
        prompt = grounded_prompt("How often?", PASSAGES, TEMPLATE)
        (block,) = prompt.messages[0].blocks
        assert isinstance(block, TextBlock)

        assert (
            "[1] Kestrel IT Equipment Standard | EQ-4.1 Laptop refresh cycle | v3.1, effective "
            "2026-07-01 | equipment_standard.md\nLaptops are refreshed every 48 months."
        ) in block.text
        assert "[3] Kestrel IT Equipment Standard | EQ-5.1" in block.text

    def test_the_question_is_delimited_and_comes_after_the_passages(self) -> None:
        prompt = grounded_prompt("How often?", PASSAGES, TEMPLATE)
        (block,) = prompt.messages[0].blocks
        assert isinstance(block, TextBlock)

        assert block.text.endswith(wrap_untrusted("How often?"))
        assert block.text.index("[3]") < block.text.index("<employee_message>")

    def test_template_requires_citations_and_the_not_found_sentence(self) -> None:
        assert "[n]" in TEMPLATE.text
        assert NOT_FOUND_ANSWER in TEMPLATE.text

    def test_prompt_records_the_template_version(self) -> None:
        prompt = grounded_prompt("q", PASSAGES, TEMPLATE)

        assert (prompt.template_id, prompt.template_version) == (TEMPLATE_ID, TEMPLATE.version)
        assert prompt.role == "conversation"


class TestCitations:
    def test_single_marker_maps_to_its_passage_with_full_lineage(self) -> None:
        citations, invalid = parse_citations("Every 48 months [1].", PASSAGES)

        assert citations == [
            Citation(
                number=1,
                chunk_id="equipment_standard.md#EQ-4.1#0",
                doc_id="KES-IT-EQ-001",
                title="Kestrel IT Equipment Standard",
                section_code="EQ-4.1",
                section_title="Laptop refresh cycle",
                version="3.1",
                effective_date="2026-07-01",
                source_file="equipment_standard.md",
            )
        ]
        assert invalid == []

    def test_listed_once_in_order_of_first_mention(self) -> None:
        citations, _ = parse_citations("A [2]. B [1]. Again [2].", PASSAGES)

        assert [c.number for c in citations] == [2, 1]

    def test_comma_lists_and_adjacent_markers(self) -> None:
        citations, _ = parse_citations("Both [1, 3] and also [2][3].", PASSAGES)

        assert [c.number for c in citations] == [1, 3, 2]

    def test_out_of_range_numbers_are_reported_and_dropped(self) -> None:
        citations, invalid = parse_citations("See [0], [2] and [7].", PASSAGES)

        assert [c.number for c in citations] == [2]
        assert invalid == [0, 7]

    def test_label_combines_code_and_title(self) -> None:
        (citation,), _ = parse_citations("[1]", PASSAGES)

        assert citation.label == "EQ-4.1 Laptop refresh cycle"


class TestNotFound:
    def test_the_exact_sentence_is_recognised(self) -> None:
        assert is_not_found(NOT_FOUND_ANSWER)
        assert not is_not_found("Laptops are refreshed every 48 months [1].")

    @pytest.mark.parametrize(
        "variant",
        [
            NOT_FOUND_ANSWER.replace("'", "’"),
            f'"{NOT_FOUND_ANSWER}"',
            f"  {NOT_FOUND_ANSWER.upper()}  ",
        ],
    )
    def test_tolerates_curly_quotes_wrapping_and_case(self, variant: str) -> None:
        assert is_not_found(variant)


class TestReadAnswer:
    def test_a_cited_answer(self) -> None:
        answer = read_answer("Every 48 months [1].", PASSAGES)

        assert [c.section_code for c in answer.citations] == ["EQ-4.1"]
        assert not answer.not_found and not answer.uncited

    def test_not_found_is_a_no_answer(self) -> None:
        answer = read_answer(NOT_FOUND_ANSWER, PASSAGES)

        assert answer.not_found and answer.no_answer

    def test_an_answer_without_valid_citations_is_ungrounded_and_a_no_answer(self) -> None:
        """Never guess: an uncited answer is treated as no answer (brief section 4.2)."""
        answer = read_answer("Probably every three years [9].", PASSAGES)

        assert answer.uncited and answer.no_answer
        assert answer.invalid_citations == (9,)

    def test_no_passages_means_no_answer_without_reading_the_text(self) -> None:
        assert read_answer("Anything [1].", []).no_answer
