"""Rules-first: the deterministic engine decides, the policy gate checks, no model is asked.

Run on a submitted request: mark it "checking policy", get the engine's evaluation from
``check_policy`` (it runs where the full records are), propose exactly what the engine
said, and apply the gate. Writing the decision back is the graph's job, after the gate.
"""

from __future__ import annotations

from dataclasses import dataclass

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import GateLimits, GateResult, Proposal, apply_gate
from kestrel.domain.models import Outcome
from kestrel.domain.policy_engine import RequestSignals
from kestrel.orchestration.pipelines import PipelineResult
from kestrel.orchestration.policy_check import evaluation_from_view
from kestrel.orchestration.tools import SyncTools


@dataclass(frozen=True)
class RulesFirstPipeline:
    """Decides a submitted request with the engine and the gate."""

    tools: SyncTools
    entitlements: Entitlements
    limits: GateLimits

    def run(
        self, request_number: str, *, signals: RequestSignals, run_cost_usd: float = 0.0
    ) -> PipelineResult:
        """Decide the request.

        Raises:
            ToolCallError: If a tool fails (an unknown request is ``not_found``).
            PolicyCheckError: If ``check_policy`` returns something that isn't an evaluation.
        """
        number = {"request_number": request_number}
        self.tools.call("mark_checking_policy", number, sensitive=signals.sensitive)
        view = self.tools.call("check_policy", number, sensitive=signals.sensitive)
        evaluation = evaluation_from_view(view, self.entitlements)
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
        )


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
