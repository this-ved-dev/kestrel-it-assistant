"""Prompts laid out for prompt caching (ADR 0004), independent of any provider SDK.

Render order, from stable to volatile:

1. **Tools**: sorted by name, so their order never changes the prefix.
2. **System template**: the versioned text from ``prompts/<id>.md``. **Breakpoint 1.**
3. **Policy context**: the policy text the employee's visibility class may see.
   **Breakpoint 2.** Built per class, so restricted text never shares a prefix with an
   employee who may not read it.
4. **Request context**: trusted facts (employee record, assets, today's date), then the
   employee's own words inside ``<employee_message>`` delimiters.
5. **Loop turns**: appended, never edited. **Breakpoint 3** sits on the last block and moves
   forward each turn, so every iteration reads the previous turn's prefix from the cache.

The wire form of every block is defined here (:func:`block_json`), so the Foundry adapter
and the fake model hash and send exactly the same bytes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

type Json = str | int | float | bool | None | list[Json] | dict[str, Json]

MAX_BREAKPOINTS = 4
UNTRUSTED_TAG = "employee_message"
_EPHEMERAL: dict[str, Json] = {"type": "ephemeral"}


@dataclass(frozen=True)
class TextBlock:
    """Plain text. ``cache=True`` puts a cache breakpoint after it."""

    text: str
    cache: bool = False


@dataclass(frozen=True)
class ToolUseBlock:
    """A tool call the model made (assistant turns only)."""

    id: str
    name: str
    input: dict[str, Json] = field(default_factory=dict)
    cache: bool = False


@dataclass(frozen=True)
class ToolResultBlock:
    """The result of a tool call, sent back in a user turn."""

    tool_use_id: str
    content: str
    is_error: bool = False
    cache: bool = False


@dataclass(frozen=True)
class ProviderBlock:
    """A provider block replayed verbatim, such as a thinking block with its signature."""

    data: dict[str, Json]
    cache: bool = False


type Block = TextBlock | ToolUseBlock | ToolResultBlock | ProviderBlock


@dataclass(frozen=True)
class Message:
    """One conversation turn."""

    role: Literal["user", "assistant"]
    blocks: tuple[Block, ...]

    def __post_init__(self) -> None:
        if not self.blocks:
            raise ValueError("a message can't be empty")


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call. Always sent with ``strict: true``."""

    name: str
    description: str
    input_schema: dict[str, Json]


