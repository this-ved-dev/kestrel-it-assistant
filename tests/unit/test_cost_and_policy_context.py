"""Cost from the four prices (ADR 0003), and policy context per visibility class."""

from pathlib import Path

import pytest

from kestrel.domain.cost import Prices, cost_usd
from kestrel.domain.llm import LLMResult
from kestrel.domain.policy_context import policy_context
from kestrel.domain.policy_docs import Document
from kestrel.retrieval.corpus import load_documents, quarantine_superseded

ROOT = Path(__file__).resolve().parents[2]
SONNET = Prices(input=2.00, output=10.00, cache_write=2.50, cache_read=0.10)


def result(**tokens: int) -> LLMResult:
    values = {"input_tokens": 0, "output_tokens": 0} | tokens
    return LLMResult(text="x", model="m", stop_reason="end_turn", **values)


class TestCost:
    def test_each_token_kind_is_priced_separately(self) -> None:
        r = result(input_tokens=1_000, output_tokens=500, cache_write_tokens=3_000)

        assert cost_usd(r, SONNET) == pytest.approx(0.002 + 0.005 + 0.0075)

    def test_cache_reads_are_twenty_times_cheaper_than_input(self) -> None:
        uncached = cost_usd(result(input_tokens=10_000), SONNET)
        cached = cost_usd(result(cache_read_tokens=10_000), SONNET)

        assert cached == pytest.approx(uncached / 20)

    def test_m0_smoke_cost_reproduces(self) -> None:
        """M0's second caching call: 3,030 tokens read from the cache."""
        r = result(input_tokens=12, output_tokens=60, cache_read_tokens=3_030)

        assert cost_usd(r, SONNET) == pytest.approx((12 * 2 + 60 * 10 + 3030 * 0.10) / 1e6)

    def test_negative_prices_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="negative"):
            Prices(input=-1, output=0, cache_write=0, cache_read=0)


@pytest.fixture(scope="module")
def documents() -> list[Document]:
    kept, _ = quarantine_superseded(load_documents(ROOT / "policy"))
    return kept


class TestPolicyContext:
    def test_standard_class_never_sees_the_executive_standard(
        self, documents: list[Document]
    ) -> None:
        text = policy_context(documents, grants=("all",))

        assert "EX-1.1" not in text and "EX-1.2" not in text
        assert "EQ-4.1" in text

    def test_executive_class_gets_both_standards(self, documents: list[Document]) -> None:
        text = policy_context(documents, grants=("all", "executive"))

        assert "EX-1.2" in text and "EQ-4.1" in text

    def test_deterministic_whatever_the_input_order(self, documents: list[Document]) -> None:
        grants = ("all", "executive")

        assert policy_context(documents, grants) == policy_context(
            list(reversed(documents)), grants
        )

    def test_sections_keep_their_scope_and_ids(self, documents: list[Document]) -> None:
        text = policy_context(documents, grants=("all",))

        assert "## EQ-8.2 " in text
        assert "Applies to locations: dublin" in text
        assert "Revision History" not in text

    def test_long_enough_to_cache(self, documents: list[Document]) -> None:
        """The cache ignores prefixes under 512 tokens (about 2,000 characters)."""
        assert len(policy_context(documents, grants=("all",))) > 4 * 512
