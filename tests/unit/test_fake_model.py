"""The fake model: scripted by role and prompt ID, and simulating the prompt cache.

Cache simulation (so cost accounting is testable offline): a breakpoint's prefix is cached
when first sent, if it is at least 512 tokens. A later request whose prefix up to a
breakpoint matches a cached one reads those tokens; the tokens up to its last breakpoint
beyond that are written. Caches are scoped to the deployment, and breakpoints inside the
messages also to the effort level (changing effort invalidates the messages cache).
"""

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeModelScriptError, FakeReply, estimate_tokens
from kestrel.domain.llm import CallSettings
from kestrel.domain.prompts import Message, PromptTemplate, TextBlock, ToolResultBlock, build_prompt

CALL = CallSettings("claude-sonnet-5-5", "medium", 1024)
LONG = PromptTemplate("decider.v1", "Decide equipment requests by the standard. " * 80)
POLICY = "## EQ-5.1 Monitors\nUp to the bundle maximum. " * 120


def prompt(text: str = "a monitor", policy: str | None = POLICY, template: PromptTemplate = LONG):
    return build_prompt(
        role="decider",
        template=template,
        policy_context=policy,
        request_context="Employee KES-1001.",
        employee_text=text,
    )


@pytest.fixture
def model() -> FakeModel:
    return FakeModel(default=FakeReply("ok"))


class TestScript:
    def test_replies_in_order_per_role_and_prompt(self) -> None:
        model = FakeModel()
        model.script("decider", "decider.v1", FakeReply("first"), FakeReply("second"))

        assert model.complete(prompt(), CALL).text == "first"
        assert model.complete(prompt(), CALL).text == "second"
        assert [c.prompt.role for c in model.calls] == ["decider", "decider"]

    def test_unscripted_call_without_default_fails_loudly(self) -> None:
        with pytest.raises(FakeModelScriptError, match=r"decider.*decider\.v1"):
            FakeModel().complete(prompt(), CALL)

    def test_an_exception_can_be_scripted(self) -> None:
        model = FakeModel()
        model.script("decider", "decider.v1", TimeoutError("slow"))

        with pytest.raises(TimeoutError):
            model.complete(prompt(), CALL)

    def test_model_name_shows_it_is_fake(self, model: FakeModel) -> None:
        assert model.complete(prompt(), CALL).model == "fake:claude-sonnet-5-5"


class TestCacheSimulation:
    def test_first_call_writes_the_prefix_and_second_reads_it(self, model: FakeModel) -> None:
        first = model.complete(prompt("a monitor"), CALL)
        second = model.complete(prompt("a laptop"), CALL)

        assert first.cache_read_tokens == 0
        assert first.cache_write_tokens > 0
        assert second.cache_read_tokens == first.cache_write_tokens
        assert second.cache_write_tokens == 0
        assert second.input_tokens > 0  # the request context is never cached

    def test_short_prefixes_are_not_cached(self, model: FakeModel) -> None:
        short = PromptTemplate("router.v1", "Route it.")
        model.complete(prompt(policy=None, template=short), CALL)
        again = model.complete(prompt(policy=None, template=short), CALL)

        assert (again.cache_read_tokens, again.cache_write_tokens) == (0, 0)

    def test_caches_are_scoped_to_the_deployment(self, model: FakeModel) -> None:
        model.complete(prompt(), CALL)
        other = model.complete(prompt(), CallSettings("claude-haiku-5-5", "medium", 1024))

        assert other.cache_read_tokens == 0

    def test_a_changed_policy_block_reads_only_the_system_template(self, model: FakeModel) -> None:
        model.complete(prompt(), CALL)
        changed = model.complete(prompt(policy=POLICY + "EX-1.2 restricted"), CALL)

        assert 0 < changed.cache_read_tokens < estimate_tokens(LONG.text + POLICY)
        assert changed.cache_write_tokens > 0

    def test_loop_turns_read_the_previous_turns_prefix(self, model: FakeModel) -> None:
        first = prompt()
        model.complete(first, CALL)
        turn2 = first.with_turn(
            Message("assistant", (TextBlock("Let me check the assets. " * 200),)),
            Message("user", (ToolResultBlock("tu_1", "[KA-0001]"),)),
        )
        r2 = model.complete(turn2, CALL)
        turn3 = turn2.with_turn(
            Message("assistant", (TextBlock("Now the policy."),)),
            Message("user", (ToolResultBlock("tu_2", "approve"),)),
        )
        r3 = model.complete(turn3, CALL)

        assert r3.cache_read_tokens == r2.cache_read_tokens + r2.cache_write_tokens

    def test_changing_effort_invalidates_only_the_messages_cache(self, model: FakeModel) -> None:
        first = prompt()
        turn2 = first.with_turn(
            Message("assistant", (TextBlock("Checking. " * 300),)),
            Message("user", (ToolResultBlock("tu_1", "[]"),)),
        )
        model.complete(turn2, CALL)
        low = model.complete(turn2, CallSettings("claude-sonnet-5-5", "low", 1024))

        system_tokens = estimate_tokens(LONG.text) + estimate_tokens(POLICY)
        assert low.cache_read_tokens == system_tokens


class TestResponder:
    """A responder computes the reply from the prompt (the answerability eval's fake modes)."""

    def test_a_responder_answers_unscripted_calls(self) -> None:
        model = FakeModel(responder=lambda p: f"echo {p.template_id}")

        assert model.complete(prompt(), CALL).text == "echo decider.v1"
        assert model.calls[0].result is not None

    def test_scripted_replies_come_first_then_the_responder(self) -> None:
        model = FakeModel(default=FakeReply("default"), responder=lambda p: "responder")
        model.script("decider", "decider.v1", FakeReply("scripted"))

        assert [model.complete(prompt(), CALL).text for _ in range(2)] == ["scripted", "responder"]
