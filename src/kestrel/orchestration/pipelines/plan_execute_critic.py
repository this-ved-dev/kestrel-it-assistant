"""Plan-and-execute with a separate critic, for over-limit requests with a justification (ADR 0026).

1. **Gather** deterministically, through MCP: mark the request "checking policy", read its
   context and the engine's evaluation (``check_policy``). The pipeline passes only the
   request number it was given; no model chooses what is read.
2. **Draft** (role ``decider``, ``planner.v1``): a structured recommendation with cited
   clauses, a rationale, why a person must look and a suggested next step.
3. **Critique** (role ``critic``, ``critic.v1``): accept, revise (with issues) or escalate.
4. **Revise** up to :data:`MAX_REVISIONS` times, as loop turns on the planner's prompt, so
   each revision reads the previous prefix from the cache. Then escalate.
5. **Gate**: the proposal and the engine's evaluation go to :func:`apply_gate`, which has
   the final say. For this type it escalates whenever a justification exceeds a limit.

Code, not the model, decides what counts: cited clause IDs that aren't real sections are
dropped, model text is reduced to plain text, a model failure or unusable reply escalates
with a fixed case summary, and the employee's card text is a fixed template.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from opentelemetry import trace

from kestrel.domain.cost import Prices, cost_usd
from kestrel.domain.entitlements import Entitlements
from kestrel.domain.gate import DECISIONS, GateLimits, GateResult, Proposal, apply_gate
from kestrel.domain.llm import CallSettings, LLMError, LLMResult
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.policy_docs import Document
from kestrel.domain.policy_engine import Evaluation, RequestSignals
from kestrel.domain.prompts import Json, Message, Prompt, PromptTemplate, TextBlock, build_prompt
from kestrel.orchestration.pipelines import (
    LINE_SCOPE_NOTE,
    CaseSummary,
    PipelineResult,
    scope,
    scoped_request,
)
from kestrel.orchestration.pipelines.rules_first import explain
from kestrel.orchestration.policy_check import evaluation_from_view
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.models import ModelProvider
from kestrel.retrieval.corpus import quarantine_superseded
from kestrel.telemetry.redaction import sensitive_content

PIPELINE = "plan_execute_critic"
STRATEGY = "plan-execute-critic"
PLANNER_TEMPLATE_ID = "planner.v1"
CRITIC_TEMPLATE_ID = "critic.v1"
MAX_REVISIONS = 2
PUBLIC_VISIBILITY = "all"
RATIONALE_MAX_CHARS = 600
SUMMARY_FIELD_MAX_CHARS = 400
ISSUE_MAX_CHARS = 300
MAX_ISSUES = 5
CLAUSE_MAX_CHARS = 40

R = EscalationReason
_SPAN_KIND = "openinference.span.kind"
_tracer = trace.get_tracer(__name__)

DRAFT_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": [o.value for o in DECISIONS]},
        "clauses": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
        "why": {"type": "string"},
        "next_step": {"type": "string"},
    },
    "required": ["outcome", "clauses", "rationale", "why", "next_step"],
}
VERDICTS = ("accept", "revise", "escalate")
CRITIQUE_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "issues"],
}

# Why a person must look, when no checked draft says so. Fixed text, never model output.
_STOPPED = {
    "critic_escalated": "The checker found the drafted recommendation unsound, so it comes "
    "with no recommendation.",
    "revision_cap": f"The drafted recommendation was still not accepted after "
    f"{MAX_REVISIONS} revisions, so it comes with no recommendation.",
    "model_error": "The assistant could not draft a checked recommendation (the model call "
    "failed).",
    "malformed_output": "The assistant could not draft a checked recommendation (the model's "
    "reply was unusable).",
    "run_cost_ceiling": "The run reached its model-spend ceiling before a recommendation was "
    "checked.",
}


@dataclass(frozen=True)
class ModelStep:
    """One role's model call: the provider, the role's settings and prices, the template."""

    provider: ModelProvider
    call: CallSettings
    prices: Prices
    template: PromptTemplate


@dataclass(frozen=True)
class PolicyContext:
    """The Equipment Standard as the stable policy context (ADR 0004, breakpoint 2).

    Attributes:
        codes: The section IDs in it.
        text: The sections, one ``## <ID> <title>`` heading each.
    """

    codes: frozenset[str]
    text: str


def policy_context(documents: Sequence[Document]) -> PolicyContext:
    """The coded sections of current policy documents every employee may read.

    Superseded versions are left out, as the index leaves them out, and so are restricted
    documents (such as executive equipment), so the same prefix serves every class.
    """
    current, _ = quarantine_superseded(list(documents))
    sections = [
        (s.code, s.title, s.text)
        for doc in current
        if doc.visibility == PUBLIC_VISIBILITY
        for s in doc.sections
        if s.code
    ]
    body = "\n\n".join(f"## {code} {title}\n\n{text}" for code, title, text in sections)
    return PolicyContext(
        codes=frozenset(code for code, _, _ in sections),
        text=f"IT Equipment Standard, current version:\n\n{body}",
    )


_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_TAG = re.compile(r"<[^>]*>")
_URL = re.compile(r"(?:\bhttps?://|\bwww\.)\S*", re.IGNORECASE)
_MARKUP = re.compile(r"[*`#<>|~\[\]]")


def plain_text(text: str, limit: int) -> str:
    """Model text as one plain line: no Markdown, HTML, links or emoji, at most ``limit``."""
    text = _MD_LINK.sub(r"\1", text)
    text = _TAG.sub(" ", text)
    text = _URL.sub(" ", text)
    text = _MARKUP.sub("", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("So", "Cs", "Co"))
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] if " " in text[:limit] else text[:limit]
    return text


class _Unusable(Exception):
    """A model reply that doesn't fit its schema."""


