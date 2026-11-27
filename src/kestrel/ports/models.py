"""The ModelProvider port: one model call from a laid-out prompt."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from kestrel.domain.llm import CallSettings, LLMResult
from kestrel.domain.prompts import Prompt


@runtime_checkable
class ModelProvider(Protocol):
    """Sends a prompt to a model and returns its answer, tool calls and usage."""

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Make one call.

        Raises:
            LLMRefusalError: The model declined.
            LLMTruncatedError: The answer hit ``call.max_tokens``.
            LLMUnavailableError: The model couldn't be called, or returned nothing usable.
        """
        ...
