"""Rules-first: the deterministic engine decides, the policy gate checks, no model is asked.

Run on a submitted request: mark it "checking policy", get the engine's evaluation from
``check_policy`` (it runs where the full records are), propose exactly what the engine
said, and apply the gate. Writing the decision back is the graph's job, after the gate.

Line-scoped (``lines=[...]``, ADR 0028): the engine still evaluates the whole request, and
the run decides the projection of those lines, without the request-level checks.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import GateLimits, GateResult, Proposal, apply_gate
from kestrel.domain.models import Outcome
from kestrel.domain.policy_engine import RequestSignals
from kestrel.orchestration.pipelines import PipelineResult, scope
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
