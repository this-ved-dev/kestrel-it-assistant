"""The chat drafts a request by its type, whichever pipeline will decide it after Submit.

M5 points some drafted types at new decision pipelines (``PIPELINE_FOR``). The conversation
graph must still show the Confirm card for them, not look the new name up as a chat node.
"""

from __future__ import annotations

import pytest

from kestrel.adapters.fake.model import FakeModel
from kestrel.domain import routing
from kestrel.domain.models import CardType, RequestType
from kestrel.orchestration.conversation_graph import ConversationGraph
from tests.live_mcp import Running
from tests.orchestration.test_conversation_graph import (  # noqa: F401 (fixtures)
    PRIYA,
    bind,
    extracted,
    graph,
    model,
    routed,
    saver,
)


def test_a_drafted_type_gets_the_confirm_card_whatever_decides_it(
    graph: ConversationGraph,  # noqa: F811
    mcp: Running,
    model: FakeModel,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        routing.PIPELINE_FOR,  # type: ignore[arg-type]
        RequestType.IN_BUNDLE_REQUEST,
        "a_pipeline_the_chat_has_never_heard_of",
    )
    conversation = bind(mcp, "dispatch-confirm", PRIYA)
    model.script("router", "router.v2", routed("in_bundle_request"))
    model.script("extractor", "extractor.v2", extracted())

    reply = graph.turn(conversation, PRIYA, "I need a second monitor for the migration project.")

    assert reply.card is CardType.CONFIRM_REQUEST and reply.request_number is None