@dataclass(frozen=True)
class Draft:
    """A drafted recommendation, checked by code.

    Attributes:
        outcome: The proposed decision.
        clauses: Cited section IDs that exist, in the order cited.
        dropped: Cited IDs that don't exist (removed).
        rationale: Plain text.
        why: Why a person must look, plain text (may be empty).
        next_step: Suggested next step for the reviewer, plain text (may be empty).
    """

    outcome: Outcome
    clauses: tuple[str, ...]
    dropped: tuple[str, ...]
    rationale: str
    why: str
    next_step: str

    def for_critic(self) -> str:
        """The draft as the critic reads it (valid clauses only)."""
        return json.dumps(
            {
                "outcome": self.outcome.value,
                "clauses": list(self.clauses),
                "rationale": self.rationale,
                "why": self.why,
                "next_step": self.next_step,
            },
            ensure_ascii=False,
        )


@dataclass(frozen=True)
class Critique:
    """The critic's verdict, with plain-text issues."""

    verdict: str
    issues: tuple[str, ...]


def parse_draft(text: str, allowed: frozenset[str]) -> Draft:
    """Read the planner's reply.

    Raises:
        _Unusable: If it isn't the schema's object.
    """
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise TypeError("not an object")
        outcome = Outcome(data["outcome"])
        if outcome not in DECISIONS:
            raise ValueError(f"{outcome} is not a decision")
        raw = data["clauses"]
        fields = [data[k] for k in ("rationale", "why", "next_step")]
        if not isinstance(raw, list) or not all(isinstance(c, str) for c in [*raw, *fields]):
            raise TypeError("clauses must be a list of strings and fields must be strings")
    except (ValueError, KeyError, TypeError) as exc:
        raise _Unusable(str(exc)) from exc
    cited = _unique(c.strip().upper() for c in raw if c.strip())
    rationale, why, next_step = fields
    return Draft(
        outcome=outcome,
        clauses=tuple(c for c in cited if c in allowed),
        dropped=tuple(plain_text(c, CLAUSE_MAX_CHARS) for c in cited if c not in allowed),
        rationale=plain_text(rationale, RATIONALE_MAX_CHARS),
        why=plain_text(why, SUMMARY_FIELD_MAX_CHARS),
        next_step=plain_text(next_step, SUMMARY_FIELD_MAX_CHARS),
    )


