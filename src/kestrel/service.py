"""The application service: everything the UI does, in one place (brief sections 4, 7, 8).

- :meth:`Service.read_request` runs intake (the guard and the form's fields). Nothing is
  stored: the text waits in memory, for ``draft_ttl_s``, for the employee to confirm it.
- :meth:`Service.submit` stores the confirmed request and decides it:

  - a sensitive request is handed to a person privately, with no model call, no steps
    and no free text stored;
  - a failed screen, suspected manipulation or a spent daily budget sends the structured
    fields to a person, with no free text and no model call;
  - otherwise the agent runs over MCP and the policy gate decides. Any failure during the
    run escalates (fail closed).

- :meth:`Service.review_queue` and :meth:`Service.review` are for reviewers: active,
  flagged as reviewers, and never on their own requests. A run left unfinished past its
  deadline is escalated first, so it appears in the queue.
- :meth:`Service.ask_policy` answers from the passages the employee may see.

Model-backed actions count against a per-employee hourly limit, and every model call is
refused once the day's spend passes the cap. Logs carry the run's ID and never free text.
"""

from __future__ import annotations

import logging
import secrets
import threading
import uuid
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from kestrel.agent.decide import RunDecision, conclude
from kestrel.agent.intake import MAX_TEXT, Intake, IntakeResult
from kestrel.agent.loop import AGENT_TEMPLATE_ID, CRITIC_TEMPLATE_ID, DecisionAgent
from kestrel.agent.reflection import plain
from kestrel.app_config import ServiceSettings
from kestrel.domain.eligibility import evaluate_for
from kestrel.domain.entitlements import CatalogueItem, Entitlements, visible_catalogue
from kestrel.domain.gate import GateLimits
from kestrel.domain.ledger import LedgerDraft
from kestrel.domain.models import (
    Delivery,
    Employee,
    EmployeeStatus,
    EquipmentRequest,
    EscalationReason,
    Outcome,
    RequestLine,
    RequestType,
)
from kestrel.domain.policy_engine import visibility_class
from kestrel.domain.requests import (
    DecisionRecord,
    NewRequest,
    RequestRecord,
    RequestStateError,
    RequestStatus,
    Step,
    UnknownRequestError,
)
from kestrel.domain.router_rules import apply_rules
from kestrel.logs import log_context
from kestrel.ports.clock import Clock
from kestrel.ports.records import RecordAccess
from kestrel.ports.runs import RunStore, UsageLog
from kestrel.ports.tools import RunTools
from kestrel.retrieval.answering import AnswerOutcome

R = EscalationReason
POLICY_PROFILE = "policy_for_role"
MAX_QUANTITY = 10
MAX_QUESTION = 500
MAX_REVIEW_NOTE = 500
LABELS = {
    RequestStatus.RECEIVED: "Received",
    RequestStatus.CHECKING_POLICY: "Being checked",
    RequestStatus.APPROVED: "Approved",
    RequestStatus.AWAITING_SIGNOFF: "Waiting for a reviewer's sign-off",
    RequestStatus.DENIED: "Denied",
    RequestStatus.ESCALATED: "With a reviewer",
    RequestStatus.CLOSED: "Closed",
}
PRIVATE_REPLY = (
    "Thank you. This goes privately to a person in IT, who will contact you. Nothing you "
    "wrote has been stored."
)
HANDOFF_REPLY = "A person in IT will check this request and reply here."
SENSITIVE_QUESTION_REPLY = (
    "This sounds personal, so a person should help. Use the Request page and IT will "
    "contact you privately."
)
_log = logging.getLogger(__name__)

type Action = Literal["approve", "deny", "close"]


