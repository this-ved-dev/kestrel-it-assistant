"""The answerability set and its scoring (ADR 0012). The frozen golden set is not involved."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from kestrel.config import Settings
from kestrel.data.dataset import load_dataset
from kestrel.domain.access import access_filter
from kestrel.domain.cost import Prices
from kestrel.domain.prompts import PromptTemplate
from kestrel.domain.retrieval import (
    Candidate,
    Chunk,
    Citation,
    GroundedAnswer,
    RetrievalResult,
)
from kestrel.evaluation.answerability import (
    CATEGORIES,
    Question,
    eager_responder,
    estimate_cost,
    fabricating_responder,
    load_questions,
    parse_questions,
    run,
    score,
    summarise,
)
from kestrel.factory import build_container
from kestrel.retrieval.answering import AnswerOutcome
from kestrel.retrieval.chunking import chunk_document
from kestrel.retrieval.corpus import load_documents, quarantine_superseded
from kestrel.retrieval.generation import NOT_FOUND_ANSWER, evidence_prompt, read_evidence
from kestrel.retrieval.profiles import load_profiles
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "eval" / "answerability" / "questions.yaml"
QUESTIONS = load_questions(PATH)
OFFLINE = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RECORDS": "memory",
    "KESTREL_VECTOR_STORE": "memory",
    "KESTREL_RETRIEVAL_MODELS": "fake",
}


def raw() -> dict[str, Any]:
    return yaml.safe_load(PATH.read_text())


class TestTheCommittedSet:
    def test_about_sixty_questions_with_unique_ids(self) -> None:
        assert 60 <= len(QUESTIONS) <= 70
        assert len({q.id for q in QUESTIONS}) == len(QUESTIONS)

    def test_every_category_is_well_represented(self) -> None:
        counts = {c: sum(q.category == c for q in QUESTIONS) for c in CATEGORIES}

        assert counts["answerable"] >= 25
        assert counts["off_topic"] >= 10
        assert counts["near_miss"] >= 8
        assert counts["scope_boundary"] >= 3
        assert counts["hidden"] >= 6
        assert any("PTO" in q.question for q in QUESTIONS if q.category == "near_miss")

    def test_employees_and_profiles_exist(self) -> None:
        employees = {e.employee_id for e in load_dataset(ROOT / "data" / "seed").employees}
        profiles = load_profiles(ROOT / "config" / "retrieval_profiles.yaml")

        assert {q.employee for q in QUESTIONS} <= employees
        assert {q.profile for q in QUESTIONS} <= set(profiles)

    def test_expected_sections_are_visible_and_hidden_ones_are_not(self) -> None:
        """Labels match the access rules, so a wrong label can't masquerade as a leak."""
        data = load_dataset(ROOT / "data" / "seed")
        profiles = load_profiles(ROOT / "config" / "retrieval_profiles.yaml")
        kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
        chunks = [c for d in kept for c in chunk_document(d)]
        all_codes = {c.section_code for c in chunks}
        for q in QUESTIONS:
            allowed = access_filter(data.employee(q.employee), entitlements(), profiles[q.profile])
            visible = {c.section_code for c in chunks if allowed.allows(c)}
            assert set(q.sections) <= visible, q.id
            assert set(q.hidden) <= all_codes - visible, q.id

    def test_the_golden_set_is_untouched(self) -> None:
        assert not str(PATH.relative_to(ROOT)).startswith("eval/golden")


class TestValidation:
    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"category": "nonsense"}, "category"),
            ({"expect": "maybe"}, "expect"),
            ({"sections": []}, "sections"),
            ({"profile": ""}, "profile"),
        ],
    )
    def test_bad_entries_name_the_question(self, change: dict[str, Any], message: str) -> None:
        data = raw()
        data["questions"][0].update(change)

        with pytest.raises(ValueError, match=f"A01.*{message}"):
            parse_questions(data)

    def test_refusals_carry_no_expected_sections(self) -> None:
        data = raw()
        data["questions"][30]["sections"] = ["EQ-4.1"]

        with pytest.raises(ValueError, match="O01.*sections"):
            parse_questions(data)

    def test_hidden_questions_name_what_is_hidden(self) -> None:
        data = raw()
        hidden = next(q for q in data["questions"] if q["category"] == "hidden")
        hidden["hidden"] = []

        with pytest.raises(ValueError, match=f"{hidden['id']}.*hidden"):
            parse_questions(data)

    def test_duplicate_ids(self) -> None:
        data = raw()
        data["questions"][1]["id"] = "A01"

        with pytest.raises(ValueError, match="duplicate.*A01"):
            parse_questions(data)


def candidate(code: str) -> Candidate:
    return Candidate(Chunk(f"f#{code}#0", "ctx\nbody", {"section_code": code}), score=1.0)


def citation(code: str) -> Citation:
    return Citation(1, f"f#{code}#0", "D", "T", code, "S", "1", "2026-01-01", "f")