def parse_critique(text: str) -> Critique:
    """Read the critic's reply.

    Raises:
        _Unusable: If it isn't the schema's object.
    """
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise TypeError("not an object")
        verdict, issues = data["verdict"], data["issues"]
        if verdict not in VERDICTS:
            raise ValueError(f"unknown verdict {verdict!r}")
        if not isinstance(issues, list) or not all(isinstance(i, str) for i in issues):
            raise TypeError("issues must be a list of strings")
    except (ValueError, KeyError, TypeError) as exc:
        raise _Unusable(str(exc)) from exc
    cleaned = (plain_text(i, ISSUE_MAX_CHARS) for i in issues)
    return Critique(verdict, tuple(i for i in cleaned if i)[:MAX_ISSUES])


@dataclass(frozen=True)
class _Case:
    """Everything gathered for one request, before any model is asked."""

    evaluation: Evaluation
    lines: list[Any]
    facts: str
    employee_text: str
    allowed: frozenset[str]


@dataclass(frozen=True)
class _Loop:
    """How the draft-critique loop ended.

    ``status`` is ``accepted``, ``critic_escalated``, ``revision_cap``, ``model_error``,
    ``malformed_output`` or ``run_cost_ceiling``.
    """

    status: str
    draft: Draft | None
    revisions: int
    spent: float
    dropped: tuple[str, ...]
    failure: str | None = None