class ServiceError(Exception):
    """An action the service refused. ``message`` is safe to show the employee.

    Codes: ``invalid``, ``not_found``, ``forbidden``, ``expired``, ``conflict``,
    ``rate_limited``, ``spend_cap``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


class PolicyAnswerer(Protocol):
    """Answers a policy question from the passages an employee may see."""

    def answer(self, question: str, employee_id: str, profile: str) -> AnswerOutcome:
        """The answer, or a refusal."""
        ...


@dataclass(frozen=True)
class Form:
    """What intake read, for the employee to confirm. Empty fields when private or unscreened."""

    draft_id: str
    private: bool
    manipulation: bool
    screened: bool
    item_id: str | None
    description: str
    quantity: int
    replacement: bool
    delivery: Delivery | None
    reason: str | None


@dataclass(frozen=True)
class Confirmed:
    """The fields the employee confirmed (or filled in) and submitted."""

    item_id: str | None
    description: str = ""
    quantity: int = 1
    replacement: bool = False
    delivery: Delivery = Delivery.OFFICE
    reason: str | None = None


@dataclass(frozen=True)
class RequestView:
    """One request as the employee sees it. A private one has no steps."""

    request_number: str
    summary: str
    status: RequestStatus
    label: str
    text: str
    clauses: tuple[str, ...]
    steps: tuple[Step, ...]
    private: bool
    created_at: datetime


@dataclass(frozen=True)
class QueueItem:
    """One case in the review queue. A private case shows only who and where."""

    request_number: str
    employee_id: str
    name: str
    office: str
    status: RequestStatus
    label: str
    private: bool
    summary: str
    why: str
    clauses: tuple[str, ...]
    steps: tuple[Step, ...]


@dataclass(frozen=True)
class CitedSection:
    """A policy section an answer cites, with the passage it rests on."""

    code: str
    title: str
    document: str
    text: str


@dataclass(frozen=True)
class PolicyAnswer:
    """A cited answer, or a plain refusal."""

    text: str
    answered: bool
    sections: tuple[CitedSection, ...]


@dataclass
class _Draft:
    employee_id: str
    text: str | None  # None for a private request: its text is never kept
    result: IntakeResult
    expires: float
    request_number: str | None = None


@dataclass
class Service:
    """The use cases behind the four pages."""

    records: RecordAccess
    runs: RunStore
    usage: UsageLog
    entitlements: Entitlements
    intake: Intake
    agent: DecisionAgent
    answerer: PolicyAnswerer
    tools_for: Callable[[str, str], RunTools]
    limits: GateLimits
    settings: ServiceSettings
    review_within: str
    run_deadline_s: float
    clock: Clock
    timer: Clock
    _drafts: dict[str, _Draft] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # --- employees and the catalogue -------------------------------------------------------

    def employee(self, employee_id: str) -> Employee:
        """The HR record, or ``not_found``."""
        with self.records.reading() as view:
            found = view.directory.get(employee_id)
        if found is None:
            raise ServiceError("not_found", "No such employee.")
        return found

    def catalogue(self, employee_id: str) -> list[CatalogueItem]:
        """The catalogue items this employee may see."""
        employee = self.employee(employee_id)
        return visible_catalogue(self.entitlements, visibility_class(employee, self.entitlements))

    # --- requests --------------------------------------------------------------------------

    def read_request(self, employee_id: str, text: str) -> Form:
        """Screen the text and read the form's fields. Nothing is stored.

        Raises:
            ServiceError: ``invalid``, ``rate_limited`` or ``spend_cap``.
        """
        employee = self.employee(employee_id)
        if not text.strip() or len(text) > MAX_TEXT:
            raise ServiceError("invalid", f"Write 1 to {MAX_TEXT} characters.")
        self._allow(employee_id, "request")
        with self.records.reading() as view:
            assets = view.inventory.assets_of(employee_id)
            names = {e.employee_id: e.name for e in view.directory.all()}
        result = self.intake.read(text, employee=employee, assets=assets, names=names)
        self._spent(employee_id, result.cost_usd)
        draft_id = secrets.token_urlsafe(16)
        with self._lock:
            self._expire()
            self._drafts[draft_id] = _Draft(
                employee_id=employee_id,
                text=None if result.private else text,
                result=result,
                expires=self._now_s() + self.settings.draft_ttl_s,
            )
        _log.info("request read", extra={"employee_id": employee_id, "kind": _kind(result)})
        return Form(
            draft_id=draft_id,
            private=result.private,
            manipulation=result.manipulation,
            screened=result.screened,
            item_id=result.item_id,
            description=result.description,
            quantity=result.quantity,
            replacement=result.replacement,
            delivery=result.delivery,
            reason=result.reason,
        )

    def submit(self, employee_id: str, draft_id: str, confirmed: Confirmed) -> RequestView:
        """Store the confirmed request and decide it. Submitting twice returns the same one.

        Raises:
            ServiceError: ``expired`` (no such draft for this employee), ``invalid``.
        """
        with self._lock:
            self._expire()
            draft = self._drafts.get(draft_id)
        if draft is None or draft.employee_id != employee_id:
            raise ServiceError("expired", "That request expired. Please write it again.")
        if draft.request_number is not None:
            return self._view(self._get(draft.request_number))
        employee = self.employee(employee_id)
        new = self._new_request(employee, draft, draft_id, confirmed)
        run_id = uuid.uuid4().hex
        with log_context(request_id=run_id):
            record, started = self.runs.start(new)
            draft.request_number = record.request_number
            if started:
                self._decide(record, draft, run_id)
            _log.info("request submitted", extra={"request_number": record.request_number})
        return self._view(self._get(record.request_number))

    def my_requests(self, employee_id: str) -> list[RequestView]:
        """The employee's requests, newest first."""
        self.employee(employee_id)
        with self.records.reading() as view:
            records = view.requests.list_for_employee(employee_id)
        return [self._view(r) for r in sorted(records, key=lambda r: r.created_at, reverse=True)]

    # --- reviewers -------------------------------------------------------------------------

    def review_queue(self, reviewer_id: str) -> list[QueueItem]:
        """Cases waiting for a reviewer, oldest first; never the reviewer's own.

        Raises:
            ServiceError: ``forbidden`` unless the employee is an active reviewer.
        """
        self._reviewer(reviewer_id)
        self.sweep_unfinished()
        statuses = (RequestStatus.ESCALATED, RequestStatus.AWAITING_SIGNOFF)
        with self.records.reading() as view:
            records = view.requests.list_by_status(statuses)
            people = {e.employee_id: e for e in view.directory.all()}
        records = [r for r in records if r.employee_id != reviewer_id]
        return [self._queue_item(r, people[r.employee_id]) for r in records]

    def review(
        self, reviewer_id: str, request_number: str, action: Action, note: str
    ) -> RequestView:
        """Approve, deny or close a case, with a required note.

        Raises:
            ServiceError: ``forbidden``, ``not_found``, ``invalid`` or ``conflict``.
        """
        self._reviewer(reviewer_id)
        note = plain(note, MAX_REVIEW_NOTE)
        if not note:
            raise ServiceError("invalid", "Give a reason for the decision.")
        if action not in ("approve", "deny", "close"):
            raise ServiceError("invalid", "The action must be approve, deny or close.")
        record = self._get(request_number)
        if record.employee_id == reviewer_id:
            raise ServiceError("forbidden", "You can't review your own request.")
        previous = record.decision
        outcome, status = {
            "approve": (Outcome.APPROVE, RequestStatus.APPROVED),
            "deny": (Outcome.DENY, RequestStatus.DENIED),
            "close": (previous.outcome if previous else Outcome.ESCALATE, RequestStatus.CLOSED),
        }[action]
        clauses = previous.clauses if previous else ()
        event = (
            "close"
            if action == "close"
            else "signoff"
            if record.status is RequestStatus.AWAITING_SIGNOFF and action == "deny"
            else "override"
        )
        decision = DecisionRecord(
            outcome=outcome,
            status=status,
            clauses=clauses,
            reasons=(),
            pipeline="review",
            strategy="reviewer",
            trace_id=previous.trace_id if previous else None,
            explanation=f"A reviewer {_past(action)} this request: {note}",
        )
        ledger = self._ledger(
            record,
            event=event,
            actor=reviewer_id,
            pipeline="review",
            strategy="reviewer",
            proposed=previous.outcome.value if previous else "escalate",
            final=outcome.value,
            status=status,
            clauses=clauses,
            reasons=(),
            rules=(),
            override=note if event == "override" else None,
            cost=0.0,
            trace_id=previous.trace_id if previous and previous.trace_id else None,
        )
        try:
            updated = self.runs.review(
                request_number,
                expected=record.status,
                decision=decision,
                reviewer_id=reviewer_id,
                note=note,
                ledger=ledger,
            )
        except RequestStateError as exc:
            raise ServiceError("conflict", "This case has changed. Reload the queue.") from exc
        _log.info("reviewed", extra={"request_number": request_number, "status": status.value})
        return self._view(updated)

    def sweep_unfinished(self) -> list[str]:
        """Escalate every run left unfinished past its deadline. Returns their numbers."""
        cutoff = self.timer.now() - timedelta(seconds=self.run_deadline_s + 60)
        swept = []
        for record in self.runs.unfinished_since_before(cutoff):
            try:
                self._escalate(record, R.FLAGGED_FOR_REVIEW, "The run did not finish in time.")
                swept.append(record.request_number)
            except (RequestStateError, UnknownRequestError):
                continue  # finished or swept by someone else meanwhile
        return swept

    # --- policy questions ------------------------------------------------------------------

    def ask_policy(self, employee_id: str, question: str) -> PolicyAnswer:
        """A cited answer from the passages this employee may see, or a plain refusal.

        Raises:
            ServiceError: ``invalid``, ``rate_limited`` or ``spend_cap``.
        """
        self.employee(employee_id)
        question = question.strip()
        if not question or len(question) > MAX_QUESTION:
            raise ServiceError("invalid", f"Ask in 1 to {MAX_QUESTION} characters.")
        names: dict[str, str] = {}
        rules = apply_rules([question], requester_id=employee_id, names=names)
        if rules.signals.sensitive:
            return PolicyAnswer(SENSITIVE_QUESTION_REPLY, answered=False, sections=())
        self._allow(employee_id, "question")
        outcome = self.answerer.answer(question, employee_id, POLICY_PROFILE)
        self._spent(employee_id, outcome.cost_usd)
        passages = {c.chunk.chunk_id: c.chunk.text for c in outcome.retrieval.passages}
        sections = tuple(
            dict.fromkeys(
                CitedSection(c.section_code, c.section_title, c.title, passages.get(c.chunk_id, ""))
                for c in outcome.answer.citations
            )
        )
        return PolicyAnswer(outcome.answer.text, answered=outcome.answered, sections=sections)

    # --- deciding --------------------------------------------------------------------------

    def _decide(self, record: RequestRecord, draft: _Draft, run_id: str) -> None:
        result = draft.result
        if record.private:
            self._escalate(record, R.SENSITIVE, "Sensitive: handed to a person privately.")
            return
        if not result.screened:
            self._escalate(record, R.FLAGGED_FOR_REVIEW, "The automatic screen could not run.")
            return
        if result.manipulation:
            self._escalate(record, R.MANIPULATION, "It claims an approval or asks about others.")
            return
        if not self._budget_left():
            self._escalate(record, R.RUN_COST_CEILING, "Today's model budget is spent.")
            return
        try:
            decision = self._run_agent(record, result.cost_usd)
            self.runs.finalise(
                record.request_number,
                decision=self._decision_record(decision, run_id),
                steps=decision.steps,
                notes=(),
                ledger=self._run_ledger(record, decision, run_id, result.cost_usd),
            )
            _log.info(
                "decided",
                extra={
                    "request_number": record.request_number,
                    "status": decision.gate.status.value,
                    "cost_usd": round(decision.cost_usd, 6),
                    "steps": len(decision.steps),
                },
            )
        except Exception as exc:  # any failure escalates; the log keeps the type only
            _log.error(
                "decision failed",
                extra={"request_number": record.request_number, "error": type(exc).__name__},
            )
            # If it finished before the failure, the stored decision stands.
            with suppress(RequestStateError):
                self._escalate(record, R.FLAGGED_FOR_REVIEW, "The decision run failed.")

    def _run_agent(self, record: RequestRecord, intake_cost: float) -> RunDecision:
        assert record.request is not None
        with self.records.reading() as view:
            employee = view.directory.get(record.employee_id)
            assets = view.inventory.assets_of(record.employee_id)
        assert employee is not None
        evaluation = evaluate_for(
            record.request,
            record.request_type,
            employee,
            assets,
            self.entitlements,
            self.clock.today(),
        )
        tools = self.tools_for(record.employee_id, record.request_number)
        result = self.agent.run(
            record,
            tools,
            visibility_class=visibility_class(employee, self.entitlements),
            prior_cost_usd=intake_cost,
        )
        self._spent(record.employee_id, result.cost_usd)
        return conclude(
            result,
            record,
            evaluation,
            tools,
            self.limits,
            review_within=self.review_within,
            prior_cost_usd=intake_cost,
        )

    def _escalate(self, record: RequestRecord, reason: EscalationReason, note: str) -> None:
        """Escalate a request to a person in code, with no model call."""
        run_id = uuid.uuid4().hex
        self.runs.flag(record.request_number, note, by="code")
        text = PRIVATE_REPLY if record.private else HANDOFF_REPLY
        decision = DecisionRecord(
            outcome=Outcome.ESCALATE,
            status=RequestStatus.ESCALATED,
            clauses=(),
            reasons=(reason,),
            pipeline="service",
            strategy="code",
            trace_id=run_id,
            explanation=text,
        )
        steps = (
            ()
            if record.private
            else (Step("gate", "", "policy gate", {}, f"Escalated. {note}", "code"),)
        )
        self.runs.finalise(
            record.request_number,
            decision=decision,
            steps=steps,
            notes=(),
            ledger=self._ledger(
                record,
                event="decision",
                actor="kestrel-agent",
                pipeline="service",
                strategy="code",
                proposed="escalate",
                final="escalate",
                status=RequestStatus.ESCALATED,
                clauses=(),
                reasons=(reason,),
                rules=(),
                override=None,
                cost=0.0,
                trace_id=run_id,
            ),
        )
        _log.info(
            "escalated by code",
            extra={"request_number": record.request_number, "kind": reason.value},
        )

    def _decision_record(self, decision: RunDecision, run_id: str) -> DecisionRecord:
        gate = decision.gate
        return DecisionRecord(
            outcome=gate.final,
            status=gate.status,
            clauses=gate.clauses,
            reasons=gate.reasons,
            pipeline="agent",
            strategy="react-reflect",
            trace_id=run_id,
            explanation=decision.explanation,
        )

    def _run_ledger(
        self, record: RequestRecord, decision: RunDecision, run_id: str, intake_cost: float
    ) -> LedgerDraft:
        gate = decision.gate
        return self._ledger(
            record,
            event="decision",
            actor="kestrel-agent",
            pipeline="agent",
            strategy="react-reflect",
            proposed=gate.proposed.outcome.value,
            final=gate.final.value,
            status=gate.status,
            clauses=gate.clauses,
            reasons=gate.reasons,
            rules=tuple(r.name for r in gate.rules if r.fired),
            override=gate.override_reason,
            cost=intake_cost + decision.cost_usd,  # the whole request: intake and agent
            trace_id=run_id,
            prompts=(
                f"{AGENT_TEMPLATE_ID}@{self.agent.template.version}",
                f"{CRITIC_TEMPLATE_ID}@{self.agent.critic_template.version}",
            ),
        )

    def _ledger(  # noqa: PLR0913
        self,
        record: RequestRecord,
        *,
        event: str,
        actor: str,
        pipeline: str,
        strategy: str,
        proposed: str,
        final: str,
        status: RequestStatus,
        clauses: Sequence[str],
        reasons: Sequence[EscalationReason],
        rules: Sequence[str],
        override: str | None,
        cost: float,
        trace_id: str | None,
        prompts: Sequence[str] = (),
    ) -> LedgerDraft:
        return LedgerDraft(
            event=event,
            request_number=record.request_number,
            trace_id=trace_id or uuid.uuid4().hex,
            recorded_at=self.timer.now(),
            actor=actor,
            pipeline=pipeline,
            strategy=strategy,
            proposed=proposed,
            final=final,
            status=status.value,
            clauses=tuple(clauses),
            reasons=tuple(r.value for r in reasons),
            rules_fired=tuple(rules),
            override_reason=override,
            prompt_versions=tuple(prompts),
            run_cost_usd=cost,
        )

    # --- building requests -----------------------------------------------------------------

    def _new_request(
        self, employee: Employee, draft: _Draft, key: str, confirmed: Confirmed
    ) -> NewRequest:
        result = draft.result
        if result.private:
            return NewRequest(
                employee_id=employee.employee_id,
                conversation_id=f"web:{key}",
                idempotency_key=key,
                summary="Private request",
                request_type=RequestType.SENSITIVE,
                request=None,
                private=True,
            )
        if not 1 <= confirmed.quantity <= MAX_QUANTITY:
            raise ServiceError("invalid", f"Quantity must be 1 to {MAX_QUANTITY}.")
        visible = {i.item_id: i for i in self.catalogue(employee.employee_id)}
        item = visible.get(confirmed.item_id or "")
        if confirmed.item_id is not None and item is None:
            raise ServiceError("invalid", "Choose an item from the catalogue, or Something else.")
        keep_text = result.screened and not result.manipulation
        description = plain(confirmed.description, 200) if keep_text and item is None else ""
        if keep_text and item is None and not description:
            raise ServiceError("invalid", "Describe the item you need.")
        reason = (plain(confirmed.reason, 300) or None) if keep_text else None
        line = RequestLine(
            item.item_id if item else None, confirmed.quantity, confirmed.replacement, description
        )
        typed = replace(result, item_id=line.item_id, replacement=line.replacement)
        return NewRequest(
            employee_id=employee.employee_id,
            conversation_id=f"web:{key}",
            idempotency_key=key,
            summary=item.name if item else (description[:60] or "Something else"),
            request_type=typed.request_type,
            request=EquipmentRequest(employee.employee_id, line, confirmed.delivery, reason),
            request_text=draft.text if keep_text else None,
        )

    # --- views and checks ------------------------------------------------------------------

    def _view(self, record: RequestRecord) -> RequestView:
        decision = record.decision
        return RequestView(
            request_number=record.request_number,
            summary=record.summary,
            status=record.status,
            label=LABELS[record.status],
            text=decision.explanation if decision else "Being checked.",
            clauses=decision.clauses if decision else (),
            steps=() if record.private else record.steps,
            private=record.private,
            created_at=record.created_at,
        )

    def _queue_item(self, record: RequestRecord, person: Employee) -> QueueItem:
        decision = record.decision
        if record.private:
            return QueueItem(
                record.request_number,
                person.employee_id,
                person.name,
                person.office.value,
                record.status,
                LABELS[record.status],
                private=True,
                summary="Private request",
                why="Sensitive: contact the employee privately.",
                clauses=(),
                steps=(),
            )
        reasons = ", ".join(
            r.value.replace("_", " ") for r in (decision.reasons if decision else ())
        )
        why = record.flag.reason if record.flag else (decision.explanation if decision else "")
        return QueueItem(
            record.request_number,
            person.employee_id,
            person.name,
            person.office.value,
            record.status,
            LABELS[record.status],
            private=False,
            summary=record.summary,
            why=f"{why} ({reasons})" if reasons and reasons not in why else why,
            clauses=decision.clauses if decision else (),
            steps=record.steps,
        )

    def _get(self, request_number: str) -> RequestRecord:
        with self.records.reading() as view:
            record = view.requests.get(request_number)
        if record is None:
            raise ServiceError("not_found", "No such request.")
        return record

    def _reviewer(self, reviewer_id: str) -> Employee:
        try:
            reviewer = self.employee(reviewer_id)
        except ServiceError:
            raise ServiceError("forbidden", "Only active reviewers can do this.") from None
        if not reviewer.is_reviewer or reviewer.status is not EmployeeStatus.ACTIVE:
            raise ServiceError("forbidden", "Only active reviewers can do this.")
        return reviewer

    def _allow(self, employee_id: str, kind: str) -> None:
        if not self._budget_left():
            raise ServiceError(
                "spend_cap", "The assistant has reached today's limit. Try tomorrow."
            )
        since = self.timer.now() - timedelta(hours=1)
        if not self.usage.try_use(
            employee_id, kind, limit=self.settings.requests_per_hour, since=since
        ):
            raise ServiceError("rate_limited", "Too many requests this hour. Try again later.")

    def _budget_left(self) -> bool:
        now = self.timer.now().astimezone(UTC)
        midnight = datetime(now.year, now.month, now.day, tzinfo=UTC)
        return self.usage.cost_since(midnight) < self.settings.daily_spend_usd

    def _spent(self, employee_id: str, usd: float) -> None:
        if usd > 0:
            self.usage.add_cost(employee_id, usd)

    def _expire(self) -> None:
        now = self._now_s()
        for key in [k for k, d in self._drafts.items() if d.expires <= now]:
            del self._drafts[key]

    def _now_s(self) -> float:
        return self.timer.now().timestamp()


def _kind(result: IntakeResult) -> str:
    if result.private:
        return "private"
    if not result.screened:
        return "unscreened"
    return "manipulation" if result.manipulation else "request"


def _past(action: str) -> str:
    return {"approve": "approved", "deny": "denied", "close": "closed"}[action]
