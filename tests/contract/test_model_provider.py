"""ModelProvider contract: the fake and the Foundry adapter behave the same to callers.

Each harness scripts the provider's next reply in its own way (a queued reply for the fake,
a stubbed SDK response for Foundry); the assertions are shared. The cassette harness records
each call through a fake, then answers it from a fresh replay-only cassette read from disk.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kestrel.adapters.cassette.model import CassetteModel
from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.adapters.foundry.claude import FoundryModelProvider
from kestrel.domain.llm import CallSettings, LLMError, LLMRefusalError, LLMResult, LLMTruncatedError
from kestrel.domain.prompts import (
    Message,
    Prompt,
    PromptTemplate,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    build_prompt,
)
from kestrel.ports.models import ModelProvider

CALL = CallSettings(deployment="claude-sonnet-5-5", effort="low", max_tokens=1024)
PROMPT = build_prompt(
    role="decider",
    template=PromptTemplate("decider.v1", "Decide."),
    request_context="ctx",
    employee_text="a monitor",
)


@dataclass
class Harness:
    provider: ModelProvider
    reply: Callable[..., None]  # reply(text=..., tool=(name, input), stop_reason=...)


def fake_harness() -> Harness:
    model = FakeModel()

    def reply(
        text: str = "", tool: tuple[str, dict[str, Any]] | None = None, stop: str = ""
    ) -> None:
        calls = () if tool is None else ((tool[0], tool[1]),)
        model.script("decider", "decider.v1", FakeReply(text, calls, stop or None))

    return Harness(model, reply)


def foundry_harness() -> Harness:
    box: dict[str, Any] = {}

    class Messages:
        def create(self, **kwargs: Any) -> Any:
            return box["response"]

    def reply(
        text: str = "", tool: tuple[str, dict[str, Any]] | None = None, stop: str = ""
    ) -> None:
        blocks: list[Any] = [SimpleNamespace(type="thinking", thinking="", signature="sig")]
        if text:
            blocks.append(SimpleNamespace(type="text", text=text))
        if tool:
            blocks.append(SimpleNamespace(type="tool_use", id="tu_1", name=tool[0], input=tool[1]))
        box["response"] = SimpleNamespace(
            content=blocks,
            stop_reason=stop or ("tool_use" if tool else "end_turn"),
            model="claude-sonnet-5-5",
            usage=SimpleNamespace(
                input_tokens=10,
                output_tokens=5,
                cache_creation_input_tokens=0,
                cache_read_input_tokens=0,
            ),
            _request_id="req_1",
        )

    return Harness(FoundryModelProvider(SimpleNamespace(messages=Messages())), reply)


@dataclass
class RoundTrip:
    """Records each call, then answers it from a new replay-only cassette."""

    directory: Path
    model: FakeModel

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        try:
            recorded = CassetteModel(self.directory, inner=self.model).complete(prompt, call)
        except LLMError as exc:
            with pytest.raises(type(exc)):
                CassetteModel(self.directory).complete(prompt, call)
            raise
        replayed = CassetteModel(self.directory).complete(prompt, call)
        assert replayed == recorded
        return replayed


def cassette_harness(directory: Path) -> Harness:
    fake = fake_harness()
    assert isinstance(fake.provider, FakeModel)
    return Harness(RoundTrip(directory, fake.provider), fake.reply)


@pytest.fixture(params=["fake", "foundry", "cassette"])
def harness(request: pytest.FixtureRequest, tmp_path: Path) -> Harness:
    if request.param == "cassette":
        return cassette_harness(tmp_path)
    return fake_harness() if request.param == "fake" else foundry_harness()


def test_returns_text_with_usage(harness: Harness) -> None:
    harness.reply(text="Approved under EQ-5.1.")

    result = harness.provider.complete(PROMPT, CALL)

    assert result.text == "Approved under EQ-5.1."
    assert result.stop_reason == "end_turn"
    assert min(result.input_tokens, result.output_tokens) >= 0
    assert result.tool_calls == ()


def test_tool_calls_come_back_with_their_input(harness: Harness) -> None:
    harness.reply(tool=("get_assets", {"category": "monitor"}))

    result = harness.provider.complete(PROMPT, CALL)

    assert result.stop_reason == "tool_use"
    (call,) = result.tool_calls
    assert (call.name, call.input) == ("get_assets", {"category": "monitor"})


def test_the_assistant_turn_can_be_replayed_in_the_next_request(harness: Harness) -> None:
    """Loops append the assistant turn verbatim; the next call must accept it."""
    harness.reply(tool=("get_assets", {}))
    first = harness.provider.complete(PROMPT, CALL)
    (call,) = first.tool_calls
    follow_up = PROMPT.with_turn(
        Message("assistant", first.assistant_blocks),
        Message("user", (ToolResultBlock(call.id, "[]"),)),
    )
    assert any(isinstance(b, ToolUseBlock) for b in first.assistant_blocks)
    harness.reply(text="Done.")

    assert harness.provider.complete(follow_up, CALL).text == "Done."


def test_refusal_raises(harness: Harness) -> None:
    harness.reply(text="No.", stop="refusal")

    with pytest.raises(LLMRefusalError):
        harness.provider.complete(PROMPT, CALL)


def test_truncation_raises(harness: Harness) -> None:
    harness.reply(text="Partial", stop="max_tokens")

    with pytest.raises(LLMTruncatedError):
        harness.provider.complete(PROMPT, CALL)


def test_text_only_answer_has_a_text_assistant_block(harness: Harness) -> None:
    harness.reply(text="Hi")

    blocks = harness.provider.complete(PROMPT, CALL).assistant_blocks

    assert TextBlock("Hi") in blocks
