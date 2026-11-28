"""A scripted ModelProvider that also simulates the prompt cache.

Replies are queued per ``(role, template_id)``, so a test scripts exactly the calls a
pipeline should make, and an unscripted call fails loudly instead of returning nonsense.

Cache simulation, close enough to make cost accounting testable offline (ADR 0003):

- Tokens are estimated as one per four characters of each block.
- A prefix is cached at each breakpoint when sent, if it is at least 512 tokens.
- A request reads the longest cached prefix found at or before its last breakpoint (the
  API looks back for earlier cache entries the same way).
- Tokens between that point and the last breakpoint are written; the rest is plain input.
- Caches are scoped to the deployment. Breakpoints inside the messages are also scoped to
  the effort level, because changing effort invalidates the messages cache.

It never models the TTL: entries live as long as the ``FakeModel``.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

from kestrel.domain.llm import (
    CallSettings,
    LLMRefusalError,
    LLMResult,
    LLMTruncatedError,
    ToolCall,
)
from kestrel.domain.prompts import (
    Block,
    Json,
    Prompt,
    TextBlock,
    ToolUseBlock,
    block_json,
    dump,
    tool_json,
)

MIN_CACHEABLE_TOKENS = 512


class FakeModelScriptError(AssertionError):
    """A call arrived that the test didn't script."""


@dataclass(frozen=True)
class FakeReply:
    """One scripted reply.

    Attributes:
        text: The answer text.
        tool_calls: ``(name, input)`` pairs the model "asks" to call.
        stop_reason: Defaults to ``tool_use`` with tool calls, else ``end_turn``.
            ``refusal`` and ``max_tokens`` raise like the real adapter.
    """

    text: str = ""
    tool_calls: tuple[tuple[str, dict[str, Json]], ...] = ()
    stop_reason: str | None = None


@dataclass(frozen=True)
class FakeCall:
    """A call the fake received, for assertions."""

    prompt: Prompt
    call: CallSettings
    result: LLMResult | None


@dataclass
class FakeModel:
    """Scripted replies plus a simulated prompt cache.

    A reply comes from, in order: the script for the call's role and template, the
    ``responder`` (which computes the reply, or just its text, from the prompt), then
    ``default``.
    """

    default: FakeReply | None = None
    responder: Callable[[Prompt], str | FakeReply] | None = None
    calls: list[FakeCall] = field(default_factory=list)
    _queues: dict[tuple[str, str], deque[FakeReply | BaseException]] = field(
        default_factory=lambda: defaultdict(deque)
    )
    _cache: set[str] = field(default_factory=set)
    _tool_ids: int = 0

    def script(self, role: str, template_id: str, *replies: FakeReply | BaseException) -> None:
        """Queue replies for calls with this role and prompt template, in order."""
        self._queues[(role, template_id)].extend(replies)

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Return the next scripted reply, with simulated usage."""
        queue = self._queues[(prompt.role, prompt.template_id)]
        if queue:
            reply = queue.popleft()
        elif self.responder is not None:
            computed = self.responder(prompt)
            reply = computed if isinstance(computed, FakeReply) else FakeReply(computed)
        elif self.default is not None:
            reply = self.default
        else:
            raise FakeModelScriptError(
                f"no scripted reply for role {prompt.role!r}, prompt {prompt.template_id!r}"
            )
        if isinstance(reply, BaseException):
            self.calls.append(FakeCall(prompt, call, None))
            raise reply
        result = self._result(prompt, call, reply)
        self.calls.append(FakeCall(prompt, call, result))
        return result

    def _result(self, prompt: Prompt, call: CallSettings, reply: FakeReply) -> LLMResult:
        stop = reply.stop_reason or ("tool_use" if reply.tool_calls else "end_turn")
        if stop == "refusal":
            raise LLMRefusalError("The model declined to answer this request.")
        if stop == "max_tokens":
            raise LLMTruncatedError("The answer was cut off at the output token limit.")
        tool_calls = []
        for name, args in reply.tool_calls:
            self._tool_ids += 1
            tool_calls.append(ToolCall(f"fake_tu_{self._tool_ids}", name, dict(args)))
        blocks: list[Block] = [TextBlock(reply.text)] if reply.text else []
        blocks += [ToolUseBlock(c.id, c.name, c.input) for c in tool_calls]
        read, write, total = self._usage(prompt, call)
        return LLMResult(
            text=reply.text,
            model=f"fake:{call.deployment}",
            stop_reason=stop,
            input_tokens=total - read - write,
            output_tokens=estimate_tokens(reply.text + dump([dict(c.input) for c in tool_calls])),
            cache_write_tokens=write,
            cache_read_tokens=read,
            request_id=f"fake_req_{len(self.calls) + 1}",
            tool_calls=tuple(tool_calls),
            assistant_blocks=tuple(blocks),
        )

    def _usage(self, prompt: Prompt, call: CallSettings) -> tuple[int, int, int]:
        """(cache read, cache write, total) prompt tokens for this request."""
        units = _units(prompt)
        cumulative: list[int] = []
        digest = hashlib.sha256(call.deployment.encode())
        keys: list[str] = []
        running = 0
        for text, tokens, _, in_messages in units:
            digest.update(text.encode())
            running += tokens
            cumulative.append(running)
            scoped = digest.copy()
            if in_messages:
                scoped.update(f"|effort={call.effort}".encode())
            keys.append(scoped.hexdigest())

        breakpoints = [i for i, (_, _, cached, _) in enumerate(units) if cached]
        if not breakpoints:
            return 0, 0, running
        last = breakpoints[-1]
        hit = next((i for i in range(last, -1, -1) if keys[i] in self._cache), -1)
        read = cumulative[hit] if hit >= 0 else 0
        write = 0
        if last > hit and cumulative[last] >= MIN_CACHEABLE_TOKENS:
            write = cumulative[last] - read
            for i in breakpoints:
                if i > hit and cumulative[i] >= MIN_CACHEABLE_TOKENS:
                    self._cache.add(keys[i])
        return read, write, running


def estimate_tokens(text: str) -> int:
    """About one token per four characters, at least one."""
    return max(1, math.ceil(len(text) / 4))


def _units(prompt: Prompt) -> list[tuple[str, int, bool, bool]]:
    """``(bytes, tokens, is_breakpoint, in_messages)`` for each block, in render order."""
    units: list[tuple[str, int, bool, bool]] = []
    if prompt.output_schema is not None:
        schema = dump(prompt.output_schema)
        units.append((schema, estimate_tokens(schema), False, False))
    for tool in prompt.tools:
        text = dump(tool_json(tool))
        units.append((text, estimate_tokens(text), False, False))
    for block in prompt.system:
        units.append(
            (dump(block_json(block, with_cache=False)), _tokens(block), block.cache, False)
        )
    for message in prompt.messages:
        for b in message.blocks:
            text = message.role + dump(block_json(b, with_cache=False))
            units.append((text, _tokens(b), b.cache, True))
    return units


def _tokens(block: Block) -> int:
    if isinstance(block, TextBlock):
        return estimate_tokens(block.text)
    return estimate_tokens(dump(block_json(block, with_cache=False)))
