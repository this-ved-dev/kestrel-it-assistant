"""The composition root builds the orchestration pieces from config, with no paid calls."""

from __future__ import annotations

from pathlib import Path

from kestrel.config import Settings
from kestrel.factory import build_container, build_orchestration, build_tool_deps
from kestrel.orchestration.tools import SyncTools
from tests.live_mcp import OFFLINE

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

        assert parts.router.classifier.template.template_id == "router.v1"
        assert (
            parts.router.classifier.call.deployment
            == container.models.resolve("router").call.deployment
        )
        assert parts.extractor.template.template_id == "extractor.v1"
        assert parts.router.names["KES-1001"] == "Priya Raman"
        assert parts.rules_first.limits.cost_threshold_usd == 2500
        assert parts.rules_first.limits.signoff_required is True
        assert parts.grounded_answer.profile == "policy_for_role"
        assert (
            build_tool_deps(container).signoff_required is parts.rules_first.limits.signoff_required
        )