@dataclass(frozen=True)
class PlanExecuteCriticPipeline:
    """Drafts, critiques and revises a recommendation; the policy gate decides."""

    tools: SyncTools
    entitlements: Entitlements
    limits: GateLimits
    planner: ModelStep
    critic: ModelStep
    policy: PolicyContext

    def run(
        self,
        request_number: str,
        *,
        signals: RequestSignals,
        run_cost_usd: float = 0.0,
        lines: Sequence[int] | None = None,
    ) -> PipelineResult:
        """Decide the request, or only ``lines`` of it (ADR 0028).

        A line-scoped run gives the models only those lines and their engine checks, and
        the gate only their evaluation, without the request-level checks.

        Raises:
            ToolCallError: If a tool fails (an unknown request is ``not_found``).
            PolicyCheckError: If ``check_policy`` returns something that isn't an evaluation.
            ValueError: If ``lines`` names lines the request doesn't have.
        """
        with (
            sensitive_content() if signals.sensitive else nullcontext(),
            _tracer.start_as_current_span(PIPELINE, attributes={_SPAN_KIND: "CHAIN"}) as span,
        ):
            case = self._gather(request_number, signals, lines)
            loop = self._loop(case, run_cost_usd)
            proposal, supported = _proposal(loop, case.evaluation)
            gate = apply_gate(
                proposal,
                case.evaluation,
                signals=signals,
                supported=supported,
                run_cost_usd=run_cost_usd + loop.spent,
                limits=self.limits,
                multi_item=len(case.evaluation.lines) > 1,
            )
            span.set_attributes(
                {
                    "kestrel.pipeline": PIPELINE,
                    "kestrel.pipeline.status": loop.status,
                    "kestrel.pipeline.revisions": loop.revisions,
                    "kestrel.pipeline.dropped_clauses": len(loop.dropped),
                    "kestrel.cost_usd": loop.spent,
                    "kestrel.gate.proposed": proposal.outcome.value,
                    "kestrel.gate.final": gate.final.value,
                }
            )
            return PipelineResult(
                pipeline=PIPELINE,
                strategy=STRATEGY,
                outcome=gate.final,
                card=gate.card,
                clauses=gate.clauses,
                reasons=gate.reasons,
                next_steps=gate.next_steps,
                text=explain(gate),
                data={
                    "total_cost_usd": case.evaluation.total_cost_usd,
                    "lines": case.lines,
                    "status": loop.status,
                    "revisions": loop.revisions,
                    "dropped_clauses": list(loop.dropped),
                    "failure": loop.failure,
                },
                gate=gate,
                cost_usd=loop.spent,
                case_summary=self._summary(loop, gate, case.evaluation),
            )

    # --- gather ----------------------------------------------------------------------------

    def _gather(
        self, request_number: str, signals: RequestSignals, lines: Sequence[int] | None
    ) -> _Case:
        number = {"request_number": request_number}
        self.tools.call("mark_checking_policy", number, sensitive=signals.sensitive)
        # The requester's records: never on the client span, as in the decision graph.
        context = scoped_request(
            self.tools.call("get_request_context", number, sensitive=True), lines
        )
        whole = self.tools.call("check_policy", number, sensitive=signals.sensitive)
        view, evaluation = scope(whole, evaluation_from_view(whole, self.entitlements), lines)
        bundle_clause = context["entitlements"].get("bundle_clause")
        allowed = self.policy.codes | set(_engine_clauses(evaluation))
        if bundle_clause:
            allowed |= {bundle_clause}
        return _Case(
            evaluation=evaluation,
            lines=view["lines"],
            facts=_facts(request_number, context, evaluation, scoped=lines is not None),
            employee_text=_employee_text(context["request"]),
            allowed=frozenset(allowed),
        )

    # --- draft, critique, revise -----------------------------------------------------------

    def _loop(self, case: _Case, run_cost_usd: float) -> _Loop:
        spent = 0.0
        dropped: tuple[str, ...] = ()
        prompt = build_prompt(
            role="decider",
            template=self.planner.template,
            policy_context=self.policy.text,
            request_context=case.facts,
            employee_text=case.employee_text,
            output_schema=DRAFT_SCHEMA,
        )
        draft: Draft | None = None
        for attempt in range(MAX_REVISIONS + 1):
            if run_cost_usd + spent > self.limits.run_cost_ceiling_usd:
                return _Loop("run_cost_ceiling", draft, attempt, spent, dropped)
            llm, cost, error = self._complete(
                self.planner, prompt, "draft" if attempt == 0 else "revise", attempt
            )
            spent += cost
            if llm is None:
                return _Loop("model_error", draft, attempt, spent, dropped, error)
            try:
                draft = parse_draft(llm.text, case.allowed)
            except _Unusable:
                return _Loop("malformed_output", draft, attempt, spent, dropped)
            dropped = _unique([*dropped, *draft.dropped])

            if run_cost_usd + spent > self.limits.run_cost_ceiling_usd:
                return _Loop("run_cost_ceiling", draft, attempt, spent, dropped)
            critic_prompt = self._critic_prompt(case, draft)
            reply, cost, error = self._complete(self.critic, critic_prompt, "critique", attempt)
            spent += cost
            if reply is None:
                return _Loop("model_error", draft, attempt, spent, dropped, error)
            try:
                critique = parse_critique(reply.text)
            except _Unusable:
                return _Loop("malformed_output", draft, attempt, spent, dropped)
            if critique.verdict == "accept":
                return _Loop("accepted", draft, attempt, spent, dropped)
            if critique.verdict == "escalate":
                return _Loop("critic_escalated", draft, attempt, spent, dropped)
            if attempt == MAX_REVISIONS:
                return _Loop("revision_cap", draft, attempt, spent, dropped)
            prompt = prompt.with_turn(
                Message("assistant", (TextBlock(llm.text),)),
                Message("user", (TextBlock(_revision_request(critique, draft)),)),
            )
        raise AssertionError("unreachable: the loop returns on its last attempt")

    def _critic_prompt(self, case: _Case, draft: Draft) -> Prompt:
        removed = (
            f"Clause IDs the code removed from the draft because no such section exists: "
            f"{', '.join(draft.dropped)}."
            if draft.dropped
            else "The code removed no clause IDs from the draft."
        )
        context = f"{case.facts}\n\n{removed}\n\n<draft>\n{draft.for_critic()}\n</draft>"
        return build_prompt(
            role="critic",
            template=self.critic.template,
            policy_context=self.policy.text,
            request_context=context,
            employee_text=case.employee_text,
            output_schema=CRITIQUE_SCHEMA,
        )

    @staticmethod
    def _complete(
        step: ModelStep, prompt: Prompt, name: str, attempt: int
    ) -> tuple[LLMResult | None, float, str | None]:
        """One traced model call: (result or None, cost, error type or None)."""
        with _tracer.start_as_current_span(f"{PIPELINE}.{name}") as span:
            span.set_attributes(
                {
                    _SPAN_KIND: "LLM",
                    "kestrel.model.role": prompt.role,
                    "kestrel.prompt.template_id": prompt.template_id,
                    "kestrel.prompt.template_version": prompt.template_version,
                    "kestrel.pipeline.attempt": attempt,
                    "llm.invocation.max_tokens": step.call.max_tokens,
                }
            )
            try:
                llm = step.provider.complete(prompt, step.call)
            except LLMError as exc:
                span.set_attribute("kestrel.llm.error", type(exc).__name__)
                return None, 0.0, type(exc).__name__
            cost = cost_usd(llm, step.prices)
            prompt_tokens = llm.input_tokens + llm.cache_read_tokens + llm.cache_write_tokens
            span.set_attributes(
                {
                    "llm.model_name": llm.model,
                    "llm.token_count.prompt": prompt_tokens,
                    "llm.token_count.prompt_details.cache_read": llm.cache_read_tokens,
                    "llm.token_count.prompt_details.cache_write": llm.cache_write_tokens,
                    "llm.token_count.completion": llm.output_tokens,
                    "llm.token_count.total": prompt_tokens + llm.output_tokens,
                    "kestrel.cost_usd": cost,
                }
            )
            if name == "critique":
                try:
                    span.set_attribute("kestrel.critic.verdict", parse_critique(llm.text).verdict)
                except _Unusable:
                    span.set_attribute("kestrel.critic.verdict", "malformed")
            return llm, cost, None

    # --- summary ---------------------------------------------------------------------------

    def _summary(self, loop: _Loop, gate: GateResult, evaluation: Evaluation) -> CaseSummary:
        """The reviewer's case summary: the accepted draft's, or fixed text."""
        exceptions = self.entitlements.clauses.exceptions
        fixed_next = (
            f"Review the engine's evaluation and the employee's justification under the "
            f"exceptions process ({exceptions})."
        )
        draft = loop.draft
        if loop.status == "accepted" and draft is not None:
            next_step = draft.next_step or fixed_next
            if gate.final is not draft.outcome:
                why = (
                    f"The drafted recommendation was {draft.outcome.value}, but the policy "
                    f"gate escalated it: {gate.override_reason}."
                )
                return CaseSummary(why=why, next_step=next_step)
            return CaseSummary(why=draft.why or _engine_why(evaluation), next_step=next_step)
        why = f"{_engine_why(evaluation)} {_STOPPED[loop.status]}"
        return CaseSummary(why=why, next_step=fixed_next)


