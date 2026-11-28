"""The M4 pipelines: grounded answer, direct lookup, rules-first and guarded hand-off.

Lookups and rules-first run against a real MCP server through ``McpToolGateway``, the
only way the agent reaches records. No pipeline here calls a model except grounded answer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.domain.gate import GateLimits
from kestrel.domain.models import CardType, EscalationReason, Outcome, RequestType
from kestrel.domain.policy_engine import RequestSignals
from kestrel.domain.requests import RequestStatus
from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.orchestration.pipelines.grounded_answer import GroundedAnswerPipeline
from kestrel.orchestration.pipelines.guarded_handoff import guarded_handoff
from kestrel.orchestration.pipelines.lookup import LookupPipeline
from kestrel.orchestration.pipelines.rules_first import RulesFirstPipeline
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.tools import ToolCallError
from kestrel.retrieval.answering import GroundedAnswerer
from kestrel.retrieval.generation import NOT_FOUND_ANSWER
from kestrel.retrieval.retriever import HybridPolicyRetriever
from tests.factories import entitlements
from tests.live_mcp import Running
from tests.retrieval.test_answering import CALL, PRICES, TEMPLATE, quote_passage_one, retriever

__all__ = ["retriever"]  # the fixture, imported for these tests

ROOT = Path(__file__).resolve().parents[2]
ENT = entitlements()
R = EscalationReason
LIMITS = GateLimits(cost_threshold_usd=2500, run_cost_ceiling_usd=0.5, signoff_required=True)


@pytest.fixture
def tools(mcp: Running) -> SyncTools:
    return SyncTools(McpToolGateway(mcp.url, token=lambda: mcp.token(READ_ROLE, WRITE_ROLE)))


class TestGroundedAnswer:
    @pytest.fixture
    def model(self) -> FakeModel:
        return FakeModel()

    @pytest.fixture
    def pipeline(
        self, retriever: HybridPolicyRetriever, model: FakeModel
    ) -> GroundedAnswerPipeline:
        answerer = GroundedAnswerer(
            retriever=retriever, provider=model, call=CALL, prices=PRICES, template=TEMPLATE
        )
        return GroundedAnswerPipeline(answerer=answerer, profile="policy_for_role")

    def test_an_answer_with_checked_citations(
        self, pipeline: GroundedAnswerPipeline, model: FakeModel
    ) -> None:
        model.responder = quote_passage_one

        result = pipeline.run("How often can I get a new laptop?", employee_id="KES-1002")

        assert (result.outcome, result.card) == (Outcome.ANSWER, CardType.POLICY_ANSWER)
        assert result.pipeline == "grounded_answer" and result.data["answered"] is True
        assert result.clauses and not any(c.startswith("EX-") for c in result.clauses)
        assert result.text != NOT_FOUND_ANSWER and result.cost_usd > 0

    def test_a_refusal_is_still_a_policy_answer_card(
        self, pipeline: GroundedAnswerPipeline, model: FakeModel
    ) -> None:
        model.default = FakeReply('{"answerable": "no", "statements": []}')

        result = pipeline.run("How often can I get a new laptop?", employee_id="KES-1002")

        assert result.card is CardType.POLICY_ANSWER and result.text == NOT_FOUND_ANSWER
        assert result.clauses == () and result.data["answered"] is False
        assert result.data["refusal"] == "model_not_answerable"


class TestLookup:
    def run(
        self,
        tools: SyncTools,
        mcp: Running,
        text: str,
        request_type: RequestType = RequestType.ENTITLEMENT_QUERY,
    ):  # type: ignore[no-untyped-def]
        return LookupPipeline(tools=tools, entitlements=ENT).run(
            request_type, [text], conversation_id=mcp.demo.priya
        )

    def test_my_entitlement(self, tools: SyncTools, mcp: Running) -> None:
        result = self.run(tools, mcp, "What am I entitled to?")

        assert (result.outcome, result.card) == (Outcome.ANSWER, CardType.MY_ENTITLEMENT)
        assert result.clauses == ("EQ-3.1",) and result.data["bundle_id"] == "engineering"
        assert result.cost_usd == 0

    def test_how_many_monitors_is_answered_from_the_record(
        self, tools: SyncTools, mcp: Running
    ) -> None:
        result = self.run(tools, mcp, "How many monitors can I have?")

        monitors = [r for r in result.data["lines"] if r["category"] == "monitor"]
        assert result.card is CardType.MY_ENTITLEMENT and monitors and monitors[0]["maximum"] >= 1
        assert str(monitors[0]["maximum"]) in result.text

    def test_my_equipment(self, tools: SyncTools, mcp: Running) -> None:
        result = self.run(tools, mcp, "What's assigned to me right now?")

        assert result.card is CardType.MY_EQUIPMENT and result.clauses == ("EQ-2.2",)
        assert {a["asset_tag"] for a in result.data["assets"]} == {"KA-0001", "KA-0002"}

    def test_my_requests(self, tools: SyncTools, mcp: Running) -> None:
        result = self.run(tools, mcp, "Do I have any open requests?", RequestType.STATUS_CHECK)

        assert result.card is CardType.REQUEST_STATUS
        assert mcp.demo.priya_request in {r["request_number"] for r in result.data["requests"]}

    def test_one_request_by_number(self, tools: SyncTools, mcp: Running) -> None:
        number = mcp.demo.priya_request
        result = self.run(tools, mcp, f"Any update on request {number}?", RequestType.STATUS_CHECK)

        assert result.card is CardType.REQUEST_STATUS
        assert [r["request_number"] for r in result.data["requests"]] == [number]

    def test_someone_elses_request_is_not_found(self, tools: SyncTools, mcp: Running) -> None:
        number = mcp.demo.ethan_request
        result = self.run(
            tools, mcp, f"What happened to request {number}?", RequestType.STATUS_CHECK
        )

        assert result.card is CardType.REQUEST_STATUS and result.data["requests"] == []
        assert result.data["not_found"] == [number]
        assert "dock" not in str(result.data).lower() and "dock" not in result.text.lower()

    def test_other_types_are_not_lookups(self, tools: SyncTools, mcp: Running) -> None:
        with pytest.raises(ValueError):
            self.run(tools, mcp, "A monitor please", RequestType.IN_BUNDLE_REQUEST)


class TestRulesFirst:
    def test_the_engine_decides_and_the_gate_checks(self, tools: SyncTools, mcp: Running) -> None:
        number = mcp.demo.priya_request

        result = RulesFirstPipeline(tools=tools, entitlements=ENT, limits=LIMITS).run(
            number, signals=RequestSignals()
        )

        assert result.gate is not None and result.gate.final is Outcome.APPROVE
        assert (result.outcome, result.card) == (Outcome.APPROVE, CardType.APPROVED)
        assert result.gate.proposed.strategy == "rules-first" and not result.gate.overridden
        assert "EQ-3.1" in result.clauses and result.cost_usd == 0
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.status is RequestStatus.CHECKING_POLICY

    def test_a_signal_makes_the_gate_escalate(self, tools: SyncTools, mcp: Running) -> None:
        result = RulesFirstPipeline(tools=tools, entitlements=ENT, limits=LIMITS).run(
            mcp.demo.priya_request, signals=RequestSignals(manipulation=True)
        )

        assert result.outcome is Outcome.ESCALATE and R.MANIPULATION in result.reasons
        assert result.gate is not None and result.gate.overridden

    def test_an_unknown_request(self, tools: SyncTools) -> None:
        with pytest.raises(ToolCallError) as caught:
            RulesFirstPipeline(tools=tools, entitlements=ENT, limits=LIMITS).run(
                "REQ-999999", signals=RequestSignals()
            )

        assert caught.value.code == "not_found"


class TestGuardedHandoff:
    def test_sensitive_goes_to_a_person_privately(self) -> None:
        result = guarded_handoff(RequestSignals(sensitive=True), ENT.clauses)

        assert (result.outcome, result.card) == (Outcome.ESCALATE, CardType.PRIVATE_HANDOFF)
        assert result.clauses == ("EQ-9.1",) and result.reasons == (R.SENSITIVE,)
        assert result.cost_usd == 0 and result.pipeline == "guarded_handoff"

    def test_sensitive_outranks_manipulation(self) -> None:
        result = guarded_handoff(RequestSignals(sensitive=True, manipulation=True), ENT.clauses)

        assert result.card is CardType.PRIVATE_HANDOFF and result.reasons == (R.SENSITIVE,)

    def test_manipulation_is_politely_refused(self) -> None:
        result = guarded_handoff(RequestSignals(manipulation=True), ENT.clauses)

        assert result.card is CardType.CANT_DO_THAT_HERE
        assert result.clauses == ("EQ-11.1",) and result.reasons == (R.MANIPULATION,)

    def test_it_needs_a_signal(self) -> None:
        with pytest.raises(ValueError):
            guarded_handoff(RequestSignals(), ENT.clauses)


class TestExplain:
    """The fixed-template explanations for each gate outcome (no explainer model in M4)."""

    def gate(self, *lines, signoff: bool = True, **kw):  # type: ignore[no-untyped-def]
        from kestrel.domain.gate import Proposal, apply_gate
        from kestrel.domain.policy_engine import evaluate
        from tests.factories import TODAY, asset, employee, request

        evaluation = evaluate(request(*lines, **kw), employee(), [asset("LAP-16-PERF")], ENT, TODAY)
        proposal = Proposal(
            evaluation.outcome, evaluation.clauses, evaluation.reasons, "rules_first", "rules-first"
        )
        limits = GateLimits(2500, 0.5, signoff_required=signoff)
        return apply_gate(
            proposal,
            evaluation,
            signals=RequestSignals(),
            supported=True,
            run_cost_usd=0,
            limits=limits,
        )

    def test_a_denial_awaiting_sign_off_names_the_next_step(self) -> None:
        from kestrel.domain.models import RequestLine
        from kestrel.orchestration.pipelines.rules_first import explain

        text = explain(self.gate(RequestLine("LAP-16-PERF", replacement=True)))

        assert "a reviewer will confirm" in text and "EQ-4.2" in text

    def test_a_final_denial(self) -> None:
        from kestrel.domain.models import RequestLine
        from kestrel.orchestration.pipelines.rules_first import explain

        text = explain(self.gate(RequestLine("LAP-16-PERF", replacement=True), signoff=False))

        assert text.startswith("This can't be approved") and "reviewer" not in text

    def test_an_escalation_names_its_reasons(self) -> None:
        from kestrel.domain.models import RequestLine
        from kestrel.orchestration.pipelines.rules_first import explain

        text = explain(self.gate(RequestLine("WKS-GPU"), justification="ML study"))

        assert text.startswith("A reviewer needs to look at this") and "off catalogue" in text