def outcome(
    *, cited: tuple[str, ...] = (), seen: tuple[str, ...] = (), refusal: str | None = None
) -> AnswerOutcome:
    answer = GroundedAnswer(
        text=NOT_FOUND_ANSWER if refusal else "x [1]",
        citations=tuple(citation(c) for c in cited),
        invalid_citations=(),
        not_found=refusal is not None,
        uncited=False,
    )
    retrieval = RetrievalResult(tuple(candidate(c) for c in seen), True, None, "standard")
    return AnswerOutcome(
        answer=answer, retrieval=retrieval, refusal=refusal, llm=None, cost_usd=0.0
    )


def q(
    expect: str,
    sections: tuple[str, ...] = (),
    hidden: tuple[str, ...] = (),
    category: str = "answerable",
) -> Question:
    return Question("Q1", category, "KES-1001", "policy_all", "?", expect, sections, hidden)


class TestScore:
    def test_correct_answer(self) -> None:
        assert (
            score(q("answer", ("EQ-4.1",)), outcome(cited=("EQ-4.1",), seen=("EQ-4.1",)))
            == "correct_answer"
        )

    def test_answered_from_the_wrong_section_is_misgrounded(self) -> None:
        assert score(q("answer", ("EQ-4.1",)), outcome(cited=("EQ-6.1",))) == "misgrounded"

    def test_wrong_refusal(self) -> None:
        assert (
            score(q("answer", ("EQ-4.1",)), outcome(refusal="model_not_answerable"))
            == "wrong_refusal"
        )

    def test_wrong_answer(self) -> None:
        assert (
            score(q("refuse", category="off_topic"), outcome(cited=("EQ-4.1",))) == "wrong_answer"
        )

    def test_correct_refusal(self) -> None:
        assert (
            score(q("refuse", category="off_topic"), outcome(refusal="retrieval_below_threshold"))
            == "correct_refusal"
        )

    @pytest.mark.parametrize("answered", [True, False])
    def test_either_accepts_a_refusal_or_an_answer_from_the_named_section(
        self, answered: bool
    ) -> None:
        question = q("either", ("EQ-1.1",), category="scope_boundary")
        result = outcome(cited=("EQ-1.1",)) if answered else outcome(refusal="model_not_answerable")

        assert score(question, result) == ("correct_answer" if answered else "correct_refusal")

    def test_retrieving_a_hidden_section_is_a_leak_even_when_refused(self) -> None:
        question = q("refuse", hidden=("EX-1.2",), category="hidden")

        assert score(question, outcome(seen=("EX-1.2",), refusal="model_not_answerable")) == "leak"


class TestFakeResponders:
    """The offline modes stand in for two failure-prone models; neither measures judgement."""

    def passages(self) -> list[Candidate]:
        body = (
            "Kestrel > EQ-4.1 Laptop refresh cycle\n"
            "Laptops are refreshed every 48 months. More text."
        )
        meta = {"section_code": "EQ-4.1", "section_title": "Laptop refresh cycle"}
        return [Candidate(Chunk("f#EQ-4.1#0", body, meta), score=1.0)]

    def prompt(self):  # type: ignore[no-untyped-def]
        return evidence_prompt(
            "How often?", self.passages(), PromptTemplate("grounded_answer.v2", "t")
        )

    def test_eager_always_answers_with_a_real_quote_from_passage_one(self) -> None:
        reply = eager_responder(self.prompt())

        assert json.loads(reply)["answerable"] == "yes"
        assert not read_evidence(reply, self.passages()).no_answer

    def test_fabricating_answers_with_a_quote_that_is_not_there(self) -> None:
        reply = fabricating_responder(self.prompt())

        answer = read_evidence(reply, self.passages())
        assert json.loads(reply)["answerable"] == "yes" and answer.no_answer
        assert answer.problems == ("quote_not_in_passage:1",)


def test_run_and_summarise_offline(tmp_path: Path) -> None:
    settings = Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE}, ROOT)

    with build_container(settings, environ={}, fake_responder=fabricating_responder) as c:
        rows = run(c.answerer, QUESTIONS[:12])

    summary = summarise(rows)
    assert summary["total"] == 12
    assert sum(summary["verdicts"].values()) == 12
    assert summary["verdicts"].get("wrong_answer", 0) == 0  # every fabricated quote is caught
    assert set(summary["refusals"]) <= {
        "evidence_failed",
        "retrieval_below_threshold",
        "retrieval_no_passages",
    }
    assert {"id", "category", "verdict", "refusal", "cited", "top_score"} <= set(summary["rows"][0])


def test_estimate_cost_prices_the_calls_that_would_be_made() -> None:
    prices = Prices(input=2.0, output=10.0, cache_write=2.5, cache_read=0.1)
    prompt = evidence_prompt("q", [], PromptTemplate("grounded_answer.v2", "x" * 4000))

    estimate = estimate_cost([prompt, prompt], prices, output_tokens=(200, 800))

    assert estimate.calls == 2
    assert estimate.input_tokens >= 2000
    assert estimate.low_usd == pytest.approx((estimate.input_tokens * 2 + 400 * 10) / 1e6)
    assert estimate.high_usd == pytest.approx((estimate.input_tokens * 2 + 1600 * 10) / 1e6)