def _proposal(loop: _Loop, evaluation: Evaluation) -> tuple[Proposal, bool]:
    """The proposal for the gate, and whether checked policy supports it.

    Only a draft the critic accepted, citing at least one real clause, is support. Any
    other ending is an escalation with no supporting policy.
    """
    draft = loop.draft
    if loop.status == "accepted" and draft is not None:
        reasons: tuple[EscalationReason, ...] = ()
        if draft.outcome is Outcome.ESCALATE:
            reasons = evaluation.reasons or (R.NO_SUPPORTING_POLICY,)
        proposal = Proposal(draft.outcome, draft.clauses, reasons, PIPELINE, STRATEGY)
        return proposal, bool(draft.clauses)
    reasons = _unique([*evaluation.reasons, R.NO_SUPPORTING_POLICY])
    clauses = draft.clauses if draft is not None else ()
    return Proposal(Outcome.ESCALATE, clauses, reasons, PIPELINE, STRATEGY), False


def _revision_request(critique: Critique, draft: Draft) -> str:
    issues = [f"- {i}" for i in critique.issues] or ["- The checker gave no specific issue."]
    if draft.dropped:
        issues.append(
            f"- These clause IDs don't exist and were removed: {', '.join(draft.dropped)}."
        )
    return (
        "A checker reviewed your draft and asked for a revision:\n"
        + "\n".join(issues)
        + "\nReply with the whole revised draft as the same JSON object."
    )


