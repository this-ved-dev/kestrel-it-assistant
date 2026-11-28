"""Model call results and failures, shared by every model adapter (from Week 6's domain.py)."""

from __future__ import annotations

from dataclasses import dataclass

from kestrel.domain.prompts import Block, Json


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
        tool_calls: Tools the model asked to call (``stop_reason == "tool_use"``).
        assistant_blocks: The whole assistant turn, including thinking blocks, so a loop
            can replay it verbatim in the next request.
    """

    text: str
    model: str
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    request_id: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    assistant_blocks: tuple[Block, ...] = ()


class LLMError(Exception):
    """Base class for model failures the caller should handle instead of crashing on."""


class LLMRefusalError(LLMError):
    """The model declined to answer."""


class LLMTruncatedError(LLMError):
    """The answer hit the output token limit before finishing."""


class LLMUnavailableError(LLMError):
    """The model could not be called (bad credentials, network, throttling or provider error)."""


@dataclass(frozen=True)
class CallSettings:
    """Per-call model settings, resolved from the role by the model registry (ADR 0003).

    Attributes:
        deployment: The Foundry deployment name.
        effort: ``output_config.effort``; fixed per role, since changing it invalidates
            the messages cache (ADR 0003). None for a model that rejects it (Haiku 4.5).
        max_tokens: Output cap, including adaptive thinking.
    """

    deployment: str
    effort: str | None
    max_tokens: int


@dataclass(frozen=True)
class ToolCall:
    """A tool the model asked to call."""

    id: str
    name: str
    input: dict[str, Json]
