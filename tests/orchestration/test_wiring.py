"""The composition root builds the orchestration pieces from config, with no paid calls."""

from __future__ import annotations

from pathlib import Path

from kestrel.config import Settings
from kestrel.factory import build_container, build_orchestration, build_tool_deps
from kestrel.orchestration.tools import SyncTools
from tests.live_mcp import ENVIRON, OFFLINE, Running

ROOT = Path(__file__).resolve().parents[2]


class NoGateway:
    async def call(
        self, tool: str, arguments: dict[str, object], *, sensitive: bool = False
    ) -> dict[str, object]:
        raise AssertionError("not called while wiring")


def test_roles_templates_and_limits_come_from_config(tmp_path: Path) -> None:
    settings = Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE}, ROOT)
    with build_container(settings, environ={}) as container:
        parts = build_orchestration(container, SyncTools(NoGateway()))

        assert parts.router.classifier.template.template_id == "router.v2"
        assert (
            parts.router.classifier.call.deployment
            == container.models.resolve("router").call.deployment
        )
        assert parts.extractor.template.template_id == "extractor.v3"
        assert parts.router.names["KES-1001"] == "Priya Raman"
        assert parts.rules_first.limits.cost_threshold_usd == 2500
        assert parts.rules_first.limits.signoff_required is True
        assert parts.grounded_answer.profile == "policy_for_role"
        assert (
            build_tool_deps(container).signoff_required is parts.rules_first.limits.signoff_required
        )


class TestDecisionGraphWiring:
    def test_the_factory_graph_decides_and_takes_a_review(self, mcp: Running) -> None:
        from kestrel.factory import (
            build_agent_tools,
            build_decision_graph,
            build_reviewer_tools,
            open_checkpointer,
        )
        from kestrel.orchestration.decision_graph import ReviewAction
        from tests.orchestration.test_decision_graph import MARCUS, submit

        number = submit(mcp, MARCUS, "wiring-graph", "laptop")
        settings = mcp.container.settings
        with open_checkpointer(settings) as checkpointer:
            graph = build_decision_graph(
                mcp.container,
                build_agent_tools(mcp.url, ENVIRON),
                build_reviewer_tools(mcp.url, ENVIRON),
                checkpointer,
            )

            assert graph.start(number).status == "awaiting_signoff"
            run = graph.resume(number, ReviewAction("KES-1004", "sign_off", "Checked."))

        assert run.status == "denied"
        assert [e.draft.event for e in mcp.container.ledger.for_request(number)] == [
            "decision",
            "signoff",
        ]


class TestCheckpointer:
    def test_memory_records_get_a_memory_checkpointer(self, tmp_path: Path) -> None:
        from langgraph.checkpoint.memory import InMemorySaver

        from kestrel.factory import open_checkpointer

        settings = Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE}, ROOT)
        with open_checkpointer(settings) as saver:
            assert isinstance(saver, InMemorySaver)
        assert not settings.checkpoints_path.exists()

    def test_sqlite_records_get_checkpoints_under_the_data_dir(self, tmp_path: Path) -> None:
        from langgraph.checkpoint.sqlite import SqliteSaver

        from kestrel.factory import open_checkpointer

        environ = {"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE, "KESTREL_RECORDS": "sqlite"}
        settings = Settings.from_env(environ, ROOT)
        with open_checkpointer(settings) as saver:
            assert isinstance(saver, SqliteSaver)
        assert settings.checkpoints_path == tmp_path / "checkpoints.db"
        assert settings.checkpoints_path.exists()


def test_the_factory_conversation_graph_answers_a_lookup(mcp: Running) -> None:
    from kestrel.adapters.fake.model import FakeModel
    from kestrel.domain.models import CardType
    from kestrel.factory import build_agent_tools, build_conversation_graph, open_checkpointer
    from tests.orchestration.test_conversation_graph import routed

    model = mcp.container.model_provider
    assert isinstance(model, FakeModel)
    model.script("router", "router.v2", routed("entitlement_or_equipment_query"))
    with open_checkpointer(mcp.container.settings) as checkpointer:
        graph = build_conversation_graph(
            mcp.container, build_agent_tools(mcp.url, ENVIRON), checkpointer
        )

        reply = graph.turn(mcp.demo.priya, "KES-1001", "What am I entitled to?")

    assert reply.card is CardType.MY_ENTITLEMENT
