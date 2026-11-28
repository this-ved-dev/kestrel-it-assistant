"""The API client's read routes (My requests, Review queue, Policy), against the real API.

- None of them sends an employee ID: the conversation or reviewer session says who.
- A section ID from the page's URL goes into the path encoded, so it can't reach another
  route.
"""

from __future__ import annotations

import pytest

from app.api_client import ApiClient, ApiError
from tests.api.conftest import Api
from tests.api.test_read_routes import DANA, MARCUS, PRIYA, escalated_request, monitor_request
from tests.ui.conftest import Sent


@pytest.fixture
def client(api: Api) -> ApiClient:
    return ApiClient(api.client, token=lambda: api.token)


def test_my_requests_lists_the_conversations_employees_requests(
    api: Api, client: ApiClient, sent: Sent
) -> None:
    conversation, number = monitor_request(api, PRIYA)
    other = api.start(MARCUS)
    sent.requests.clear()

    mine = client.my_requests(conversation)
    theirs = client.my_requests(other)

    assert [r["request_number"] for r in mine][0] == number  # newest first
    assert mine[0]["card"]["type"] == "approved"
    tickets = api.mcp.container.ticketing
    for row in mine + theirs:
        record = tickets.get(row["request_number"])
        assert record is not None
        assert record.employee_id == (PRIYA if row in mine else MARCUS)
    assert sent.paths() == [
        f"/v1/conversations/{conversation}/requests",
        f"/v1/conversations/{other}/requests",
    ]
    assert all("KES-" not in body for _, _, body in sent.requests)


def test_my_requests_for_an_unknown_conversation_is_a_404(client: ApiClient) -> None:
    with pytest.raises(ApiError) as raised:
        client.my_requests("nope")

    assert raised.value.status == 404


def test_the_review_queue_for_a_reviewer_session(api: Api, client: ApiClient) -> None:
    _, number = escalated_request(api)
    session = client.start_reviewer_session(DANA)

    items = client.review_queue(session)

    [item] = [i for i in items if i["request_number"] == number]
    assert item["review_kind"] == "case_summary"
    assert [a["id"] for a in item["actions"]] == ["approve", "deny"]


def test_the_review_queue_for_an_unknown_session_is_a_404(client: ApiClient) -> None:
    with pytest.raises(ApiError) as raised:
        client.review_queue("nope")

    assert raised.value.status == 404


def test_the_policy_sections_and_one_section(client: ApiClient) -> None:
    conversation = client.start_conversation(PRIYA)

    sections = client.policy(conversation)
    one = client.policy_section(conversation, "EQ-4.1")

    assert one == next(s for s in sections if s["section_id"] == "EQ-4.1")
    assert one["title"] == "Laptop refresh cycle"


@pytest.mark.parametrize("section_id", ["EX-1.1", "EQ-99.9"])
def test_a_restricted_or_missing_section_is_the_same_404(
    client: ApiClient, section_id: str
) -> None:
    conversation = client.start_conversation(PRIYA)

    with pytest.raises(ApiError) as raised:
        client.policy_section(conversation, section_id)

    assert raised.value.status == 404 and raised.value.detail == "no such policy section"


def test_a_section_id_is_encoded_into_the_path(api: Api, client: ApiClient) -> None:
    conversation = client.start_conversation(PRIYA)
    raw: list[bytes] = []
    hooks = api.client.event_hooks
    api.client.event_hooks = {"request": [lambda r: raw.append(r.url.raw_path)], "response": []}
    try:
        with pytest.raises(ApiError):
            client.policy_section(conversation, "../requests?x#y")
    finally:
        api.client.event_hooks = hooks

    assert raw == [f"/v1/conversations/{conversation}/policy/..%2Frequests%3Fx%23y".encode()]
