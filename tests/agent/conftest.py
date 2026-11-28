"""The agent over a seeded database, with the four tools in process and a scripted model."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.sqlite.records import connect, initialise_database
from kestrel.agent.loop import AGENT_TEMPLATE_ID, CRITIC_TEMPLATE_ID, DecisionAgent
from kestrel.data.dataset import load_dataset
from kestrel.domain.policy_engine import visibility_class
from kestrel.domain.requests import RequestRecord
from kestrel.mcp_server.functions import ToolFailure
from kestrel.orchestration.app_config import AgentSettings
from kestrel.orchestration.model_registry import ModelRegistry
from kestrel.ports.tools import ToolCallError
from kestrel.prompting import load_template
from kestrel.retrieval.corpus import load_documents, quarantine_superseded
from tests.tools.conftest import ROOT, Env

DECIDER = ("decider", AGENT_TEMPLATE_ID)
CRITIC = ("critic", CRITIC_TEMPLATE_ID)
SETTINGS = AgentSettings(
    max_steps=8,
    max_revisions=2,
    model_timeout_s=90,
    model_max_retries=1,
    tool_timeout_s=15,
    run_deadline_s=300,
)


@dataclass
class LocalTools:
    """RunTools in process: the plain functions, with each call recorded.

    Like the server, it evaluates the run's own request (``number``, from the token there).
    """

    env: Env
    number: str = ""
    calls: list[tuple[str, dict[str, Any], str]] = field(default_factory=list)
    fail: dict[str, ToolCallError] = field(default_factory=dict)

    def call(self, tool: str, arguments: dict[str, Any], *, by: str = "agent") -> dict[str, Any]:
        if by not in ("agent", "code"):
            raise ValueError(by)
        self.calls.append((tool, dict(arguments), by))
        if tool in self.fail:
            raise self.fail[tool]
        method: Callable[..., Any] = getattr(self.env.functions, tool)
        if tool == "flag_for_human_review":
            arguments = {**arguments, "by": by}
        if tool == "check_request_eligibility":
            arguments = {**arguments, "request_number": self.number}
        try:
            return dict(method(**arguments).model_dump(mode="json"))
        except ToolFailure as exc:
            raise ToolCallError(exc.code, exc.message) from exc

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


@pytest.fixture
def env(tmp_path: Path) -> Env:
    path = tmp_path / "kestrel.db"
    with connect(path) as conn:
        initialise_database(conn, lambda: load_dataset(ROOT / "data" / "seed"))
    return Env(path)


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def tools(env: Env) -> LocalTools:
    return LocalTools(env)


def build_agent(
    model: FakeModel, env: Env, *, settings: AgentSettings = SETTINGS, **kwargs: Any
) -> DecisionAgent:
    registry = ModelRegistry.from_yaml(ROOT / "config" / "models.yaml")
    return DecisionAgent(
        provider=model,
        decider=registry.resolve("decider"),
        critic=registry.resolve("critic"),
        template=load_template(ROOT / "prompts", AGENT_TEMPLATE_ID),
        critic_template=load_template(ROOT / "prompts", CRITIC_TEMPLATE_ID),
        entitlements=env.entitlements.entitlements(),
        documents=tuple(quarantine_superseded(load_documents(ROOT / "policy"))[0]),
        settings=settings,
        cost_ceiling_usd=kwargs.pop("cost_ceiling_usd", 0.50),
        **kwargs,
    )


def record(env: Env, number: str) -> RequestRecord:
    with env.records.reading() as view:
        found = view.requests.get(number)
    assert found is not None
    return found


def visibility(env: Env, employee_id: str) -> str:
    with env.records.reading() as view:
        employee = view.directory.get(employee_id)
    assert employee is not None
    return visibility_class(employee, env.entitlements.entitlements())
