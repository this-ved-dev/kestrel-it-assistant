"""Model call results and failures, shared by every model adapter (from Week 6's domain.py)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LLMResult:
    """Text and usage data from one model call.

    Attributes:
        text: The answer text (model reasoning excluded).
        model: Model name reported by the provider.
        stop_reason: Why generation stopped, e.g. ``"end_turn"``.
        input_tokens: Uncached prompt tokens billed at the input price.
        output_tokens: Completion tokens billed, including adaptive thinking.
        cache_write_tokens: Prompt tokens written to the prompt cache this call.
        cache_read_tokens: Prompt tokens served from the prompt cache this call.
        request_id: Provider request ID, or ``None`` if unavailable.
    """

    text: str
    model: str
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    request_id: str | None = None


class LLMError(Exception):
    """Base class for model failures the caller should handle instead of crashing on."""


class LLMRefusalError(LLMError):
    """The model declined to answer."""


class LLMTruncatedError(LLMError):
    """The answer hit the output token limit before finishing."""


class LLMUnavailableError(LLMError):
    """The model could not be called (bad credentials, network, throttling or provider error)."""
