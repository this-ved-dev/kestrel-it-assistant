"""Claude through the Anthropic Python SDK on Microsoft Foundry (ported from Week 6).

Claude Sonnet 5.5 request rules this adapter follows (unchanged from Week 6):

- ``output_config.effort`` is set explicitly.
- ``thinking`` is omitted, so thinking stays adaptive; ``{"type": "disabled"}`` is rejected.
- No ``temperature``/``top_p``: non-default sampling values are rejected.
- No assistant prefill; ``max_tokens`` leaves room for adaptive thinking.
- The response may contain ``thinking`` blocks, so only ``text`` blocks are returned.

Added for this project: ``cache_system=True`` sends the system prompt as one text block
with ``cache_control``, and the cache token counts are returned with the usage.
"""

from __future__ import annotations

from typing import Any

import anthropic

from kestrel.domain.llm import (
    LLMRefusalError,
    LLMResult,
    LLMTruncatedError,
    LLMUnavailableError,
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
        try:
            response = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system_param,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": self._effort},
            )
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

        if response.stop_reason == "refusal":
            raise LLMRefusalError("The model declined to answer this request.")
        if response.stop_reason == "max_tokens":
            raise LLMTruncatedError("The answer was cut off at the output token limit.")

        text = "".join(block.text for block in response.content if block.type == "text")
        if not text.strip():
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
        )


def _request_id(error: anthropic.APIStatusError) -> str:
    """The provider's request ID for an error response, or ``"n/a"``."""
    return error.response.headers.get("request-id") or "n/a"
