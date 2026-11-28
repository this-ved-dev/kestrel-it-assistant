"""A thin, typed client for the Conversation API (ADR 0029).

- **Every call carries the UI's client token** (audience ``kestrel-api``, ADR 0020). The
  token comes from a callable, so a fresh one is issued before the 15-minute expiry.
- **The employee is sent only when a session starts**: ``start_conversation`` and
  ``start_reviewer_session``. Turns, Submit, the request form, card actions and request
  views and the Activity panel send the conversation ID.
- **The transport is injectable.** Any ``httpx.Client`` works, including FastAPI's
  ``TestClient``, so tests drive the real app in process.

Cards come back as the JSON the API sent. :mod:`app.components.cards` checks
``card_schema_version`` before reading one.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, TypedDict
from urllib.parse import quote

import httpx

CardPayload = dict[str, Any]


class FormLine(TypedDict):
    """One item on the request form, as ``POST .../requests`` takes it."""

    item_id: str
    quantity: int
    replacement: bool
    description: str | None


DEFAULT_API_URL = "http://127.0.0.1:8766"  # scripts/dev.py API_PORT (ADR 0030)
UI_CLIENT_ID = "kestrel-ui"
TIMEOUT_S = 60.0  # a chat turn can call the router, the extractor and MCP tools


class ApiError(Exception):
    """The API refused the call (4xx) or failed (5xx without a card).

    Attributes:
        status: The HTTP status.
        detail: The API's message, shown to nobody but logs and tests.
        card: The current card, when a card action came from an out-of-date one (409).
    """

    def __init__(self, status: int, detail: str, card: CardPayload | None = None) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail
        self.card = card

    @property
    def stale(self) -> bool:
        """The action no longer applies (409): the card it came from is out of date."""
        return self.status == 409


class ApiUnavailableError(Exception):
    """The API could not be reached (refused, timed out)."""


class ApiClient:
    """The Conversation API's routes as methods."""

    def __init__(self, http: httpx.Client, *, token: Callable[[], str]) -> None:
        self._http = http
        self._token = token

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> ApiClient:
        """The client the running app uses: ``KESTREL_API_URL``, a locally signed token.

        The signing key is read by the factory only (CLAUDE.md), never here.
        """
        from kestrel.factory import build_client_token_issuer

        issue = build_client_token_issuer(environ)
        url = environ.get("KESTREL_API_URL") or DEFAULT_API_URL
        return cls(
            httpx.Client(base_url=url, timeout=TIMEOUT_S),
            token=lambda: str(issue(client_id=UI_CLIENT_ID)),
        )

    # --- sessions (the only calls that carry an employee ID) ---------------------------

    def start_conversation(self, employee_id: str) -> str:
        """Bind a new conversation to the employee the picker chose; return its ID."""
        body = self._json("POST", "/v1/conversations", {"employee_id": employee_id})
        return str(body["conversation_id"])

    def start_reviewer_session(self, employee_id: str) -> str:
        """Open a reviewer session (403 unless the person is an active reviewer)."""
        body = self._json("POST", "/v1/reviewer-sessions", {"employee_id": employee_id})
        return str(body["session_id"])

    # --- the conversation ---------------------------------------------------------------

    def turn(self, conversation_id: str, text: str, *, turn_id: str) -> CardPayload:
        """Send one turn. Resending the same ``turn_id`` is safe (Try again)."""
        path = f"/v1/conversations/{conversation_id}/turns"
        return self._card("POST", path, {"turn_id": turn_id, "text": text})

    def submit(
        self, conversation_id: str, *, delivery: Literal["office", "home"] | None = None
    ) -> CardPayload:
        """Submit the Confirm card. A 409 means there's nothing (left) to submit."""
        path = f"/v1/conversations/{conversation_id}/submit"
        return self._card("POST", path, {"delivery": delivery} if delivery else {})

    def request(self, conversation_id: str, request_number: str) -> CardPayload:
        """The current card for one of this conversation's employee's requests."""
        path = f"/v1/conversations/{conversation_id}/requests/{request_number}"
        return self._card("GET", path, None)

    def review(self, session_id: str, request_number: str, *, action: str, note: str) -> Any:
        """A reviewer's action with its reason; resumes the paused decision run."""
        path = f"/v1/reviewer-sessions/{session_id}/requests/{request_number}/review"
        return self._json("POST", path, {"action": action, "note": note})

    # --- the request form and card actions ----------------------------------------------

    def submit_form(
        self,
        conversation_id: str,
        *,
        idempotency_key: str,
        lines: list[FormLine],
        delivery: Literal["office", "home"],
        justification: str | None = None,
    ) -> CardPayload:
        """Send the request form; its Submit is the confirmation. A resent key is safe.

        A 422 means an item isn't in the employee's role bundle (or a field is invalid).
        """
        path = f"/v1/conversations/{_segment(conversation_id)}/requests"
        body = {
            "idempotency_key": idempotency_key,
            "lines": [dict(line) for line in lines],
            "justification": justification,
            "delivery": delivery,
        }
        return self._card("POST", path, body)

    def act(
        self,
        conversation_id: str,
        *,
        card_id: str,
        action_id: str,
        request_number: str,
        idempotency_key: str,
        row: int | None = None,
    ) -> CardPayload:
        """Press a card's button; the API checks the card is current and offers it.

        A 409 (``ApiError.stale``) carries the current card as ``ApiError.card``. Resending
        the same ``idempotency_key`` returns the first result and does nothing again.
        """
        path = f"/v1/conversations/{_segment(conversation_id)}/actions"
        body: dict[str, Any] = {
            "card_id": card_id,
            "action_id": action_id,
            "request_number": request_number,
            "idempotency_key": idempotency_key,
        }
        if row is not None:
            body["row"] = row
        return self._card("POST", path, body)

    # --- plumbing ------------------------------------------------------------------------

    def _send(self, method: str, path: str, body: Mapping[str, Any] | None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token()}"}
        try:
            return self._http.request(method, path, json=body, headers=headers)
        except httpx.TransportError as exc:
            raise ApiUnavailableError(type(exc).__name__) from exc

    def _json(self, method: str, path: str, body: Mapping[str, Any] | None) -> Any:
        response = self._send(method, path, body)
        if response.is_success:
            return response.json()
        raise ApiError(response.status_code, _detail(response))

    def _card(self, method: str, path: str, body: Mapping[str, Any] | None) -> CardPayload:
        """A card, including the Something went wrong card the API sends with a 503."""
        response = self._send(method, path, body)
        if response.is_success or response.status_code == 503:
            payload = _maybe_json(response)
            if isinstance(payload, dict) and "card_schema_version" in payload:
                return payload
        payload = _maybe_json(response)
        current = payload.get("card") if isinstance(payload, dict) else None
        card = current if isinstance(current, dict) and "card_schema_version" in current else None
        raise ApiError(response.status_code, _detail(response), card)

    # --- read routes: My requests, Review queue, Policy (no employee ID in any of them) --

    def my_requests(self, conversation_id: str) -> list[dict[str, Any]]:
        """The conversation's employee's requests, newest first, each with its current card."""
        body = self._json("GET", f"/v1/conversations/{_segment(conversation_id)}/requests", None)
        return list(body["requests"])

    def review_queue(self, session_id: str) -> list[dict[str, Any]]:
        """Requests waiting for a reviewer, oldest first (403 unless still an active reviewer)."""
        path = f"/v1/reviewer-sessions/{_segment(session_id)}/queue"
        return list(self._json("GET", path, None)["requests"])

    def policy(self, conversation_id: str) -> list[dict[str, Any]]:
        """The policy sections the conversation's employee may see, in document order."""
        body = self._json("GET", f"/v1/conversations/{_segment(conversation_id)}/policy", None)
        return list(body["sections"])

    def policy_section(self, conversation_id: str, section_id: str) -> dict[str, Any]:
        """One section. A restricted section is the same 404 as a missing one."""
        path = f"/v1/conversations/{_segment(conversation_id)}/policy/{_segment(section_id)}"
        return dict(self._json("GET", path, None))

    # --- Activity: a run's steps (ADR 0037) ----------------------------------------------

    def activity(self, conversation_id: str) -> list[dict[str, Any]]:
        """The conversation's runs (turns, submits, its requests' decision runs), oldest first."""
        path = f"/v1/conversations/{_segment(conversation_id)}/activity"
        return list(self._json("GET", path, None)["runs"])

    def request_activity(self, conversation_id: str, request_number: str) -> list[dict[str, Any]]:
        """One of the employee's requests' runs (404 for anyone else's)."""
        path = (
            f"/v1/conversations/{_segment(conversation_id)}"
            f"/requests/{_segment(request_number)}/activity"
        )
        return list(self._json("GET", path, None)["runs"])

    def review_activity(self, session_id: str, request_number: str) -> list[dict[str, Any]]:
        """A queued request's runs, for a reviewer (404 once it has left the queue)."""
        path = (
            f"/v1/reviewer-sessions/{_segment(session_id)}"
            f"/requests/{_segment(request_number)}/activity"
        )
        return list(self._json("GET", path, None)["runs"])


def _segment(value: str) -> str:
    """One path segment, encoded, so a value can never reach another route."""
    encoded = quote(value, safe="")
    return encoded.replace(".", "%2E") if encoded in (".", "..") else encoded


def _maybe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _detail(response: httpx.Response) -> str:
    payload = _maybe_json(response)
    if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        return str(payload["detail"])
    return response.reason_phrase or "error"


def default_client() -> ApiClient:
    """The running app's client, after loading ``.env`` (never called under AppTest)."""
    from dotenv import load_dotenv

    root = Path(__file__).resolve().parents[1]
    load_dotenv(os.environ.get("KESTREL_DOTENV") or root / ".env")
    return ApiClient.from_env(os.environ)
