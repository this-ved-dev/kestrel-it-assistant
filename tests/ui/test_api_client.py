"""The UI's API client against the real Conversation API in process (the contract it relies on).

- The client token goes on every call, and the employee only when a session starts.
- Errors come back as ``ApiError`` with the status, and a 503's card is kept.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.api_client import ApiClient, ApiError, ApiUnavailableError
from tests.api.conftest import Api
from tests.orchestration.test_conversation_graph import extracted, routed
from tests.ui.conftest import Sent

PRIYA, DANA = "KES-1001", "KES-1004"


@pytest.fixture
def client(api: Api) -> ApiClient:
    return ApiClient(api.client, token=lambda: api.token)


def test_the_employee_is_sent_once_when_the_conversation_starts(
    api: Api, client: ApiClient, sent: Sent
) -> None:
    api.model.script("router", "router.v1", routed("in_bundle_request"))
    api.model.script("extractor", "extractor.v2", extracted())

    conversation = client.start_conversation(PRIYA)
    card = client.turn(conversation, "I need a second monitor.", turn_id="t-1")

    assert api.mcp.container.conversations.employee_of(conversation) == PRIYA
    assert card["type"] == "confirm_request"
    (_, start_path, start_body), (_, turn_path, turn_body) = sent.requests
    assert start_path == "/v1/conversations" and json.loads(start_body) == {"employee_id": PRIYA}
    assert turn_path == f"/v1/conversations/{conversation}/turns"
    assert json.loads(turn_body) == {"turn_id": "t-1", "text": "I need a second monitor."}


def test_every_call_carries_the_client_token(api: Api, client: ApiClient) -> None:
    seen: list[str] = []
    api.client.event_hooks = {
        "request": [lambda r: seen.append(r.headers.get("authorization", ""))],
        "response": [],
    }

    conversation = client.start_conversation(PRIYA)
    with pytest.raises(ApiError):
        client.submit(conversation)

    assert seen == [f"Bearer {api.token}"] * 2


def test_a_missing_token_is_a_401(api: Api) -> None:
    bad = ApiClient(api.client, token=lambda: "not-a-token")

    with pytest.raises(ApiError) as caught:
        bad.start_conversation(PRIYA)

    assert caught.value.status == 401


def test_submitting_with_nothing_to_confirm_is_stale(client: ApiClient) -> None:
    conversation = client.start_conversation(PRIYA)

    with pytest.raises(ApiError) as caught:
        client.submit(conversation)

    assert caught.value.status == 409 and caught.value.stale


def test_another_employees_request_is_not_found(api: Api, client: ApiClient) -> None:
    mine = client.start_conversation(PRIYA)

    with pytest.raises(ApiError) as caught:
        client.request(mine, api.mcp.demo.ethan_request)

    assert caught.value.status == 404


def test_only_a_reviewer_gets_a_reviewer_session(client: ApiClient) -> None:
    assert client.start_reviewer_session(DANA)

    with pytest.raises(ApiError) as caught:
        client.start_reviewer_session(PRIYA)

    assert caught.value.status == 403


def test_an_api_that_cannot_be_reached_is_unavailable() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    down = ApiClient(
        httpx.Client(transport=httpx.MockTransport(refuse), base_url="http://127.0.0.1:1"),
        token=lambda: "t",
    )

    with pytest.raises(ApiUnavailableError):
        down.start_conversation(PRIYA)


def test_a_503_keeps_the_something_went_wrong_card() -> None:
    card = {"card_schema_version": "1", "type": "something_went_wrong", "text": "Saved."}

    def unavailable(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json=card)

    client = ApiClient(
        httpx.Client(transport=httpx.MockTransport(unavailable), base_url="http://x"),
        token=lambda: "t",
    )

    assert client.turn("c", "hello", turn_id="t") == card


def test_the_default_api_url_is_where_the_local_stack_starts_the_api() -> None:
    """scripts/dev.py starts the API on its API_PORT and doesn't pass KESTREL_API_URL."""
    from app.api_client import DEFAULT_API_URL
    from tests.unit.test_dev_script import dev

    assert f"http://{dev.HOST}:{dev.API_PORT}" == DEFAULT_API_URL
