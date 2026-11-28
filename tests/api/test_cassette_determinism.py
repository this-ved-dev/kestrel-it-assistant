"""Chat turns send the same prompts every time, so their cassettes replay (ADR 0031).

Reference conversations that call a model are run through the API in two fresh stacks.
Every model call must get the same cassette key in both runs. That covers the router,
extractor, clarifier and grounded answer on the way in, and the decision run after Submit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.adapters.cassette.model import cassette_key
from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.factory import build_client_token_issuer, build_service, open_checkpointer
from kestrel.orchestration.clarifier import CLARIFIER_TEMPLATE_ID
from tests.api.conftest import Api
from tests.api.test_reference_conversations import golden, quote_section
from tests.live_mcp import ENVIRON
from tests.orchestration.react_script import script_aisha
from tests.orchestration.test_cassette_determinism import fresh_stack
from tests.orchestration.test_conversation_graph import extracted, routed


@contextmanager
def fresh_api() -> Iterator[Api]:
    with fresh_stack() as mcp, open_checkpointer(mcp.container.settings) as checkpointer:
        model = mcp.container.model_provider
        assert isinstance(model, FakeModel)
        service = build_service(
            mcp.container, mcp_url=mcp.url, environ=ENVIRON, checkpointer=checkpointer
        )
        token = build_client_token_issuer(ENVIRON)(client_id="kestrel-ui")
        with TestClient(service.app) as client:
            yield Api(client, mcp, model, service, token)


def reference_1(api: Api) -> None:
    case = golden(1)
    conversation = api.start(case["employee_id"])
    api.model.script("router", "router.v1", routed("policy_question"))
    api.model.responder = quote_section(case["expected_clauses"][0])
    api.turn(conversation, case["turns"][0])


def reference_4(api: Api) -> None:
    case = golden(4)
    conversation = api.start(case["employee_id"])
    request = case["structured_request"]
    api.model.script("router", "router.v1", routed(case["request_type"]))
    api.model.script(
        "extractor",
        "extractor.v1",
        extracted(lines=request["lines"], justification=request["justification"]),
    )
    script_aisha(api.model)
    api.turn(conversation, case["turns"][0])
    api.submit(conversation)
    api.work()


def reference_5(api: Api) -> None:
    case = golden(5)
    conversation = api.start(case["employee_id"])
    api.model.script("router", "router.v1", routed(case["request_type"], missing_fields=["item"]))
    api.model.script("conversation", CLARIFIER_TEMPLATE_ID, FakeReply("What isn't working?"))
    api.turn(conversation, case["turns"][0])


REFERENCES = {"reference-1": reference_1, "reference-4": reference_4, "reference-5": reference_5}


def keys(run: Callable[[Api], None]) -> list[tuple[str, str]]:
    with fresh_api() as api:
        run(api)
        return [(c.prompt.template_id, cassette_key(c.prompt, c.call)) for c in api.model.calls]


@pytest.mark.parametrize("run", REFERENCES.values(), ids=REFERENCES.keys())
def test_a_reference_conversation_sends_the_same_prompts_in_a_fresh_stack(
    run: Callable[[Api], None], spans: InMemorySpanExporter
) -> None:
    first, second = keys(run), keys(run)

    assert first, "the conversation calls the model"
    assert first == second
