"""Authorisation layers 1 and 2 (brief section 4.6) at the Conversation API.

- Only the UI client, with a valid locally signed token, may call the API at all.
- The UI asserts an employee once, when a conversation or reviewer session starts. After
  that the API resolves who it is; no turn, submit or view carries an employee ID.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from kestrel.factory import build_client_token_issuer, build_token_issuer
from kestrel.mcp_server.auth import READ_ROLE
from tests.api.conftest import Api
from tests.live_mcp import ENVIRON
from tests.orchestration.test_conversation_graph import extracted, routed

PRIYA, MARCUS = "KES-1001", "KES-1002"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestClientToken:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("post", "/v1/conversations"),
            ("post", "/v1/conversations/c/turns"),
            ("post", "/v1/conversations/c/submit"),
            ("get", "/v1/conversations/c/requests/REQ-000001"),
            ("post", "/v1/reviewer-sessions"),
            ("post", "/v1/reviewer-sessions/s/requests/REQ-000001/review"),
        ],
    )
    def test_every_route_needs_a_token(self, api: Api, method: str, path: str) -> None:
        assert getattr(api.client, method)(path).status_code == 401

    def test_an_mcp_token_is_not_a_client_token(self, api: Api) -> None:
        token = build_token_issuer(ENVIRON)(subject="kestrel-ui", roles=[READ_ROLE])

        response = api.client.post(
            "/v1/conversations", json={"employee_id": PRIYA}, headers=bearer(token)
        )

        assert response.status_code == 401

    def test_an_unknown_client(self, api: Api) -> None:
        token = build_client_token_issuer(ENVIRON)(client_id="some-script")

        response = api.client.post(
            "/v1/conversations", json={"employee_id": PRIYA}, headers=bearer(token)
        )

        assert response.status_code == 401

    def test_an_expired_token(self, api: Api) -> None:
        old = datetime.now(UTC) - timedelta(hours=1)
        token = build_client_token_issuer(ENVIRON)(client_id="kestrel-ui", now=old)

        response = api.client.post(
            "/v1/conversations", json={"employee_id": PRIYA}, headers=bearer(token)
        )

        assert response.status_code == 401


class TestBinding:
    def test_an_unknown_employee_cannot_start(self, api: Api) -> None:
        response = api.client.post(
            "/v1/conversations", json={"employee_id": "KES-9999"}, headers=api.headers
        )

        assert response.status_code == 404

    def test_a_turn_cannot_name_an_employee(self, api: Api) -> None:
        conversation = api.start(PRIYA)

        response = api.client.post(
            f"/v1/conversations/{conversation}/turns",
            json={"turn_id": "t1", "text": "What am I entitled to?", "employee_id": MARCUS},
            headers=api.headers,
        )

        assert response.status_code == 422

    def test_an_unknown_conversation(self, api: Api) -> None:
        response = api.client.post(
            "/v1/conversations/nope/turns",
            json={"turn_id": "t1", "text": "Hello"},
            headers=api.headers,
        )

        assert response.status_code == 404

    def test_someone_elses_request_is_not_found(self, api: Api) -> None:
        mine = api.start(PRIYA)
        api.model.script("router", "router.v1", routed("in_bundle_request"))
        api.model.script("extractor", "extractor.v1", extracted())
        api.turn(mine, "I need a second monitor for the migration project.")
        number = api.submit(mine)["request_number"]
        theirs = api.start(MARCUS)

        response = api.client.get(
            f"/v1/conversations/{theirs}/requests/{number}", headers=api.headers
        )

        assert response.status_code == 404

    def test_the_same_turn_twice_is_processed_once(self, api: Api) -> None:
        conversation = api.start(PRIYA)
        api.model.script("router", "router.v1", routed("entitlement_or_equipment_query"))

        first = api.turn(conversation, "What am I entitled to?", turn_id="same")
        second = api.turn(conversation, "What am I entitled to?", turn_id="same")

        assert first == second and len(api.model.calls) == 1


class TestReviewers:
    def test_only_a_reviewer_gets_a_reviewer_session(self, api: Api) -> None:
        response = api.client.post(
            "/v1/reviewer-sessions", json={"employee_id": PRIYA}, headers=api.headers
        )

        assert response.status_code == 403

    def test_an_unknown_reviewer_session(self, api: Api) -> None:
        response = api.review("nope", "REQ-000001", "sign_off", "x")

        assert response.status_code == 404

    def test_a_refused_review_is_reported(self, api: Api) -> None:
        conversation = api.start(PRIYA)
        api.model.script("router", "router.v1", routed("in_bundle_request"))
        api.model.script("extractor", "extractor.v1", extracted())
        api.turn(conversation, "I need a second monitor for the migration project.")
        number = api.submit(conversation)["request_number"]
        api.work()  # approved: nothing to review
        dana = api.reviewer("KES-1004")

        response = api.review(dana, number, "deny", "No.")

        assert response.status_code == 409
