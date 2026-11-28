"""FoundryModelProvider renders the prompt layout as a Sonnet 5.5 request (CLAUDE.md rules)."""

from types import SimpleNamespace
from typing import Any

from kestrel.adapters.foundry.claude import FoundryModelProvider
from kestrel.domain.llm import CallSettings
from kestrel.domain.prompts import (
    Message,
    PromptTemplate,
    ProviderBlock,
    ToolResultBlock,
    ToolSpec,
    build_prompt,
)

CALL = CallSettings("claude-sonnet-5-5", "medium", 8192)
SCHEMA = {"type": "object", "properties": {"outcome": {"type": "string"}}, "required": ["outcome"]}


class Recorder:
    def __init__(self, blocks: list[Any] | None = None) -> None:
        self.kwargs: dict[str, Any] = {}
        self.blocks = blocks or [SimpleNamespace(type="text", text="{}")]

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return SimpleNamespace(
            content=self.blocks,
            stop_reason="end_turn",
            model="claude-sonnet-5-5",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            _request_id="r",
        )


def send(
    prompt: Any, blocks: list[Any] | None = None, call: CallSettings = CALL
) -> tuple[dict[str, Any], Any]:
    rec = Recorder(blocks)
    result = FoundryModelProvider(SimpleNamespace(messages=rec)).complete(prompt, call)
    return rec.kwargs, result


def base(**kwargs: Any) -> Any:
    return build_prompt(
        role="decider",
        template=PromptTemplate("decider.v1", "Decide."),
        policy_context="## EQ-5.1 Monitors",
        request_context="ctx",
        employee_text="text",
        **kwargs,
    )


def test_follows_the_sonnet_5_5_request_rules() -> None:
    kwargs, _ = send(base(output_schema=SCHEMA))

    assert kwargs["model"] == "claude-sonnet-5-5"
    assert kwargs["max_tokens"] == 8192
    assert kwargs["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": SCHEMA},
    }
    for forbidden in ("thinking", "temperature", "top_p", "tool_choice"):
        assert forbidden not in kwargs
    assert kwargs["messages"][-1]["role"] == "user"  # no assistant prefill


def test_system_blocks_carry_cache_control_at_the_breakpoints() -> None:
    kwargs, _ = send(base())

    assert kwargs["system"] == [
        {"type": "text", "text": "Decide.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "## EQ-5.1 Monitors", "cache_control": {"type": "ephemeral"}},
    ]
    assert "cache_control" not in kwargs["messages"][0]["content"][0]


def test_tools_are_strict_sorted_and_omitted_when_there_are_none() -> None:
    tools = (
        ToolSpec("zeta", "z", {"type": "object"}),
        ToolSpec("alpha", "a", {"type": "object"}),
    )
    kwargs, _ = send(base(tools=tools))

    assert [t["name"] for t in kwargs["tools"]] == ["alpha", "zeta"]
    assert all(t["strict"] is True for t in kwargs["tools"])
    assert "tools" not in send(base())[0]


def test_thinking_blocks_are_kept_for_replay_but_never_returned_as_text() -> None:
    thinking = SimpleNamespace(type="thinking", thinking="private", signature="sig")
    _, result = send(base(), [thinking, SimpleNamespace(type="text", text="Answer")])

    assert result.text == "Answer"
    assert isinstance(result.assistant_blocks[0], ProviderBlock)
    assert result.assistant_blocks[0].data["signature"] == "sig"


def test_loop_turns_render_tool_results_and_the_moving_breakpoint() -> None:
    thinking = ProviderBlock({"type": "thinking", "thinking": "", "signature": "s"})
    p = base().with_turn(
        Message("assistant", (thinking,)),
        Message("user", (ToolResultBlock("tu_1", "[]", is_error=True),)),
    )
    kwargs, _ = send(p)

    assistant, results = kwargs["messages"][1:]
    assert assistant["content"] == [{"type": "thinking", "thinking": "", "signature": "s"}]
    assert results["content"] == [
        {
            "type": "tool_result",
            "tool_use_id": "tu_1",
            "content": "[]",
            "is_error": True,
            "cache_control": {"type": "ephemeral"},
        }
    ]


HAIKU_45 = CallSettings("claude-haiku-4-5", None, 1024)


def test_a_model_without_effort_gets_no_effort_but_keeps_structured_output() -> None:
    """Haiku 4.5 rejects ``output_config.effort`` (ADR 0003)."""
    kwargs, _ = send(base(output_schema=SCHEMA), call=HAIKU_45)

    assert kwargs["model"] == "claude-haiku-4-5"
    assert kwargs["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    for forbidden in ("thinking", "temperature", "top_p", "tool_choice"):
        assert forbidden not in kwargs


def test_no_effort_and_no_schema_sends_no_output_config() -> None:
    kwargs, _ = send(base(), call=HAIKU_45)

    assert "output_config" not in kwargs
