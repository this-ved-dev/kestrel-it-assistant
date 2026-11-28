"""Recorded model responses: record real calls once, replay them offline (ADR 0031).

A cassette entry is one JSON file per distinct call, at
``<directory>/<template_id>/<first 16 hex of the key>.json``. The key is the SHA-256 of
everything that reaches the model: the deployment, effort and output cap, the role and
template, and the prompt's canonical bytes with its cache markers.

- **Replay** (``inner`` is None) answers from disk and never calls a model. A call with no
  entry raises :class:`CassetteMissError`, which is deliberately not an ``LLMError``:
  pipelines turn model errors into escalations, and a miss must not pass for one.
- **Recording** answers from disk when it can and calls ``inner`` only for a new call, so
  a re-run costs nothing. Re-recording is deliberate: delete the entries first.
- A refusal or a truncation is the model's answer and is recorded and raised again on
  replay. An unavailable model (network, throttling) is not recorded.

Replayed results carry the recorded usage, so cost accounting replays real token counts.
The adapter never sees a credential: recording wraps a provider the factory built.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    ProviderBlock,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    block_json,
    dump,
)
from kestrel.ports.models import ModelProvider

FORMAT = 1
_RECORDED_ERRORS: dict[str, type[Exception]] = {
    "refusal": LLMRefusalError,
    "truncated": LLMTruncatedError,
}


class CassetteMissError(AssertionError):
    """A replayed call has no recorded entry (or the entry on disk doesn't match it)."""


def cassette_key(prompt: Prompt, call: CallSettings) -> str:
    """The SHA-256 hex digest that identifies one call."""
    head = dump(
        {
            "deployment": call.deployment,
            "effort": call.effort,
            "max_tokens": call.max_tokens,
            "role": prompt.role,
            "template_id": prompt.template_id,
        }
    )
    return hashlib.sha256(f"{head}\n{prompt.canonical()}".encode()).hexdigest()


@dataclass(frozen=True)
class CassetteModel:
    """A ModelProvider that replays recorded calls, recording new ones through ``inner``."""

    directory: Path
    inner: ModelProvider | None = None

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Answer from the cassette; record through ``inner`` if it's new and recording."""
        key = cassette_key(prompt, call)
        path = self.directory / prompt.template_id / f"{key[:16]}.json"
        entry = _load(path, key)
        if entry is None:
            if self.inner is None:
                raise CassetteMissError(
                    f"no recorded call for role {prompt.role!r}, prompt {prompt.template_id!r} "
                    f"(key {key[:16]}) in {self.directory}; record it on purpose to add it"
                )
            entry = self._record(prompt, call, key, path)
        return _answer(entry)

    def _record(self, prompt: Prompt, call: CallSettings, key: str, path: Path) -> dict[str, Any]:
        assert self.inner is not None
        entry: dict[str, Any] = {
            "format": FORMAT,
            "key": key,
            "role": prompt.role,
            "template_id": prompt.template_id,
            "template_version": prompt.template_version,
            "deployment": call.deployment,
            "effort": call.effort,
            "max_tokens": call.max_tokens,
            "error": None,
            "result": None,
        }
        try:
            entry["result"] = _result_json(self.inner.complete(prompt, call))
        except (LLMRefusalError, LLMTruncatedError) as exc:
            kind = "refusal" if isinstance(exc, LLMRefusalError) else "truncated"
            entry["error"] = {"type": kind, "message": str(exc)}
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(entry, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        path.write_text(text, encoding="utf-8")
        return entry


def _load(path: Path, key: str) -> dict[str, Any] | None:
    if not path.exists():
        return None
    entry: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if entry.get("key") != key or entry.get("format") != FORMAT:
        raise CassetteMissError(f"{path} does not hold the call it is named for")
    return entry


def _answer(entry: dict[str, Any]) -> LLMResult:
    error = entry["error"]
    if error is not None:
        raise _RECORDED_ERRORS[error["type"]](error["message"])
    raw = entry["result"]
    return LLMResult(
        text=raw["text"],
        model=raw["model"],
        stop_reason=raw["stop_reason"],
        input_tokens=raw["input_tokens"],
        output_tokens=raw["output_tokens"],
        cache_write_tokens=raw["cache_write_tokens"],
        cache_read_tokens=raw["cache_read_tokens"],
        request_id=raw["request_id"],
        tool_calls=tuple(ToolCall(c["id"], c["name"], c["input"]) for c in raw["tool_calls"]),
        assistant_blocks=tuple(_block(b) for b in raw["assistant_blocks"]),
    )


def _result_json(result: LLMResult) -> dict[str, Json]:
    return {
        "text": result.text,
        "model": result.model,
        "stop_reason": result.stop_reason,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cache_write_tokens": result.cache_write_tokens,
        "cache_read_tokens": result.cache_read_tokens,
        "request_id": result.request_id,
        "tool_calls": [{"id": c.id, "name": c.name, "input": c.input} for c in result.tool_calls],
        "assistant_blocks": [
            {"kind": _kind(b), "wire": block_json(b, with_cache=False)}
            for b in result.assistant_blocks
        ],
    }


def _kind(block: Block) -> str:
    return {
        TextBlock: "text",
        ToolUseBlock: "tool_use",
        ToolResultBlock: "tool_result",
        ProviderBlock: "provider",
    }[type(block)]


def _block(raw: dict[str, Any]) -> Block:
    """Rebuild a block from its wire form; ``kind`` keeps provider blocks distinct."""
    wire = raw["wire"]
    match raw["kind"]:
        case "text":
            return TextBlock(wire["text"])
        case "tool_use":
            return ToolUseBlock(wire["id"], wire["name"], wire["input"])
        case "tool_result":
            return ToolResultBlock(
                wire["tool_use_id"], wire["content"], wire.get("is_error", False)
            )
        case _:
            return ProviderBlock(wire)
