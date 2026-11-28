"""The Activity presenter: which steps a run shows, and what each step may say (ADR 0037)."""

from __future__ import annotations

import json
from itertools import count

import pytest

from kestrel.domain.activity import (
    MAX_PAYLOAD_CHARS,
    PRIVATE_TITLE,
    WITHHELD,
    SpanRecord,
    Step,
    present,
    run_to_json,
)

_ids = count(1)
MS = 1_000_000


def span(
    name: str,
    *,
    trace: str = "t1",
    parent: SpanRecord | None = None,
    root: bool = False,
    start: int = 0,
    ms: int = 5,
    status: str = "OK",
    number: str | None = None,
    **attributes: object,
) -> SpanRecord:
    return SpanRecord(
        trace_id=trace,
        span_id=f"s{next(_ids)}",
        parent_id=None if root else (parent.span_id if parent else "elsewhere"),
        name=name,
        start_ns=start * MS,
        end_ns=(start + ms) * MS,
        status=status,
        attributes=attributes,  # type: ignore[arg-type]
        request_number=number,
    )


def steps(*spans: SpanRecord) -> list[Step]:
    [run] = present(spans)
    return list(run.steps)


def test_a_turn_is_one_run_whose_steps_are_in_order_and_whose_containers_are_hidden() -> None:
    turn = span("api.turn", root=True, ms=60)
    found = steps(
        turn,
        span("conversation.turn", parent=turn, start=1),
        span(
            "mcp.call get_my_profile",
            parent=turn,
            start=3,
            **{"input.value": '{"conversation_id": "c1"}', "output.value": '{"name": "Priya"}'},
        ),
        span("router", parent=turn, start=2, **{"kestrel.request_type": "in_bundle_request"}),
    )

    assert [s.title for s in found] == ["Routed as in_bundle_request", "get_my_profile"]
    tool = found[1]
    assert tool.kind == "tool" and tool.duration_ms == 5.0
    assert json.loads(tool.input or "") == {"conversation_id": "c1"}
    assert json.loads(tool.output or "") == {"name": "Priya"}


def test_runs_are_labelled_from_their_root_and_ordered_oldest_first() -> None:
    later = span("worker.job", trace="t2", root=True, start=100, number="REQ-000001")
    earlier = span("api.submit", trace="t1", root=True, start=10)

    runs = present([later, earlier])

    assert [(r.label, r.running) for r in runs] == [("Submit", False), ("Decision run", False)]
    assert runs[1].request_number == "REQ-000001"


def test_read_routes_and_unknown_roots_are_not_runs() -> None:
    assert present([span("api.request", root=True), span("api.start", trace="t2", root=True)]) == []


def test_a_decision_still_running_is_shown_without_its_root() -> None:
    call = span("mcp.call check_policy", number="REQ-000001", start=4)

    [run] = present([call])

    assert run.running and run.duration_ms is None and run.label == "Decision run"
    assert [s.title for s in run.steps] == ["check_policy"]


def test_a_turn_still_in_flight_is_not_shown_until_it_ends() -> None:
    assert present([span("router", **{"kestrel.request_type": "question"})]) == []


@pytest.mark.parametrize(
    "marker",
    [
        {"name": "router", "kestrel.router.sensitive": True},
        {"name": "conversation.handoff"},
        {"name": "decision.decide", "kestrel.pipeline": "guarded_handoff"},
    ],
    ids=["sensitive-route", "handoff-node", "guarded-pipeline"],
)
def test_a_private_run_shows_only_the_hand_off_marker(marker: dict[str, object]) -> None:
    turn = span("api.turn", root=True)
    name = str(marker.pop("name"))
    private = span(name, parent=turn, **marker)
    tool = span("mcp.call create_equipment_request", parent=turn, **{"tool.name": "x"})

    [run] = present([turn, private, tool])

    assert run.private
    assert [(s.kind, s.title) for s in run.steps] == [("private", PRIVATE_TITLE)]


def test_a_request_the_caller_says_is_private_shows_only_the_marker() -> None:
    job = span("worker.job", root=True, number="REQ-000009")
    call = span(
        "mcp.call record_decision",
        parent=job,
        number="REQ-000009",
        **{"input.value": '{"outcome": "escalate"}'},
    )

    [run] = present([job, call], private=frozenset({"REQ-000009"}))

    assert run.private and [s.title for s in run.steps] == [PRIVATE_TITLE]
    assert "escalate" not in json.dumps(run_to_json(run))


