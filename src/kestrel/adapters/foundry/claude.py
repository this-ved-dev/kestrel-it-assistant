"""Claude through the Anthropic Python SDK on Microsoft Foundry (ported from Week 6).

Claude Sonnet 5.5 request rules this adapter follows (unchanged from Week 6):

- ``output_config.effort`` is set explicitly, except for models that reject it (Haiku 4.5,
  whose :class:`CallSettings` carry ``effort=None``; ADR 0003).
- ``thinking`` is omitted, so thinking stays adaptive; ``{"type": "disabled"}`` is rejected.
- No ``temperature``/``top_p``: non-default sampling values are rejected.
- No assistant prefill; ``max_tokens`` leaves room for adaptive thinking.
- The response may contain ``thinking`` blocks, so only ``text`` blocks are returned.

Added for this project:

- ``cache_system=True`` sends the system prompt as one text block with ``cache_control``,
  and the cache token counts are returned with the usage.
- :class:`FoundryModelProvider`, the ModelProvider port, renders the cache-aware prompt
  layout (ADR 0003) and returns tool calls plus the whole assistant turn for replay.
"""

from __future__ import annotations

from typing import Any

import anthropic

from kestrel.domain.llm import (
    CallSettings,
    LLMRefusalError,
    LLMResult,
    LLMTruncatedError,
    LLMUnavailableError,
    ToolCall,
)
from kestrel.domain.prompts import (
    Block,
    Prompt,
    ProviderBlock,
    TextBlock,
    ToolUseBlock,
    block_json,
    message_json,
    tool_json,
)


class ClaudeFoundryModel:
    """Calls Claude via any Anthropic SDK client exposing ``messages.create``.

    The client is injected, so the composition root picks the platform (``AnthropicFoundry``)
    and tests pass a stub. The SDK already retries 429 and 5xx responses.
    """

    def __init__(
        self,
        client: Any,
        model: str,
        effort: str = "low",
        max_tokens: int = 16000,
    ) -> None:
        """Configure the adapter.

        Args:
            client: An ``anthropic.Anthropic``-compatible client, e.g. ``AnthropicFoundry()``.
            model: The Foundry deployment name.
            effort: ``output_config.effort`` level.
            max_tokens: Output cap, including adaptive thinking.
        """
        self._client = client
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens

    def complete(self, system: str, user: str, *, cache_system: bool = False) -> LLMResult:
        """Send one single-turn request and return the answer text with usage data.

        Args:
            system: System prompt.
            user: User message.
            cache_system: Mark the system prompt as a prompt-cache breakpoint.

        Raises:
            LLMUnavailableError: Credentials rejected, timeout, rate limit, network failure,
                provider error, or a response with no answer text.
            LLMRefusalError: The model declined to answer.
            LLMTruncatedError: The answer hit ``max_tokens``.
        """
        system_param: Any = (
            [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
            if cache_system
            else system
        )
        return _send(
            self._client,
            model=self._model,
            max_tokens=self._max_tokens,
            system=system_param,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": self._effort},
        )


def foundry_provider(
    *, api_key: str, resource: str, timeout_s: float, max_retries: int
) -> FoundryModelProvider:
    """A provider over ``AnthropicFoundry``.

    The composition root reads the credentials and passes them straight through; only the
    SDK client keeps them. ``timeout_s`` bounds each request (the SDK's default is 10
    minutes) and ``max_retries`` its retries.
    """
    return FoundryModelProvider(
        anthropic.AnthropicFoundry(
            api_key=api_key, resource=resource, timeout=timeout_s, max_retries=max_retries
        )
    )


class FoundryModelProvider:
    """The ModelProvider port over the Anthropic SDK: renders a :class:`Prompt` per ADR 0003.

    One client serves every deployment; the role's :class:`CallSettings` pick the
    deployment, effort and output cap per call. Tools are sent ``strict`` with
    ``tool_choice`` left at its default (``auto``); structured output uses
    ``output_config.format``. Both follow the Sonnet 5.5 rules above.
    """

    def __init__(self, client: Any) -> None:
        """Wrap an ``anthropic.Anthropic``-compatible client, e.g. ``AnthropicFoundry()``."""
        self._client = client

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Send the prompt; raise the same errors as :meth:`ClaudeFoundryModel.complete`."""
        output_config: dict[str, Any] = {}
        if call.effort is not None:
            output_config["effort"] = call.effort
        if prompt.output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": prompt.output_schema}
        kwargs: dict[str, Any] = {
            "model": call.deployment,
            "max_tokens": call.max_tokens,
            "system": [block_json(b) for b in prompt.system],
            "messages": [message_json(m) for m in prompt.messages],
        }
        if output_config:
            kwargs["output_config"] = output_config
        if prompt.tools:
            kwargs["tools"] = [tool_json(t) for t in prompt.tools]
        return _send(self._client, **kwargs)


def _send(client: Any, **kwargs: Any) -> LLMResult:
    """Call ``messages.create`` and map every failure to an :class:`LLMError`."""
    try:
        response = client.messages.create(**kwargs)
    except anthropic.AuthenticationError as exc:
        raise LLMUnavailableError(
            "Foundry rejected the credentials; check ANTHROPIC_FOUNDRY_API_KEY."
        ) from exc
    except anthropic.APITimeoutError as exc:  # subclass of APIConnectionError: catch first
        raise LLMUnavailableError("The model took too long to answer; try again.") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMUnavailableError(
            "Could not reach the Foundry endpoint; check ANTHROPIC_FOUNDRY_RESOURCE "
            "and your network."
        ) from exc
    except anthropic.RateLimitError as exc:
        raise LLMUnavailableError(
            f"The model is busy (HTTP 429, request {_request_id(exc)}); try again shortly."
        ) from exc
    except anthropic.APIStatusError as exc:
        raise LLMUnavailableError(
            f"Foundry returned HTTP {exc.status_code} (request {_request_id(exc)})."
        ) from exc
    return _parse(response)


def _parse(response: Any) -> LLMResult:
    """Text from ``text`` blocks only; tool calls; the whole turn kept for replay."""
    if response.stop_reason == "refusal":
        raise LLMRefusalError("The model declined to answer this request.")
    if response.stop_reason == "max_tokens":
        raise LLMTruncatedError("The answer was cut off at the output token limit.")

    text = "".join(block.text for block in response.content if block.type == "text")
    tool_calls = tuple(
        ToolCall(block.id, block.name, dict(block.input))
        for block in response.content
        if block.type == "tool_use"
    )
    if not text.strip() and not tool_calls:
        raise LLMUnavailableError("The model returned no answer text; try again.")
    usage = response.usage
    return LLMResult(
        text=text,
        model=response.model,
        stop_reason=response.stop_reason,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_write_tokens=getattr(usage, "cache_creation_input_tokens", None) or 0,
        cache_read_tokens=getattr(usage, "cache_read_input_tokens", None) or 0,
        request_id=getattr(response, "_request_id", None),
        tool_calls=tool_calls,
        assistant_blocks=tuple(_replay_block(b) for b in response.content),
    )


def _replay_block(block: Any) -> Block:
    """A response block as a domain block that can be sent back unchanged."""
    if block.type == "text":
        return TextBlock(block.text)
    if block.type == "tool_use":
        return ToolUseBlock(block.id, block.name, dict(block.input))
    dumped = block.model_dump(exclude_none=True) if hasattr(block, "model_dump") else vars(block)
    return ProviderBlock(dict(dumped))


def _request_id(error: anthropic.APIStatusError) -> str:
    """The provider's request ID for an error response, or ``"n/a"``."""
    return error.response.headers.get("request-id") or "n/a"
