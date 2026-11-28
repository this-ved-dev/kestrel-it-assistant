"""Recorded model responses (brief section 8, item 8): record real calls once, replay free.

A cassette is one JSON file per distinct call, keyed by everything that reaches the
model: the deployment, effort, output cap and the prompt's canonical bytes (role,
template, tools, system, messages, cache markers). Replay never calls a model. Recording
calls the wrapped provider only for calls not on disk yet, so a re-run costs nothing and
re-recording is a deliberate delete.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from kestrel.adapters.cassette.model import CassetteMissError, CassetteModel, cassette_key
from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.llm import (
    CallSettings,
    LLMError,
    LLMRefusalError,
    LLMResult,
    LLMTruncatedError,
    LLMUnavailableError,
)
from kestrel.domain.prompts import (
    Message,
    Prompt,
    PromptTemplate,
    ProviderBlock,
    TextBlock,
    ToolResultBlock,
    ToolSpec,
    build_prompt,
)

CALL = CallSettings(deployment="claude-sonnet-5-5", effort="medium", max_tokens=4096)
TEMPLATE = PromptTemplate("decider.v1", "Decide from the policy.")
TOOL = ToolSpec("get_assets", "The requester's assets.", {"type": "object", "properties": {}})
PROMPT = build_prompt(
    role="decider",
    template=TEMPLATE,
    policy_context="EQ-5.1 Two monitors.",
    request_context="Request REQ-000001.",
    employee_text="A second monitor, please.",
    tools=(TOOL,),
)


def recorder(directory: Path, model: FakeModel) -> CassetteModel:
    return CassetteModel(directory, inner=model)


@dataclass
class Counting:
    """Counts calls that reach the model, including ones that raise."""

    inner: FakeModel
    sent: int = 0

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        self.sent += 1
        return self.inner.complete(prompt, call)


def files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.json"))


class TestRecordThenReplay:
    def test_a_replayed_call_returns_what_was_recorded_without_a_model(
        self, tmp_path: Path
    ) -> None:
        model = FakeModel()
        model.script("decider", "decider.v1", FakeReply("Approve under EQ-5.1."))
        recorded = recorder(tmp_path, model).complete(PROMPT, CALL)

        replayed = CassetteModel(tmp_path).complete(PROMPT, CALL)

        assert replayed == recorded
        assert len(model.calls) == 1

    def test_tool_calls_usage_and_provider_blocks_survive(self, tmp_path: Path) -> None:
        thinking = ProviderBlock({"type": "thinking", "thinking": "", "signature": "sig=="})

        class WithThinking(FakeModel):
            def complete(self, prompt: object, call: CallSettings) -> LLMResult:
                result = super().complete(prompt, call)  # type: ignore[arg-type]
                return LLMResult(
                    text=result.text,
                    model="claude-sonnet-5-5",
                    stop_reason=result.stop_reason,
                    input_tokens=1200,
                    output_tokens=340,
                    cache_write_tokens=6000,
                    cache_read_tokens=0,
                    request_id="req_011",
                    tool_calls=result.tool_calls,
                    assistant_blocks=(thinking, *result.assistant_blocks),
                )

        model = WithThinking()
        model.script("decider", "decider.v1", FakeReply("Checking.", (("get_assets", {}),)))
        recorded = recorder(tmp_path, model).complete(PROMPT, CALL)

        replayed = CassetteModel(tmp_path).complete(PROMPT, CALL)

        assert replayed == recorded
        assert replayed.assistant_blocks[0] == thinking
        assert (replayed.cache_write_tokens, replayed.request_id) == (6000, "req_011")
        (tool,) = replayed.tool_calls
        assert tool.name == "get_assets"

    def test_a_loop_replays_turn_by_turn(self, tmp_path: Path) -> None:
        """Turn 2's prompt holds turn 1's recorded tool-use IDs, so its key matches too."""
        model = FakeModel()
        model.script(
            "decider", "decider.v1", FakeReply("", (("get_assets", {}),)), FakeReply("Done.")
        )

        def run(provider: CassetteModel) -> str:
            first = provider.complete(PROMPT, CALL)
            (call,) = first.tool_calls
            follow = PROMPT.with_turn(
                Message("assistant", first.assistant_blocks),
                Message("user", (ToolResultBlock(call.id, "[]"),)),
            )
            return provider.complete(follow, CALL).text

        assert run(recorder(tmp_path, model)) == "Done."
        assert run(CassetteModel(tmp_path)) == "Done."
        assert len(files(tmp_path)) == 2


class TestRecording:
    def test_a_call_already_on_disk_is_not_sent_again(self, tmp_path: Path) -> None:
        model = FakeModel(default=FakeReply("Approve."))
        provider = recorder(tmp_path, model)

        provider.complete(PROMPT, CALL)
        provider.complete(PROMPT, CALL)
        recorder(tmp_path, model).complete(PROMPT, CALL)

        assert len(model.calls) == 1

    def test_recording_is_byte_for_byte_deterministic(self, tmp_path: Path) -> None:
        for name in ("a", "b"):
            model = FakeModel(default=FakeReply("Approve."))
            recorder(tmp_path / name, model).complete(PROMPT, CALL)

        (a,), (b,) = files(tmp_path / "a"), files(tmp_path / "b")
        assert a.relative_to(tmp_path / "a") == b.relative_to(tmp_path / "b")
        assert a.read_bytes() == b.read_bytes()

    def test_one_file_per_call_grouped_by_template(self, tmp_path: Path) -> None:
        recorder(tmp_path, FakeModel(default=FakeReply("Approve."))).complete(PROMPT, CALL)

        (path,) = files(tmp_path)
        assert path.parent == tmp_path / "decider.v1"
        entry = json.loads(path.read_text(encoding="utf-8"))
        assert entry["key"] == cassette_key(PROMPT, CALL)
        assert path.stem == entry["key"][:16]
        assert (entry["role"], entry["template_id"], entry["deployment"]) == (
            "decider",
            "decider.v1",
            "claude-sonnet-5-5",
        )
        assert entry["template_version"] == PROMPT.template_version

    @pytest.mark.parametrize(
        ("error", "stop"),
        [(LLMRefusalError, "refusal"), (LLMTruncatedError, "max_tokens")],
        ids=["refusal", "truncated"],
    )
    def test_a_refusal_or_truncation_is_recorded_and_raised_again(
        self, tmp_path: Path, error: type[LLMError], stop: str
    ) -> None:
        model = Counting(FakeModel(default=FakeReply("No.", stop_reason=stop)))

        for _ in range(2):
            with pytest.raises(error):
                CassetteModel(tmp_path, inner=model).complete(PROMPT, CALL)
        with pytest.raises(error):
            CassetteModel(tmp_path).complete(PROMPT, CALL)

        assert model.sent == 1

    def test_an_unavailable_model_is_not_recorded(self, tmp_path: Path) -> None:
        """A network or throttling failure says nothing about the model's answer."""
        model = FakeModel()
        model.script("decider", "decider.v1", LLMUnavailableError("throttled"))

        with pytest.raises(LLMUnavailableError):
            recorder(tmp_path, model).complete(PROMPT, CALL)

        assert files(tmp_path) == []


