"""The evidence check (ADR 0012): answer only when every quote is really in its passage."""

import json

import pytest

from kestrel.domain.evidence import (
    MIN_QUOTE_WORDS,
    EvidenceClaim,
    MalformedClaimError,
    evidence_problems,
    normalise,
    parse_claim,
    render_statements,
)
from kestrel.domain.retrieval import Statement

BODIES = (
    "Laptops are refreshed every 48 months (4 years), counted from the purchase date.",
    "| Category | Catalogue items | Maximum |\n|---|---|---|\n| Monitor | MON-27 | 2 |",
    "The exception threshold is $2,500. A request of exactly $2,500 is within tier B.",
)


def raw(answerable: str = "yes", *statements: dict[str, object]) -> str:
    return json.dumps({"answerable": answerable, "statements": list(statements)})


def stmt(passage: int, quote: str, text: str = "A statement.") -> dict[str, object]:
    return {"text": text, "passage": passage, "quote": quote}


def claim(*statements: Statement, answerable: bool = True) -> EvidenceClaim:
    return EvidenceClaim(answerable=answerable, statements=statements)


class TestParse:
    def test_a_well_formed_claim(self) -> None:
        parsed = parse_claim(raw("yes", stmt(1, "every 48 months", "Every four years.")))

        assert parsed == EvidenceClaim(
            True, (Statement("Every four years.", 1, "every 48 months"),)
        )

    def test_answerable_no(self) -> None:
        assert parse_claim(raw("no")) == EvidenceClaim(False, ())

    @pytest.mark.parametrize(
        "text",
        [
            "not json",
            "[]",
            json.dumps({"answerable": "maybe", "statements": []}),
            json.dumps({"answerable": True, "statements": []}),
            json.dumps({"answerable": "yes"}),
            json.dumps(
                {"answerable": "yes", "statements": [{"text": "x", "passage": "1", "quote": "q"}]}
            ),
            json.dumps(
                {"answerable": "yes", "statements": [{"text": "x", "passage": True, "quote": "q"}]}
            ),
            json.dumps({"answerable": "yes", "statements": [{"text": "x", "passage": 1}]}),
            json.dumps({"answerable": "yes", "statements": [], "extra": 1}),
            json.dumps({"answerable": "yes", "statements": ["x"]}),
        ],
    )
    def test_anything_else_is_malformed(self, text: str) -> None:
        with pytest.raises(MalformedClaimError):
            parse_claim(text)


class TestNormalise:
    def test_case_whitespace_quotes_dashes_and_table_pipes_are_ignored(self) -> None:
        assert normalise("  Monitor |  MON-27\n| 2 ") == "monitor mon-27 2"
        assert normalise("“IT’s” – x") == '"it\'s" - x'

    def test_words_and_numbers_are_kept(self) -> None:
        assert normalise("$2,500.") == "$2,500."


class TestProblems:
    def test_every_quote_found_means_no_problems(self) -> None:
        good = claim(
            Statement("Every four years.", 1, "refreshed every 48 months"),
            Statement("Two monitors.", 2, "Monitor | MON-27 | 2"),
        )

        assert evidence_problems(good, BODIES) == ()

    def test_the_model_saying_no_is_the_only_problem_reported(self) -> None:
        said_no = claim(Statement("x", 1, "refreshed every 48 months"), answerable=False)

        assert evidence_problems(said_no, BODIES) == ("model_not_answerable",)

    def test_answerable_without_statements(self) -> None:
        assert evidence_problems(claim(), BODIES) == ("no_statements",)

    def test_a_quote_from_another_passage_fails(self) -> None:
        wrong_passage = claim(Statement("x", 3, "refreshed every 48 months"))

        assert evidence_problems(wrong_passage, BODIES) == ("quote_not_in_passage:1",)

    def test_a_paraphrase_fails(self) -> None:
        paraphrase = claim(Statement("x", 1, "laptops get replaced every four years"))

        assert evidence_problems(paraphrase, BODIES) == ("quote_not_in_passage:1",)

    def test_one_bad_quote_fails_the_whole_answer(self) -> None:
        mixed = claim(
            Statement("ok", 1, "refreshed every 48 months"),
            Statement("made up", 3, "the threshold is $5,000"),
        )

        assert evidence_problems(mixed, BODIES) == ("quote_not_in_passage:2",)

    @pytest.mark.parametrize("number", [0, 4, -1])
    def test_a_passage_number_out_of_range(self, number: int) -> None:
        assert evidence_problems(claim(Statement("x", number, "every 48 months")), BODIES) == (
            "passage_out_of_range:1",
        )

    def test_a_quote_too_short_to_be_evidence(self) -> None:
        """A one-word quote like "monitor" is in almost every passage."""
        short = " ".join(["months"] * (MIN_QUOTE_WORDS - 1))

        assert evidence_problems(claim(Statement("x", 1, short)), BODIES) == ("quote_too_short:1",)
        assert MIN_QUOTE_WORDS == 3

    def test_an_empty_statement(self) -> None:
        assert evidence_problems(claim(Statement(" ", 1, "every 48 months")), BODIES) == (
            "empty_statement:1",
        )


def test_render_adds_one_marker_per_statement_and_strips_the_models_own() -> None:
    text = render_statements(
        (Statement("Every four years [3].", 1, "q"), Statement("Two monitors.", 2, "q"))
    )

    assert text == "Every four years. [1] Two monitors. [2]"
