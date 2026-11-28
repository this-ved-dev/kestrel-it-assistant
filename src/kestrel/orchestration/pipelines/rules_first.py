"""Rules-first: the deterministic engine decides, the policy gate checks, no model is asked.

Run on a submitted request: mark it "checking policy", get the engine's evaluation from
``check_policy`` (it runs where the full records are), propose exactly what the engine
said, and apply the gate. Writing the decision back is the graph's job, after the gate.

It decides in-bundle, replacement, over-limit and multi-item requests (ADR 0035). An
escalation gets a code-written case summary for the reviewer (ADR 0025): the engine's
escalating checks, by line, and the clauses to decide under.

Line-scoped (``lines=[...]``, ADR 0028): the engine still evaluates the whole request, and
the run decides the projection of those lines, without the request-level checks.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import GateLimits, GateResult, Proposal, apply_gate
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.policy_engine import Evaluation, RequestSignals, RuleCheck, line_index
from kestrel.orchestration.pipelines import CaseSummary, PipelineResult, scope
from kestrel.orchestration.policy_check import evaluation_from_view
from kestrel.orchestration.tools import SyncTools


@dataclass(frozen=True)
class RulesFirstPipeline:
    """Decides a submitted request with the engine and the gate."""

    tools: SyncTools
    entitlements: Entitlements
    limits: GateLimits

    def run(
        self,
        request_number: str,
        *,
        signals: RequestSignals,
        run_cost_usd: float = 0.0,
        lines: Sequence[int] | None = None,
    ) -> PipelineResult:
        """Decide the request, or only ``lines`` of it.

        Raises:
            ToolCallError: If a tool fails (an unknown request is ``not_found``).
            PolicyCheckError: If ``check_policy`` returns something that isn't an evaluation.
            ValueError: If ``lines`` names lines the request doesn't have.
        """
        number = {"request_number": request_number}
        self.tools.call("mark_checking_policy", number, sensitive=signals.sensitive)
        whole = self.tools.call("check_policy", number, sensitive=signals.sensitive)
        view, evaluation = scope(whole, evaluation_from_view(whole, self.entitlements), lines)
        proposal = Proposal(
            outcome=evaluation.outcome,
            clauses=evaluation.clauses,
            reasons=evaluation.reasons,
            pipeline="rules_first",
            strategy="rules-first",
        )
        gate = apply_gate(
            proposal,
            evaluation,
            signals=signals,
            supported=True,  # the engine's clauses are the support
            run_cost_usd=run_cost_usd,
            limits=self.limits,
            multi_item=len(evaluation.lines) > 1,
        )
        return PipelineResult(
            pipeline="rules_first",
            strategy="rules-first",
            outcome=gate.final,
            card=gate.card,
            clauses=gate.clauses,
            reasons=gate.reasons,
            next_steps=gate.next_steps,
            text=explain(gate),
            data={"total_cost_usd": evaluation.total_cost_usd, "lines": view["lines"]},
            gate=gate,
            case_summary=self._summary(gate, evaluation),
        )

    def _summary(self, gate: GateResult, evaluation: Evaluation) -> CaseSummary | None:
        """Why a reviewer is needed and what to decide, for an escalation; else None."""
        if gate.final is not Outcome.ESCALATE:
            return None
        escalating = [c for c in evaluation.checks if c.outcome is Outcome.ESCALATE]
        on_lines = [c for c in escalating if line_index(c.rule) is not None]
        on_request = [c for c in escalating if line_index(c.rule) is None]
        several = len(evaluation.lines) > 1
        why = [
            f"{f'Line {_number(c)}: ' if several else ''}{_sentence(c.detail)}." for c in on_lines
        ]
        if on_request:
            lead = (
                "Every item is within entitlement"
                if several and not on_lines
                else "For the request as a whole"
            )
            issues = "; ".join(self._issue(c, evaluation) for c in on_request)
            why.append(f"{lead}; {issues}.")
        if not why:  # the gate escalated what the engine didn't: say which rule fired
            reasons = ", ".join(r.value.replace("_", " ") for r in gate.reasons)
            why.append(f"The policy gate escalated this request ({reasons}).")
        clauses = ", ".join(gate.clauses) or "the Equipment Standard"
        scope_note = "; each item's own outcome is on the request" if several else ""
        return CaseSummary(
            why=" ".join(why),
            next_step=f"Approve or deny under {clauses}{scope_note}.",
        )

    def _issue(self, check: RuleCheck, evaluation: Evaluation) -> str:
        if check.reason is EscalationReason.OVER_COST_THRESHOLD:
            return (
                f"the request total (${evaluation.total_cost_usd:,}) is over the "
                f"${self.entitlements.exception_threshold_usd:,} exception threshold"
            )
        return check.detail[:1].lower() + check.detail[1:]


def _number(check: RuleCheck) -> int:
    """The 1-based request line a line check is about."""
    index = line_index(check.rule)
    assert index is not None
    return index + 1


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:].rstrip(".")


def explain(gate: GateResult) -> str:
    """A fixed-template explanation of the gate's decision (no explainer model in M4)."""
    clauses = ", ".join(gate.clauses)
    if gate.final is Outcome.APPROVE:
        return f"Approved under {clauses}."
    if gate.final is Outcome.DENY:
        steps = (
            f" See {', '.join(gate.next_steps)} for what you can do next."
            if gate.next_steps
            else ""
        )
        if gate.status.value == "awaiting_signoff":
            return f"This can't be approved under {clauses}; a reviewer will confirm.{steps}"
        return f"This can't be approved under {clauses}.{steps}"
    reasons = ", ".join(r.value.replace("_", " ") for r in gate.reasons)
    return f"A reviewer needs to look at this ({reasons})."