class TestReplay:
    def test_a_call_that_was_never_recorded_fails_loudly(self, tmp_path: Path) -> None:
        with pytest.raises(CassetteMissError, match=r"decider.*decider\.v1"):
            CassetteModel(tmp_path).complete(PROMPT, CALL)

    def test_a_miss_is_not_a_model_error(self) -> None:
        """Pipelines turn model errors into escalations; a miss must not pass for one."""
        assert not issubclass(CassetteMissError, LLMError)

    def test_a_file_whose_key_does_not_match_is_refused(self, tmp_path: Path) -> None:
        recorder(tmp_path, FakeModel(default=FakeReply("Approve."))).complete(PROMPT, CALL)
        (path,) = files(tmp_path)
        entry = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**entry, "key": "0" * 64}), encoding="utf-8")

        with pytest.raises(CassetteMissError):
            CassetteModel(tmp_path).complete(PROMPT, CALL)


class TestTheKey:
    @pytest.mark.parametrize(
        "changed",
        [
            CallSettings("claude-haiku-4-5", "medium", 4096),
            CallSettings("claude-sonnet-5-5", "low", 4096),
            CallSettings("claude-sonnet-5-5", None, 4096),
            CallSettings("claude-sonnet-5-5", "medium", 2048),
        ],
        ids=["deployment", "effort", "no effort", "max_tokens"],
    )
    def test_every_call_setting_is_in_the_key(self, changed: CallSettings) -> None:
        assert cassette_key(PROMPT, changed) != cassette_key(PROMPT, CALL)

    def test_the_prompt_is_in_the_key(self) -> None:
        other = build_prompt(
            role="decider",
            template=TEMPLATE,
            policy_context="EQ-5.1 Two monitors.",
            request_context="Request REQ-000002.",
            employee_text="A second monitor, please.",
            tools=(TOOL,),
        )
        critic = build_prompt(
            role="critic",
            template=TEMPLATE,
            policy_context="EQ-5.1 Two monitors.",
            request_context="Request REQ-000001.",
            employee_text="A second monitor, please.",
            tools=(TOOL,),
        )

        keys = {cassette_key(p, CALL) for p in (PROMPT, other, critic)}

        assert len(keys) == 3

    def test_the_key_is_stable(self) -> None:
        assert cassette_key(PROMPT, CALL) == cassette_key(PROMPT, CALL)
        assert len(cassette_key(PROMPT, CALL)) == 64
        assert TextBlock("x") == TextBlock("x")  # prompts are plain values
