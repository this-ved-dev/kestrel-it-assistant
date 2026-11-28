"""grounded_answer.v2: structured evidence from the model, checked in code (ADR 0012)."""

import json
from pathlib import Path

from kestrel.domain.prompts import TextBlock, wrap_untrusted
from kestrel.domain.retrieval import Candidate, Chunk
from kestrel.prompting import load_template
from kestrel.retrieval.generation import (
    EVIDENCE_SCHEMA,
    EVIDENCE_TEMPLATE_ID,
    NOT_FOUND_ANSWER,
    TEMPLATE_ID,
    evidence_prompt,
    passage_body,
    read_evidence,
)

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = load_template(ROOT / "prompts", EVIDENCE_TEMPLATE_ID)


def passage(code: str, title: str, text: str) -> Candidate:
    meta = {
        "doc_id": "KES-IT-EQ-001",
        "title": "Kestrel IT Equipment Standard",
        "section_code": code,
        "section_title": title,
        "version": "3.1",
        "effective_date": "2026-07-01",
        "source_file": "equipment_standard.md",
    }
    body = f"Kestrel IT Equipment Standard > {code} {title}\n{text}"
    return Candidate(Chunk(f"equipment_standard.md#{code}#0", body, meta), score=1.0)


PASSAGES = [
    passage("EQ-4.1", "Laptop refresh cycle", "Laptops are refreshed every 48 months (4 years)."),
    passage("EQ-6.1", "Cost tiers", "The exception threshold is $2,500."),
]


def reply(answerable: str = "yes", *statements: tuple[str, int, str]) -> str:
    return json.dumps(
        {
            "answerable": answerable,
            "statements": [{"text": t, "passage": n, "quote": q} for t, n, q in statements],
        }
    )


class TestPrompt:
    def test_is_a_new_version_with_its_own_template(self) -> None:
        assert EVIDENCE_TEMPLATE_ID == "grounded_answer.v3" != TEMPLATE_ID
        prompt = evidence_prompt("How often?", PASSAGES, TEMPLATE)

        assert (prompt.template_id, prompt.template_version) == (
            EVIDENCE_TEMPLATE_ID,
            TEMPLATE.version,
        )
        assert prompt.role == "conversation"

    def test_asks_for_the_evidence_schema(self) -> None:
        prompt = evidence_prompt("How often?", PASSAGES, TEMPLATE)

        assert prompt.output_schema == EVIDENCE_SCHEMA
        assert EVIDENCE_SCHEMA["required"] == ["answerable", "statements"]
        assert EVIDENCE_SCHEMA["additionalProperties"] is False

    def test_numbered_passages_then_the_delimited_question(self) -> None:
        (block,) = evidence_prompt("How often?", PASSAGES, TEMPLATE).messages[0].blocks
        assert isinstance(block, TextBlock)

        assert "[1] Kestrel IT Equipment Standard | EQ-4.1 Laptop refresh cycle" in block.text
        assert block.text.endswith(wrap_untrusted("How often?"))

    def test_the_template_explains_the_check(self) -> None:
        for word in ("answerable", "statements", "quote", "exactly"):
            assert word in TEMPLATE.text

    def test_v3_forbids_a_general_rule_for_a_group_the_passages_dont_mention(self) -> None:
        """H01 (ADR 0012, run 1): no general rule for a hidden group (executives)."""
        text = " ".join(TEMPLATE.text.split())

        assert "group" in text and "general rule" in text
        assert "executives" in text  # the worked example names the H01 case

    def test_earlier_versions_stay_loadable_for_comparison(self) -> None:
        for template_id in (TEMPLATE_ID, "grounded_answer.v2"):
            assert load_template(ROOT / "prompts", template_id).version != TEMPLATE.version


def test_passage_body_leaves_out_the_context_line() -> None:
    assert passage_body(PASSAGES[0]) == "Laptops are refreshed every 48 months (4 years)."


class TestReadEvidence:
    def test_verified_quotes_give_a_cited_answer(self) -> None:
        answer = read_evidence(
            reply(
                "yes",
                ("Laptops are refreshed every four years.", 1, "refreshed every 48 months"),
                ("Above $2,500 is reviewed.", 2, "The exception threshold is $2,500."),
            ),
            PASSAGES,
        )

        assert (
            answer.text
            == "Laptops are refreshed every four years. [1] Above $2,500 is reviewed. [2]"
        )
        assert [c.section_code for c in answer.citations] == ["EQ-4.1", "EQ-6.1"]
        assert not answer.no_answer and answer.problems == () and answer.model_answerable

    def test_answerable_no_gives_the_not_found_sentence(self) -> None:
        answer = read_evidence(reply("no"), PASSAGES)

        assert answer.text == NOT_FOUND_ANSWER
        assert answer.not_found and answer.no_answer and answer.citations == ()
        assert answer.model_answerable is False

    def test_a_fabricated_quote_gives_the_not_found_sentence(self) -> None:
        answer = read_evidence(
            reply("yes", ("Laptops last six years.", 1, "refreshed every 72 months")), PASSAGES
        )

        assert answer.text == NOT_FOUND_ANSWER and answer.no_answer
        assert answer.problems == ("quote_not_in_passage:1",)
        assert answer.model_answerable is True  # what the model claimed, kept for the trace

    def test_a_quote_from_the_header_line_is_not_evidence(self) -> None:
        answer = read_evidence(reply("yes", ("x", 1, "EQ-4.1 Laptop refresh cycle")), PASSAGES)

        assert answer.no_answer and answer.problems == ("quote_not_in_passage:1",)

    def test_malformed_output_gives_the_not_found_sentence(self) -> None:
        answer = read_evidence("Laptops are refreshed every 48 months [1].", PASSAGES)

        assert answer.text == NOT_FOUND_ANSWER and answer.no_answer
        assert answer.problems == ("malformed_output",) and answer.model_answerable is None

    def test_no_passages_means_not_found_whatever_the_model_says(self) -> None:
        answer = read_evidence(reply("yes", ("x", 1, "refreshed every 48 months")), [])

        assert answer.no_answer and answer.problems == ("passage_out_of_range:1",)