@dataclass(frozen=True)
class PromptTemplate:
    """A versioned system prompt, loaded from ``prompts/<template_id>.md``."""

    template_id: str
    text: str

    @property
    def version(self) -> str:
        """The first 12 hex characters of the text's SHA-256: recorded on every trace."""
        return hashlib.sha256(self.text.encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Prompt:
    """Everything sent to the model for one call, in render order.

    Attributes:
        role: The model role (``router``, ``decider`` and so on; ADR 0007).
        template_id: The system template, e.g. ``"decider.v1"``.
        template_version: The template's content hash.
        tools: Tools, sorted by name.
        system: System blocks: the template, then the policy context.
        messages: The request context, then loop turns.
        output_schema: A JSON schema for structured output, or None.
    """

    role: str
    template_id: str
    template_version: str
    tools: tuple[ToolSpec, ...]
    system: tuple[TextBlock, ...]
    messages: tuple[Message, ...]
    output_schema: dict[str, Json] | None = None

    def __post_init__(self) -> None:
        if not self.messages or self.messages[0].role != "user":
            raise ValueError("the first message must come from the user")
        for before, after in zip(self.messages, self.messages[1:], strict=False):
            if before.role == after.role:
                raise ValueError("messages must alternate between user and assistant")
        if self.breakpoint_count() > MAX_BREAKPOINTS:
            raise ValueError(
                f"{self.breakpoint_count()} cache breakpoints; at most {MAX_BREAKPOINTS} allowed"
            )

    def breakpoint_count(self) -> int:
        """How many blocks carry a cache breakpoint."""
        message_blocks = [b for m in self.messages for b in m.blocks]
        return sum(b.cache for b in (*self.system, *message_blocks))

    def with_turn(self, assistant: Message, user: Message) -> Prompt:
        """Append one loop turn and move breakpoint 3 to its last block.

        Earlier blocks are kept byte for byte (only their cache marker is removed), so the
        new request extends the previous one and reads it from the cache.

        Raises:
            ValueError: Unless ``assistant`` is an assistant turn and ``user`` a user turn.
        """
        if assistant.role != "assistant" or user.role != "user":
            raise ValueError("a loop turn is an assistant message followed by a user message")
        earlier = tuple(_uncached(m) for m in (*self.messages, assistant))
        blocks = _uncached(user).blocks
        last = Message("user", (*blocks[:-1], replace(blocks[-1], cache=True)))
        return replace(self, messages=(*earlier, last))

    def stable_prefix(self) -> str:
        """Canonical text of everything up to breakpoint 2: output schema, tools and system."""
        return _canonical(self, include_messages=False, with_cache=True)

    def canonical(self) -> str:
        """Canonical text of the whole prompt, in render order, cache markers included."""
        return _canonical(self, include_messages=True, with_cache=True)

    def uncached_canonical(self) -> str:
        """Like :meth:`canonical` without cache markers, to compare content across turns."""
        return _canonical(self, include_messages=True, with_cache=False)


def wrap_untrusted(text: str) -> str:
    """Put the employee's words inside delimiters that their text can't close or reopen."""
    neutral = text.replace(f"</{UNTRUSTED_TAG}", f"&lt;/{UNTRUSTED_TAG}").replace(
        f"<{UNTRUSTED_TAG}", f"&lt;{UNTRUSTED_TAG}"
    )
    return f"<{UNTRUSTED_TAG}>\n{neutral}\n</{UNTRUSTED_TAG}>"


def build_prompt(
    *,
    role: str,
    template: PromptTemplate,
    request_context: str,
    employee_text: str,
    policy_context: str | None = None,
    tools: Sequence[ToolSpec] = (),
    output_schema: dict[str, Json] | None = None,
) -> Prompt:
    """Lay out a single-turn prompt with breakpoints after the template and policy context."""
    system = [TextBlock(template.text, cache=True)]
    if policy_context:
        system.append(TextBlock(policy_context, cache=True))
    context = f"{request_context}\n\n{wrap_untrusted(employee_text)}"
    return Prompt(
        role=role,
        template_id=template.template_id,
        template_version=template.version,
        tools=tuple(sorted(tools, key=lambda t: t.name)),
        system=tuple(system),
        messages=(Message("user", (TextBlock(context),)),),
        output_schema=output_schema,
    )


def block_json(block: Block, *, with_cache: bool = True) -> dict[str, Json]:
    """The Messages API wire form of a block."""
    data: dict[str, Json]
    if isinstance(block, TextBlock):
        data = {"type": "text", "text": block.text}
    elif isinstance(block, ToolUseBlock):
        data = {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    elif isinstance(block, ToolResultBlock):
        data = {"type": "tool_result", "tool_use_id": block.tool_use_id, "content": block.content}
        if block.is_error:
            data["is_error"] = True
    else:
        data = dict(block.data)
    if with_cache and block.cache:
        data["cache_control"] = dict(_EPHEMERAL)
    return data


def tool_json(tool: ToolSpec) -> dict[str, Json]:
    """The Messages API wire form of a strict tool."""
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool.input_schema,
        "strict": True,
    }


def message_json(message: Message, *, with_cache: bool = True) -> dict[str, Json]:
    """The Messages API wire form of a message."""
    return {
        "role": message.role,
        "content": [block_json(b, with_cache=with_cache) for b in message.blocks],
    }


def dump(value: Json) -> str:
    """Compact JSON with sorted keys: the byte form hashed for cache simulation."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _uncached(message: Message) -> Message:
    return Message(message.role, tuple(replace(b, cache=False) for b in message.blocks))


def _canonical(prompt: Prompt, *, include_messages: bool, with_cache: bool) -> str:
    parts = [
        f'"output_schema":{dump(prompt.output_schema)}',
        f'"tools":{dump([tool_json(t) for t in prompt.tools])}',
        f'"system":{dump([block_json(b, with_cache=with_cache) for b in prompt.system])}',
    ]
    if include_messages:
        messages: list[Json] = [message_json(m, with_cache=with_cache) for m in prompt.messages]
        parts.append(f'"messages":{dump(messages)}')
    return "{" + ",".join(parts) + "}"
