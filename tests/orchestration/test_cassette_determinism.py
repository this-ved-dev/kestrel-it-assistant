"""Cassettes replay only if a run sends the same prompts every time (ADR 0031).

Each model-using case from the shared pipeline suite is run in two fresh stacks. Every
call must get the same cassette key in both: no clock reading, random ID or ordering
that varies between runs may reach a prompt.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.cassette.model import cassette_key
from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.mcp_client.gateway import McpToolGateway
from kestrel.config import Settings
from kestrel.domain.policy_engine import RequestSignals
from kestrel.factory import build_container, build_pipelines, build_tool_deps
from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
from kestrel.mcp_server.demo import seed_demo
from kestrel.orchestration.tools import SyncTools
from tests.live_mcp import OFFLINE, ROOT, Running, serving
from tests.orchestration.pipeline_cases import CASES, PipelineCase, submit

MODEL_CASES = [pytest.param(c, id=c.id) for c in CASES if c.script is not None]


@contextmanager
def fresh_stack() -> Iterator[Running]:
    with tempfile.TemporaryDirectory() as data_dir:
        settings = Settings.from_env({"KESTREL_DATA_DIR": data_dir, **OFFLINE}, ROOT)
        with build_container(settings, environ={}) as container:
            demo = seed_demo(container.conversations, container.ticketing)
            with serving(container, build_tool_deps(container), demo) as running:
                yield running


def keys_for(case: PipelineCase) -> list[str]:
    with fresh_stack() as mcp:
        model = mcp.container.model_provider
        assert isinstance(model, FakeModel) and case.script is not None
        number = submit(mcp, case, f"cassette-{case.id}")
        case.script(model)
        gateway = McpToolGateway(mcp.url, token=lambda: mcp.token(READ_ROLE, WRITE_ROLE))
        pipelines = build_pipelines(mcp.container, SyncTools(gateway))

        pipelines[case.pipeline].run(number, signals=RequestSignals())

        return [cassette_key(c.prompt, c.call) for c in model.calls]


@pytest.mark.parametrize("case", MODEL_CASES)
def test_a_run_sends_the_same_prompts_in_a_fresh_stack(
    case: PipelineCase, spans: InMemorySpanExporter
) -> None:
    first, second = keys_for(case), keys_for(case)

    assert first, "the case calls the model"
    assert first == second


def test_the_default_cassette_directory_is_in_the_repository() -> None:
    assert Settings.from_env({}, ROOT).cassette_dir == Path(ROOT) / "tests" / "cassettes"
