"""What a model call costs, from four per-million-token prices (ADR 0004).

This figure is the source of truth for cost: it goes on the span (``kestrel.cost_usd``)
and into the decision ledger.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from kestrel.domain.llm import LLMResult


@dataclass(frozen=True)
class Prices:
    """USD per million tokens."""

    input: float
    output: float
    cache_write: float
    cache_read: float

    def __post_init__(self) -> None:
        for f in fields(self):
            if getattr(self, f.name) < 0:
                raise ValueError(f"price {f.name} can't be negative")


def cost_usd(result: LLMResult, prices: Prices) -> float:
    """Uncached input, cache writes, cache reads and output, each at its own price."""
    return (
        result.input_tokens * prices.input
        + result.output_tokens * prices.output
        + result.cache_write_tokens * prices.cache_write
        + result.cache_read_tokens * prices.cache_read
    ) / 1_000_000
