"""GroundedAnswerer: retrieve, ask once, answer only with checked evidence (ADR 0012)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.adapters.keyword.substring import SubstringKeywordIndex
from kestrel.adapters.memory.records import InMemoryEmployeeDirectory, InMemoryEntitlementCatalog
from kestrel.adapters.memory.vector_store import InMemoryVectorStore
from kestrel.data.dataset import load_dataset
from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMRefusalError
from kestrel.domain.prompts import Prompt, TextBlock
from kestrel.prompting import load_template
from kestrel.retrieval.answering import GroundedAnswerer
from kestrel.retrieval.corpus import load_documents, quarantine_superseded
from kestrel.retrieval.generation import EVIDENCE_TEMPLATE_ID, NOT_FOUND_ANSWER
from kestrel.retrieval.indexing import sync_index
from kestrel.retrieval.profiles import load_profiles
from kestrel.retrieval.retriever import HybridPolicyRetriever
from tests.factories import entitlements
from tests.fakes import HashingEmbedder, OverlapReranker

ROOT = Path(__file__).resolve().parents[2]
CALL = CallSettings("claude-sonnet-5-5", "low", 2048)
PRICES = Prices(input=2.0, output=10.0, cache_write=2.5, cache_read=0.1)
TEMPLATE = load_template(ROOT / "prompts", EVIDENCE_TEMPLATE_ID)
KEY = ("conversation", EVIDENCE_TEMPLATE_ID)


@pytest.fixture(scope="module")
def retriever() -> HybridPolicyRetriever:
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    embedder, store, keyword = HashingEmbedder(), InMemoryVectorStore(), SubstringKeywordIndex()
    keyword.index(sync_index(kept, embedder, store).chunks)
    return HybridPolicyRetriever(
        directory=InMemoryEmployeeDirectory(load_dataset(ROOT / "data" / "seed").employees),
        catalog=InMemoryEntitlementCatalog(entitlements()),
        embedder=embedder,
        store=store,
        keyword_index=keyword,
        reranker=OverlapReranker(),
        profiles=load_profiles(ROOT / "config" / "retrieval_profiles.yaml"),
    )


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def answerer(retriever: HybridPolicyRetriever, model: FakeModel) -> GroundedAnswerer:
    return GroundedAnswerer(
        retriever=retriever, provider=model, call=CALL, prices=PRICES, template=TEMPLATE
    )


def evidence(answerable: str = "yes", *statements: tuple[str, int, str]) -> FakeReply:
    payload = {
        "answerable": answerable,
        "statements": [{"text": t, "passage": n, "quote": q} for t, n, q in statements],
    }
    return FakeReply(json.dumps(payload))


def quote_passage_one(prompt: Prompt) -> str:
    """Reply with a real quote: the first six words of passage [1]'s text."""
    (block,) = prompt.messages[0].blocks
    assert isinstance(block, TextBlock)
    body = block.text.split("[1] ", 1)[1].split("\n", 1)[1]
    quote = " ".join(body.split()[:6])
    statement = {"text": "From the policy.", "passage": 1, "quote": quote}
    return json.dumps({"answerable": "yes", "statements": [statement]})


class TestAnswered:
    def test_checked_evidence_gives_a_cited_answer(
        self, answerer: GroundedAnswerer, model: FakeModel
    ) -> None:
        model.responder = quote_passage_one

        outcome = answerer.answer("How often are laptops refreshed?", "KES-1001", "policy_all")

        assert outcome.answered and outcome.refusal is None
        assert outcome.answer.text == "From the policy. [1]"
        assert (
            outcome.answer.citations[0].section_code
            == outcome.retrieval.passages[0].chunk.section_code
        )
        assert outcome.llm is not None and outcome.cost_usd > 0

    def test_uses_the_conversation_role_settings_and_the_v2_prompt(
        self, answerer: GroundedAnswerer, model: FakeModel
    ) -> None:
        model.script(*KEY, evidence("no"))

        answerer.answer("laptop refresh", "KES-1001", "policy_all")

        (call,) = model.calls
        assert call.call == CALL
        assert call.prompt.template_id == EVIDENCE_TEMPLATE_ID
        assert call.prompt.output_schema is not None


class TestRefused:
    def test_unsupported_retrieval_never_calls_the_model(
        self, answerer: GroundedAnswerer, model: FakeModel
    ) -> None:
        outcome = answerer.answer("laptop refresh", "KES-9999", "policy_all")

        assert model.calls == []
        assert outcome.refusal == "retrieval_unknown_employee"
        assert outcome.answer.text == NOT_FOUND_ANSWER and outcome.cost_usd == 0

    def test_the_model_saying_no(self, answerer: GroundedAnswerer, model: FakeModel) -> None:
        model.script(*KEY, evidence("no"))

        outcome = answerer.answer("laptop refresh", "KES-1001", "policy_all")

        assert not outcome.answered and outcome.refusal == "model_not_answerable"
        assert outcome.answer.text == NOT_FOUND_ANSWER

    def test_a_fabricated_quote(self, answerer: GroundedAnswerer, model: FakeModel) -> None:
        model.script(
            *KEY, evidence("yes", ("Six years.", 1, "laptops are refreshed every 72 months"))
        )

        outcome = answerer.answer("laptop refresh", "KES-1001", "policy_all")

        assert outcome.refusal == "evidence_failed"
        assert outcome.answer.problems == ("quote_not_in_passage:1",)

    def test_malformed_output(self, answerer: GroundedAnswerer, model: FakeModel) -> None:
        model.script(*KEY, FakeReply("Laptops are refreshed every 48 months [1]."))

        assert (
            answerer.answer("laptop refresh", "KES-1001", "policy_all").refusal
            == "malformed_output"
        )

    def test_a_model_error(self, answerer: GroundedAnswerer, model: FakeModel) -> None:
        model.script(*KEY, LLMRefusalError("declined"))

        outcome = answerer.answer("laptop refresh", "KES-1001", "policy_all")

        assert outcome.refusal == "model_error" and outcome.answer.text == NOT_FOUND_ANSWER
