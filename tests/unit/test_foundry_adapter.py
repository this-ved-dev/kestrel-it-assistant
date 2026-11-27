"""ClaudeFoundryModel against a stubbed SDK client (ported from Week 6's test_llm_adapters.py).

Week 6 behaviour kept: Sonnet 5.5 request rules, text-only answers and error mapping.
Added: cache_control on the system prompt, and cache token usage in the result.
"""

from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from kestrel.adapters.foundry.claude import ClaudeFoundryModel
from kestrel.domain.llm import LLMRefusalError, LLMTruncatedError, LLMUnavailableError


class StubMessages:
    """Records ``create`` kwargs and returns (or raises) a canned outcome."""

    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.kwargs: dict = {}

    def create(self, **kwargs):
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def usage(**overrides) -> SimpleNamespace:
    values = {
        "input_tokens": 1200,
        "output_tokens": 40,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def response(stop_reason: str = "end_turn", *blocks, **usage_overrides) -> SimpleNamespace:
    blocks = blocks or (
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text="You can have two monitors "),
        SimpleNamespace(type="text", text="[1]."),
    )
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        model="claude-sonnet-5-5",
        usage=usage(**usage_overrides),
        _request_id="req_123",
    )


def model(outcome, **kwargs) -> tuple[ClaudeFoundryModel, StubMessages]:
    messages = StubMessages(outcome)
    return ClaudeFoundryModel(
        SimpleNamespace(messages=messages), model="claude-sonnet-5-5", **kwargs
    ), messages


REQUEST = httpx2.Request("POST", "https://example-resource.services.ai.azure.com/anthropic/")


def test_sends_a_sonnet_5_5_compatible_request() -> None:
    llm, messages = model(response())

    llm.complete("SYSTEM", "USER")

    # Week 6 rules: explicit effort, no thinking / temperature / top_p, no prefill.
    assert messages.kwargs == {
        "model": "claude-sonnet-5-5",
        "max_tokens": 16000,
        "system": "SYSTEM",
        "messages": [{"role": "user", "content": "USER"}],
        "output_config": {"effort": "low"},
    }


def test_cached_system_prompt_is_sent_as_a_block_with_cache_control() -> None:
    llm, messages = model(response())

    llm.complete("SYSTEM", "USER", cache_system=True)

    assert messages.kwargs["system"] == [
        {"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}
    ]


def test_returns_only_text_blocks_and_usage_including_cache_tokens() -> None:
    llm, _ = model(response(cache_creation_input_tokens=900, cache_read_input_tokens=300))

    result = llm.complete("s", "u")

    assert result.text == "You can have two monitors [1]."
    assert (result.input_tokens, result.output_tokens) == (1200, 40)
    assert (result.cache_write_tokens, result.cache_read_tokens) == (900, 300)
    assert (result.model, result.stop_reason, result.request_id) == (
        "claude-sonnet-5-5",
        "end_turn",
        "req_123",
    )


def test_missing_cache_usage_fields_count_as_zero() -> None:
    reply = response()
    reply.usage = SimpleNamespace(input_tokens=10, output_tokens=2)
    llm, _ = model(reply)

    result = llm.complete("s", "u")

    assert (result.cache_write_tokens, result.cache_read_tokens) == (0, 0)


def test_refusal_raises() -> None:
    llm, _ = model(response("refusal", SimpleNamespace(type="text", text="")))
    with pytest.raises(LLMRefusalError):
        llm.complete("s", "u")


def test_truncation_raises() -> None:
    llm, _ = model(response("max_tokens"))
    with pytest.raises(LLMTruncatedError):
        llm.complete("s", "u")


def test_rejected_key_becomes_a_clear_unavailable_error() -> None:
    error = anthropic.AuthenticationError(
        "invalid key", response=httpx2.Response(401, request=REQUEST), body=None
    )
    llm, _ = model(error)
    with pytest.raises(LLMUnavailableError, match="ANTHROPIC_FOUNDRY_API_KEY"):
        llm.complete("s", "u")


def test_network_failure_becomes_an_unavailable_error() -> None:
    llm, _ = model(anthropic.APIConnectionError(request=REQUEST))
    with pytest.raises(LLMUnavailableError, match="reach"):
        llm.complete("s", "u")


def test_other_http_errors_report_the_status() -> None:
    error = anthropic.InternalServerError(
        "boom", response=httpx2.Response(500, request=REQUEST), body=None
    )
    llm, _ = model(error)
    with pytest.raises(LLMUnavailableError, match="500"):
        llm.complete("s", "u")


def test_timeout_is_reported_as_slow_not_unreachable() -> None:
    llm, _ = model(anthropic.APITimeoutError(request=REQUEST))
    with pytest.raises(LLMUnavailableError, match="too long"):
        llm.complete("s", "u")


def test_rate_limit_says_busy_and_keeps_the_request_id() -> None:
    error = anthropic.RateLimitError(
        "slow down",
        response=httpx2.Response(429, request=REQUEST, headers={"request-id": "req_9"}),
        body=None,
    )
    llm, _ = model(error)
    with pytest.raises(LLMUnavailableError, match="busy.*req_9"):
        llm.complete("s", "u")


def test_a_response_without_text_is_an_error_not_a_blank_answer() -> None:
    llm, _ = model(response("end_turn", SimpleNamespace(type="thinking", thinking="")))
    with pytest.raises(LLMUnavailableError, match="no answer text"):
        llm.complete("s", "u")


def test_effort_and_max_tokens_are_configurable() -> None:
    llm, messages = model(response(), effort="medium", max_tokens=2000)

    llm.complete("s", "u")

    assert messages.kwargs["max_tokens"] == 2000
    assert messages.kwargs["output_config"] == {"effort": "medium"}
