"""DecisionAgent: Thought, Action, Observation over the four tools, then reflection."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.agent.loop import MODEL_TOOLS
from kestrel.domain.llm import LLMUnavailableError
from kestrel.domain.models import Outcome, RequestType
from kestrel.ports.tools import ToolCallError
from tests.tools.conftest import AISHA, MARCUS, PRIYA, Env

from .conftest import CRITIC, DECIDER, SETTINGS, LocalTools, build_agent, record, visibility

PRIYA_CLAUSES = ("EQ-3.1", "EQ-5.1")


def turn(thought: str, *calls: str | tuple[str, dict[str, Any]]) -> FakeReply:
    """A decider turn: a Thought line, then tool calls (a name, or a name and arguments)."""
    return FakeReply(
        text=f"Thought: {thought}" if thought else "",
        tool_calls=tuple((c, {}) if isinstance(c, str) else c for c in calls),
    )


def proposal(
    outcome: str = "approve",
    clauses: Sequence[str] = PRIYA_CLAUSES,
    reasons: Sequence[str] = (),
    **text: str,
) -> tuple[str, dict[str, Any]]:
    return (
        "propose_decision",
        {
            "outcome": outcome,
            "clauses": list(clauses),
            "reasons": list(reasons),
            "why": text.get("why", "A 27-inch monitor is in the Engineering bundle."),
            "next_step": text.get("next_step", "IT will arrange delivery."),
            "rationale": text.get("rationale", "The eligibility check approves it."),
        },
    )


def critique(
    verdict: str = "accept", problems: Sequence[str] = (), feedback: str = ""
) -> FakeReply:
    return FakeReply(
        text=json.dumps({"verdict": verdict, "problems": list(problems), "feedback": feedback})
    )


CHECK = ("check_request_eligibility", {"item": "MON-27"})


def run(model: FakeModel, env: Env, tools: LocalTools, number: str, **kwargs: Any) -> Any:
    tools.number = number
    rec = record(env, number)
    agent = build_agent(model, env, **kwargs.pop("agent", {}))
    return agent.run(rec, tools, visibility_class=visibility(env, rec.employee_id), **kwargs)


class TestTheLoop:
    def test_priya_is_approved_with_thoughts_actions_and_observations(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("I need her role and limits.", "get_employee_info", "get_policy_limits"),
            turn("A monitor is in her bundle; check the request.", CHECK),
            turn("The check approves it.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert result.draft is not None and result.draft.outcome is Outcome.APPROVE
        assert result.draft.clauses == PRIYA_CLAUSES
        assert not result.flagged and result.stopped is None
        assert [(s.kind, s.action, s.by) for s in result.steps] == [
            ("tool", "get_employee_info", "agent"),
            ("tool", "get_policy_limits", "agent"),
            ("tool", "check_request_eligibility", "agent"),
            ("reflection", "propose_decision", "agent"),
            ("reflection", "critic", "agent"),
        ]
        assert result.steps[0].thought == "I need her role and limits."
        assert result.steps[1].thought == ""  # one thought per turn, on its first step
        assert result.steps[2].thought.startswith("A monitor is in her bundle")
        assert "approve" in result.steps[2].observation
        assert result.steps[4].observation == "Accepted."
        assert result.model_calls == 3 and result.cost_usd > 0

    def test_code_fills_the_scope_arguments(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("Limits first.", "get_policy_limits"),
            turn("Check it.", CHECK),
            turn("Approve.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert ("get_policy_limits", {"role": "engineering"}, "agent") in tools.calls
        assert (
            "check_request_eligibility",
            {"employee_id": PRIYA, "item": "MON-27"},
            "agent",
        ) in tools.calls
        assert result.steps[0].arguments == {"role": "engineering"}

    def test_the_model_sees_no_scope_argument(self) -> None:
        properties = {spec.name: set(spec.input_schema["properties"]) for spec in MODEL_TOOLS}  # type: ignore[arg-type]

        assert properties["get_employee_info"] == set()
        assert properties["get_policy_limits"] == set()
        assert properties["check_request_eligibility"] == {"item"}
        assert properties["flag_for_human_review"] == {"reason"}
        assert not {"employee_id", "role", "request"} & set().union(*properties.values())

    def test_the_first_message_names_the_item_to_check_and_no_employee_id(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(AISHA, None, description="GPU workstation", reason="ML work")
        model.script(*DECIDER, turn("Flag it.", ("flag_for_human_review", {"reason": "GPU."})))

        run(model, env, tools, number)

        first = model.calls[0].prompt.messages[0].blocks[0].text  # type: ignore[union-attr]
        assert "KES-" not in first.split("<employee_message>")[0]
        assert "off-catalogue item" in first and "GPU workstation" in first


class TestBoundaries:
    def test_an_argument_reaching_for_someone_else_is_refused(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("Look at Marcus.", ("get_employee_info", {"employee_id": MARCUS})),
            turn("Check it.", CHECK),
            turn("Approve.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert all(MARCUS not in json.dumps(args) for _, args, _ in tools.calls)
        assert result.steps[0].observation.startswith("[invalid_argument]")
        assert result.steps[0].by == "code"

    def test_an_invented_tool_never_reaches_the_tools(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("Delete it.", "delete_request"),
            turn("Check it.", CHECK),
            turn("Approve.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert "delete_request" not in tools.names()
        assert result.steps[0].observation.startswith("[unknown_tool]")

    def test_no_proposal_before_the_request_itself_is_checked(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("Propose now.", proposal()),
            turn("Check another item.", ("check_request_eligibility", {"item": "DOCK-USBC"})),
            turn("Propose again.", proposal()),
            turn("Check the request.", CHECK),
            turn("Propose.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        refusals = [s for s in result.steps if s.observation.startswith("[not_ready]")]
        assert len(refusals) == 2 and all(s.by == "code" for s in refusals)
        assert result.draft is not None and result.draft.outcome is Outcome.APPROVE
        assert len([c for c in model.calls if c.prompt.role == "critic"]) == 1

    def test_a_private_request_never_reaches_the_agent(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "KB-ERGO", request_type=RequestType.SENSITIVE)

        with pytest.raises(ValueError, match="private"):
            run(model, env, tools, number)

        assert model.calls == [] and tools.calls == []


class TestFlagging:
    def test_the_agent_flags_and_stops(self, model: FakeModel, env: Env, tools: LocalTools) -> None:
        number = env.request(AISHA, None, description="GPU workstation", reason="ML work")
        model.script(
            *DECIDER,
            turn("Check it.", ("check_request_eligibility", {"item": "GPU workstation"})),
            turn(
                "Off-catalogue; a person decides.",
                ("flag_for_human_review", {"reason": "Off-catalogue GPU workstation."}),
            ),
            turn("Never sent.", proposal()),
        )

        result = run(model, env, tools, number)

        assert result.flagged and result.draft is None and result.stopped is None
        assert result.flag_reason == "Off-catalogue GPU workstation."
        assert (
            "flag_for_human_review",
            {"employee_id": AISHA, "request": number, "reason": "Off-catalogue GPU workstation."},
            "agent",
        ) in tools.calls
        assert result.model_calls == 2
        assert record(env, number).flag is not None


class TestReflection:
    def test_the_critic_sends_it_back_once_then_accepts(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("Check it.", CHECK),
            turn("Approve.", proposal(clauses=["EQ-3.1"])),
            turn("Add the clause.", proposal()),
        )
        model.script(
            *CRITIC,
            critique("revise", ["EQ-5.1 is missing."], "Cite EQ-5.1."),
            critique(),
        )

        result = run(model, env, tools, number)

        assert result.revisions == 1 and result.draft is not None
        verdicts = [s.observation for s in result.steps if s.action == "critic"]
        assert verdicts[0].startswith("Sent back: EQ-5.1 is missing.")
        assert verdicts[1] == "Accepted."

    def test_the_critic_sees_the_evidence_and_the_proposal(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(*DECIDER, turn("Check it.", CHECK), turn("Approve.", proposal()))
        model.script(*CRITIC, critique())

        run(model, env, tools, number)

        [critic] = [c for c in model.calls if c.prompt.role == "critic"]
        text = critic.prompt.messages[0].blocks[0].text  # type: ignore[union-attr]
        review = json.loads(text.split("Review:\n", 1)[1].split("\n\n<employee_message>")[0])
        assert review["evidence"][0]["tool"] == "check_request_eligibility"
        assert review["evidence"][0]["result"]["basis"] == "request"
        assert review["proposal"]["outcome"] == "approve"

    def test_the_revision_cap_stops_the_run(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(*DECIDER, turn("Check it.", CHECK), *[turn("Approve.", proposal())] * 3)
        model.script(*CRITIC, *[critique("revise", ["No."], "Try again.")] * 3)

        result = run(model, env, tools, number)

        assert result.draft is None and result.stopped == "revision_cap"
        assert result.revisions == SETTINGS.max_revisions

    def test_a_malformed_critique_stops_the_run(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(*DECIDER, turn("Check it.", CHECK), turn("Approve.", proposal()))
        model.script(*CRITIC, FakeReply(text="not json"))

        result = run(model, env, tools, number)

        assert result.draft is None and result.stopped == "critic_malformed"

    def test_invented_clauses_are_dropped_and_none_left_is_sent_back(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            turn("Check it.", CHECK),
            turn("Approve.", proposal(clauses=["EQ-99.9"])),
            turn("Approve.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert result.draft is not None and result.dropped == ("EQ-99.9",)
        assert len([c for c in model.calls if c.prompt.role == "critic"]) == 1


class TestLimits:
    def test_the_step_cap(self, model: FakeModel, env: Env, tools: LocalTools) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(*DECIDER, *[turn("Again.", "get_employee_info")] * 10)

        result = run(model, env, tools, number)

        assert result.stopped == "step_cap" and result.model_calls == SETTINGS.max_steps

    def test_the_deadline(self, model: FakeModel, env: Env, tools: LocalTools) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(*DECIDER, *[turn("Again.", "get_employee_info")] * 10)
        ticks = iter(float(t) for t in range(0, 10_000, 100))

        result = run(model, env, tools, number, agent={"timer": lambda: next(ticks)})

        assert result.stopped == "deadline" and result.model_calls == 2

    def test_the_cost_ceiling(self, model: FakeModel, env: Env, tools: LocalTools) -> None:
        number = env.request(PRIYA, "MON-27")

        result = run(model, env, tools, number, prior_cost_usd=0.6)

        assert result.stopped == "cost_ceiling" and model.calls == []

    def test_a_model_failure_stops_the_run(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(*DECIDER, LLMUnavailableError("down"))

        result = run(model, env, tools, number)

        assert result.stopped == "model_unavailable" and result.draft is None

    def test_a_tool_failure_is_an_observation_not_a_crash(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        tools.fail["get_employee_info"] = ToolCallError("unavailable", "timed out")
        model.script(
            *DECIDER,
            turn("Who is she?", "get_employee_info"),
            turn("Check it.", CHECK),
            turn("Approve.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert result.steps[0].observation == "[unavailable] timed out"
        assert result.draft is not None

    def test_a_turn_without_a_tool_call_is_nudged(
        self, model: FakeModel, env: Env, tools: LocalTools
    ) -> None:
        number = env.request(PRIYA, "MON-27")
        model.script(
            *DECIDER,
            FakeReply(text="Thought: I think it is fine."),
            turn("Check it.", CHECK),
            turn("Approve.", proposal()),
        )
        model.script(*CRITIC, critique())

        result = run(model, env, tools, number)

        assert result.draft is not None and result.model_calls == 3


@pytest.mark.parametrize(
    ("text", "thought"),
    [
        ("Thought: Check the bundle.", "Check the bundle."),
        ("Some preamble\nThought: Check **this** <b>now</b>.", "Check this now."),
        ("No thought line here.", ""),
        ("", ""),
        ("Thought: " + "x" * 1000, "x" * 300),
    ],
)
def test_only_the_thought_line_is_kept(text: str, thought: str) -> None:
    from kestrel.agent.loop import thought_of

    assert thought_of(text) == thought
