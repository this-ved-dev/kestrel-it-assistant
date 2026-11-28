"""Concluding a run: the policy gate decides, and code flags what the gate escalates.

The agent only proposes. Here the deterministic gate (:func:`kestrel.domain.gate.apply_gate`)
weighs that proposal against the engine's own evaluation of the stored request, which the
caller computes from the records. Then:

- When the gate escalates and the agent didn't flag the request, the code calls
  ``flag_for_human_review`` itself. The step is labelled ``by="code"``, and the server
  records the flag as the code's. If that call fails, the request still escalates.
- A step for the gate says what it decided and why.
- The explanation for the employee is plain text written by code, except the model's
  ``why`` on an approval, which the code has already made plain and the critic accepted.
  A denial waiting for sign-off is never called final.
"""

from __future__ import annotations

from dataclasses import dataclass

from kestrel.agent.loop import AgentResult, observe
from kestrel.agent.reflection import Draft, plain, unique
from kestrel.domain.eligibility import signals_for
from kestrel.domain.gate import GateLimits, GateResult, Proposal, apply_gate
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.policy_engine import Evaluation
from kestrel.domain.requests import RequestRecord, RequestStatus, Step
from kestrel.ports.tools import RunTools, ToolCallError

PIPELINE = "agent"
STRATEGY = "react-reflect"
REVIEW_QUEUE = "IT Equipment Review"
R = EscalationReason


@dataclass(frozen=True)
class RunDecision:
    """A concluded run, ready to be stored.

    Attributes:
        gate: The gate's decision; ``gate.final`` and ``gate.status`` stand.
        steps: The agent's steps, then any flag the code made, then the gate.
        cost_usd: Model spend of the agent's run (not the intake).
        flagged: The request was flagged for review, by the agent or the code.
        explanation: Plain text for the employee.
        draft: The proposal the critic accepted, or None.
    """

    gate: GateResult
    steps: tuple[Step, ...]
    cost_usd: float
    flagged: bool
    explanation: str
    draft: Draft | None


def conclude(
    result: AgentResult,
    record: RequestRecord,
    evaluation: Evaluation,
    tools: RunTools,
    limits: GateLimits,
    *,
    review_within: str,
    prior_cost_usd: float = 0.0,
) -> RunDecision:
    """Apply the gate to the agent's result and flag the request if the gate escalates.

    Args:
        result: What the agent did.
        record: The stored request the run was for.
        evaluation: The engine's evaluation of that request, from the records.
        tools: The run's tools (the code flag goes through them).
        limits: The gate's thresholds and the sign-off flag.
        review_within: How soon a reviewer acts, for the explanation.
        prior_cost_usd: Model spend already charged to the request (the intake).
    """
    draft = result.draft
    if draft is not None:
        reasons = draft.reasons if draft.outcome is Outcome.ESCALATE else ()
        proposal = Proposal(draft.outcome, draft.clauses, reasons, PIPELINE, STRATEGY)
        supported = bool(draft.clauses)
    else:
        extra = R.FLAGGED_FOR_REVIEW if result.flagged else R.NO_SUPPORTING_POLICY
        reasons = unique([*evaluation.reasons, extra])
        proposal = Proposal(Outcome.ESCALATE, evaluation.clauses, reasons, PIPELINE, STRATEGY)
        supported = result.flagged and bool(evaluation.clauses)
    gate = apply_gate(
        proposal,
        evaluation,
        signals=signals_for(record.request_type),
        supported=supported,
        run_cost_usd=prior_cost_usd + result.cost_usd,
        limits=limits,
        flagged=result.flagged,
    )
    steps = list(result.steps)
    flagged = result.flagged
    if gate.final is Outcome.ESCALATE and not flagged:
        step, flagged = _flag_by_code(gate, record, tools)
        steps.append(step)
    steps.append(_gate_step(gate))
    return RunDecision(
        gate=gate,
        steps=tuple(steps),
        cost_usd=result.cost_usd,
        flagged=flagged,
        explanation=explain(gate, draft, review_within=review_within),
        draft=draft,
    )


def explain(gate: GateResult, draft: Draft | None, *, review_within: str) -> str:
    """What the employee is told, in plain text."""
    clauses = ", ".join(gate.clauses) or "the IT Equipment Standard"
    if gate.final is Outcome.APPROVE:
        why = f" {draft.why}" if draft is not None else ""
        return f"Approved under {clauses}.{why}"
    if gate.final is Outcome.DENY and gate.status is RequestStatus.AWAITING_SIGNOFF:
        return (
            f"This looks outside the policy ({clauses}). A reviewer will check it, usually "
            f"within {review_within}, before anything is final."
        )
    if gate.final is Outcome.DENY:
        ways = ", ".join(gate.next_steps)
        return f"Not approved under {clauses}." + (f" Ways forward: {ways}." if ways else "")
    return (
        f"A reviewer in the {REVIEW_QUEUE} queue will look at this ({_words(gate.reasons)}), "
        f"usually within {review_within}. You'll see their decision here."
    )


def _flag_by_code(gate: GateResult, record: RequestRecord, tools: RunTools) -> tuple[Step, bool]:
    reason = plain(f"The policy gate escalated it: {_words(gate.reasons)}.", 500)
    arguments = {
        "employee_id": record.employee_id,
        "request": record.request_number,
        "reason": reason,
    }
    shown = {"reason": reason}
    try:
        ticket = tools.call("flag_for_human_review", arguments, by="code")
    except ToolCallError as exc:
        failed = f"[{exc.code}] {exc.message}"
        return Step("tool", "", "flag_for_human_review", shown, failed, "code"), False
    observation = observe("flag_for_human_review", ticket)
    return Step("tool", "", "flag_for_human_review", shown, observation, "code"), True


def _gate_step(gate: GateResult) -> Step:
    fired = [rule.name for rule in gate.rules if rule.fired]
    verdict = {
        Outcome.APPROVE: "Approved.",
        Outcome.DENY: "Denied, awaiting sign-off."
        if gate.status is RequestStatus.AWAITING_SIGNOFF
        else "Denied.",
        Outcome.ESCALATE: "Escalated.",
    }[gate.final]
    detail = gate.override_reason or (
        f"Rules fired: {', '.join(fired)}." if fired else "It agrees with the proposal."
    )
    return Step("gate", "", "policy gate", {}, plain(f"{verdict} {detail}"), "code")


def _words(reasons: tuple[EscalationReason, ...]) -> str:
    return ", ".join(r.value.replace("_", " ") for r in reasons) or "a person should look"