def _engine_clauses(evaluation: Evaluation) -> list[str]:
    return [
        *evaluation.clauses,
        *evaluation.next_steps,
        *(c for line in evaluation.lines for c in line.clauses),
        *(c for check in evaluation.checks for c in check.clauses),
    ]


def _engine_why(evaluation: Evaluation) -> str:
    reasons = ", ".join(r.value.replace("_", " ") for r in evaluation.reasons)
    if not reasons:
        return f"The policy engine's outcome is {evaluation.outcome.value}."
    return f"The policy engine escalates this ({reasons})."


def _facts(
    number: str, context: Mapping[str, Any], evaluation: Evaluation, *, scoped: bool = False
) -> str:
    """The trusted facts for the request context. No employee-written text.

    ``scoped``: a line-scoped run, so the context's request holds only its lines, and the
    evaluation has no request total or request-level checks.
    """
    request, employee = context["request"], context["employee"]
    entitlements = context["entitlements"]
    out = [
        f"Request {number}, type {request['request_type']}, delivery "
        f"{request.get('delivery') or 'not given'}.",
        "Requested lines:",
    ]
    for line in request["lines"]:
        item = line["item_id"] or "an item not in the catalogue"
        extra = ", replacement" if line["replacement"] else ""
        if line.get("replaces_asset_tag"):
            extra += f" of {line['replaces_asset_tag']}"
        out.append(f"- {item} x{line['quantity']}{extra}")
    out.append(
        f"Requester: {employee['title']}, {employee['employment_type']}, status "
        f"{employee['status']}, work arrangement {employee['work_arrangement']}, bundle "
        f"{entitlements.get('bundle_name') or 'none'} "
        f"({entitlements.get('bundle_clause') or 'no bundle clause'})."
    )
    out.append("Bundle allowances:")
    for row in entitlements["lines"]:
        refresh = f", next refresh {row['next_refresh']}" if row.get("next_refresh") else ""
        out.append(
            f"- {row['category']}: {', '.join(row['items'])}; maximum {row['maximum']}, "
            f"held {row['held']}, remaining {row['remaining']}{refresh}"
        )
    out.append("Equipment on record:")
    for asset in context["equipment"] or []:
        faults = ", ".join(f"{f['status']} on {f['logged_on']}" for f in asset["faults"])
        out.append(
            f"- {asset['asset_tag']}: {asset['item_id']} ({asset['category']}), "
            f"{asset['state']}, under warranty {'yes' if asset['under_warranty'] else 'no'}, "
            f"faults {faults or 'none'}"
        )
    if not context["equipment"]:
        out.append("- none")
    engine = (
        f"outcome {evaluation.outcome.value}; reasons "
        f"{', '.join(r.value for r in evaluation.reasons) or 'none'}; clauses "
        f"{', '.join(evaluation.clauses) or 'none'}"
    )
    if scoped:
        out.append(LINE_SCOPE_NOTE)
        out.append(f"Policy engine, for these lines: {engine}.")
    else:
        out.append(
            f"Policy engine: {engine}; request total ${evaluation.total_cost_usd:,}, "
            f"cost tier {evaluation.cost_tier}."
        )
    out.append("Engine checks:")
    for check in evaluation.checks:
        out.append(
            f"- {check.rule}: {check.outcome.value} [{', '.join(check.clauses)}] {check.detail}"
        )
    return "\n".join(out)


def _employee_text(request: Mapping[str, Any]) -> str:
    """What the employee wrote: untrusted, for the delimited part of the prompt."""
    parts = [
        f"Request summary: {request.get('summary') or ''}",
        f"Justification: {request.get('justification') or 'none given'}",
    ]
    descriptions = [line["description"] for line in request["lines"] if line.get("description")]
    if descriptions:
        parts.append("Item descriptions: " + "; ".join(descriptions))
    return "\n".join(parts)


def _unique[T](items: Iterable[T]) -> tuple[T, ...]:
    return tuple(dict.fromkeys(items))