def test_a_redacted_tool_call_says_its_content_is_withheld() -> None:
    job = span("worker.job", root=True, number="REQ-000001")
    [step] = steps(
        job, span("mcp.call get_request_context", parent=job, **{"kestrel.content_redacted": True})
    )

    assert step.input is None and step.output is None
    assert ("Content", WITHHELD) in step.facts


def test_a_model_call_shows_the_model_tokens_and_cost_never_text() -> None:
    turn = span("api.turn", root=True)
    [step] = steps(
        turn,
        span(
            "model.call",
            parent=turn,
            ms=1200,
            **{
                "llm.model_name": "claude-haiku-4-5",
                "kestrel.model.role": "extractor",
                "kestrel.prompt.template_id": "extractor.v3",
                "llm.token_count.prompt": 900,
                "llm.token_count.completion": 40,
                "llm.token_count.prompt_details.cache_read": 4096,
                "llm.token_count.prompt_details.cache_write": 0,
                "kestrel.cost_usd": 0.00123,
            },
        ),
    )

    assert step.kind == "model" and step.title == "Model call: extractor"
    assert step.duration_ms == 1200.0
    facts = dict(step.facts)
    assert facts == {
        "Model": "claude-haiku-4-5",
        "Role": "extractor",
        "Prompt": "extractor.v3",
        "Tokens in": "900",
        "Tokens out": "40",
        "Cache read": "4096",
        "Cost": "$0.0012",
    }
    assert step.input is None and step.output is None


def test_a_react_turn_shows_its_step_the_tools_it_asked_for_and_the_verdict() -> None:
    run = span("react_reflect", root=False)
    decide = span(
        "react_reflect.decide",
        parent=run,
        number="REQ-000004",
        **{
            "kestrel.model.role": "decider",
            "kestrel.react.step": 1,
            "kestrel.react.tool_calls": ["check_policy", "propose_decision"],
        },
    )
    critique = span(
        "react_reflect.critique",
        parent=run,
        start=1,
        number="REQ-000004",
        **{
            "kestrel.model.role": "critic",
            "kestrel.react.verdict": "accept",
            "kestrel.react.error": "timeout",
        },
    )

    found = steps(run, decide, critique)

    assert [s.title for s in found] == ["Model call: decider, step 1", "Model call: critic"]
    assert dict(found[0].facts)["Asked for"] == "check_policy, propose_decision"
    assert dict(found[1].facts)["Verdict"] == "accept"
    assert dict(found[1].facts)["Error"] == "timeout"


def test_a_react_tool_call_carries_the_result_of_the_mcp_call_it_made() -> None:
    tool = span(
        "react_reflect.tool",
        number="REQ-000004",
        **{
            "tool.name": "get_requester_entitlements",
            "kestrel.react.step": 1,
            "kestrel.react.mcp_tool": "get_request_context",
            "kestrel.react.refused": False,
        },
    )
    call = span(
        "mcp.call get_request_context",
        parent=tool,
        number="REQ-000004",
        **{"output.value": '{"bundle": "design_ux"}'},
    )
    refused = span(
        "react_reflect.tool",
        start=9,
        number="REQ-000004",
        **{"tool.name": "rm_rf", "kestrel.react.refused": True},
    )

    found = steps(tool, call, refused)

    assert [s.title for s in found] == [
        "get_requester_entitlements (asked for by the model)",
        "rm_rf (asked for by the model)",
    ]
    assert json.loads(found[0].output or "") == {"bundle": "design_ux"}
    assert dict(found[0].facts)["MCP tool"] == "get_request_context"
    assert "Refused" in dict(found[1].facts) and found[1].output is None


def test_retrieval_shows_passage_ids_and_scores_and_no_passage_text() -> None:
    turn = span("api.turn", root=True)
    [step] = steps(
        turn,
        span(
            "retrieve",
            parent=turn,
            **{
                "kestrel.retrieval.profile": "policy_for_role",
                "kestrel.retrieval.supported": True,
                "retrieval.documents.0.document.id": "refresh_and_replacement.md#EQ-4.1#0",
                "retrieval.documents.0.document.score": 3.25,
                "retrieval.documents.0.document.content": "Laptops are refreshed every 48 months",
                "retrieval.documents.1.document.id": "role_bundles.md#EQ-3.4#0",
                "retrieval.documents.1.document.score": -1,
            },
        ),
    )

    assert step.title == "Searched the policy: 2 passages"
    assert ("#1", "refresh_and_replacement.md#EQ-4.1#0  score 3.25") in step.facts
    assert "48 months" not in repr(step)


def test_redacted_retrieval_says_its_passages_are_withheld() -> None:
    turn = span("api.turn", root=True)
    [step] = steps(
        turn,
        span(
            "retrieve",
            parent=turn,
            **{
                "kestrel.retrieval.profile": "policy_all",
                "kestrel.content_redacted": True,
                "kestrel.retrieval.supported": False,
                "kestrel.retrieval.reason": "below_min_score",
            },
        ),
    )

    assert step.title == "Searched the policy: 0 passages"
    assert ("Passages", WITHHELD) in step.facts and ("Reason", "below_min_score") in step.facts


def test_a_grounded_answer_shows_whether_it_answered_and_what_it_cited() -> None:
    turn = span("api.turn", root=True)
    [step] = steps(
        turn,
        span(
            "grounded_answer",
            parent=turn,
            **{
                "kestrel.answer.answered": False,
                "kestrel.answer.citations": ["EQ-4.1"],
                "kestrel.answer.refusal": "not_found",
                "kestrel.cost_usd": 0.01,
                "output.value": "the answer text",
            },
        ),
    )

    assert dict(step.facts) == {
        "Answered": "no",
        "Cited": "EQ-4.1",
        "Refusal": "not_found",
        "Cost": "$0.0100",
    }


def test_the_gate_shows_its_rules_and_the_decision_that_stands() -> None:
    job = span("worker.job", root=True, number="REQ-000003")
    [gate, wait] = steps(
        job,
        span(
            "policy_gate",
            parent=job,
            number="REQ-000003",
            **{
                "kestrel.gate.proposed": "deny",
                "kestrel.gate.engine_outcome": "deny",
                "kestrel.gate.final": "deny",
                "kestrel.gate.status": "awaiting_signoff",
                "kestrel.gate.rules_fired": ["gate.signoff_required"],
                "kestrel.gate.rules_passed": [],
                "kestrel.gate.clauses": ["EQ-4.1", "EQ-4.2"],
                "kestrel.gate.override_reason": "denials wait for sign-off",
            },
        ),
        span("decision.await_review", parent=job, start=2, number="REQ-000003"),
    )

    assert gate.kind == "gate" and gate.title == "Policy gate: deny"
    facts = dict(gate.facts)
    assert facts["Rules fired"] == "gate.signoff_required" and facts["Rules passed"] == "none"
    assert facts["Clauses"] == "EQ-4.1, EQ-4.2" and facts["Status"] == "awaiting_signoff"
    assert facts["Override"] == "denials wait for sign-off"
    assert (wait.kind, wait.title) == ("wait", "Waiting for a reviewer")


def test_the_router_shows_how_it_decided() -> None:
    turn = span("api.turn", root=True)
    [step] = steps(
        turn,
        span(
            "router",
            parent=turn,
            status="ERROR",
            **{
                "kestrel.request_type": "off_catalogue",
                "kestrel.pipeline": "react_reflect",
                "kestrel.router.source": "classifier",
                "kestrel.router.in_scope": True,
                "kestrel.router.rules_fired": ["manipulation.override"],
                "kestrel.router.type_confidence": 0.9,
                "llm.token_count.prompt": 42,
                "llm.token_count.completion": 32,
                "kestrel.router.cost_usd": 0.0003,
            },
        ),
    )

    assert not step.ok
    assert dict(step.facts) == {
        "Type": "off_catalogue",
        "Pipeline": "react_reflect",
        "Decided by": "classifier",
        "In scope": "yes",
        "Rules fired": "manipulation.override",
        "Confidence": "0.9",
        "Tokens in": "42",
        "Tokens out": "32",
        "Cost": "$0.0003",
    }


def test_a_long_or_non_json_payload_is_cut_and_shown_as_text() -> None:
    turn = span("api.turn", root=True)
    [long, plain] = steps(
        turn,
        span("mcp.call a", parent=turn, **{"output.value": json.dumps({"x": "y" * 9000})}),
        span("mcp.call b", parent=turn, start=1, **{"output.value": "not json"}),
    )

    assert long.output is not None and long.output.endswith("… (cut)")
    assert len(long.output) <= MAX_PAYLOAD_CHARS + 10
    assert plain.output == "not json"


def test_a_run_becomes_plain_json() -> None:
    job = span("worker.job", root=True, number="REQ-000001", ms=72)
    run = present([job, span("mcp.call x", parent=job, **{"input.value": "{}"})])[0]

    data = run_to_json(run)

    assert data["label"] == "Decision run" and data["duration_ms"] == 72.0
    assert data["steps"] == [
        {
            "kind": "tool",
            "title": "x",
            "duration_ms": 5.0,
            "ok": True,
            "facts": [],
            "input": "{}",
            "output": None,
        }
    ]
    json.dumps(data)
