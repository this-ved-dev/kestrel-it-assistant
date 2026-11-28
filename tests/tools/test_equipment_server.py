"""The four tools over streamable HTTP with the official MCP client.

Every call needs a token naming the employee and the request the run is for. The server
refuses any other value, so a caller can't read another employee's data by changing an
argument.
"""

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult, Tool

from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE, JwtTokenVerifier, issue_token
from kestrel.mcp_server.equipment import CODE_SUBJECT, build_equipment_server

from .conftest import MARCUS, PRIYA, Env

KEY = bytes(range(32))  # a throwaway test key
LAB_SIGNATURES = {
    "get_employee_info": ["employee_id"],
    "get_policy_limits": ["role"],
    "check_request_eligibility": ["employee_id", "item"],
    "flag_for_human_review": ["employee_id", "request", "reason"],
}


class Server:
    def __init__(self, base_url: str, env: Env) -> None:
        self.base_url = base_url
        self.env = env
        self.number = env.request(PRIYA, "MON-27")

    def token(
        self,
        *,
        roles: tuple[str, ...] = (READ_ROLE, WRITE_ROLE),
        employee: str | None = PRIYA,
        request: str | None = "",
        subject: str = "kestrel-agent",
        **kwargs: Any,
    ) -> str:
        return issue_token(
            KEY,
            subject=subject,
            roles=roles,
            employee=employee,
            request=self.number if request == "" else request,
            **kwargs,
        )

    def call(
        self, tool: str, arguments: dict[str, Any], token: str | None = None
    ) -> CallToolResult:
        async def go(client: Client) -> CallToolResult:
            return await client.call_tool(tool, arguments)

        return asyncio.run(self._with_client(token or self.token(), go))

    def tools(self) -> list[Tool]:
        async def go(client: Client) -> list[Tool]:
            return list((await client.list_tools()).tools)

        return asyncio.run(self._with_client(self.token(), go))

    async def _with_client(self, token: str, work: Any) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=10) as http,
            Client(streamable_http_client(f"{self.base_url}/mcp", http_client=http)) as client,
        ):
            return await work(client)


@contextmanager
def serving(env: Env) -> Iterator[Server]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    base_url = f"http://127.0.0.1:{port}"
    server = build_equipment_server(env.functions, JwtTokenVerifier(KEY), base_url=base_url)
    runner = uvicorn.Server(
        uvicorn.Config(
            server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started:
        assert time.monotonic() < deadline, "the MCP server did not start"
        time.sleep(0.02)
    try:
        yield Server(base_url, env)
    finally:
        runner.should_exit = True
        thread.join(10)


@pytest.fixture
def server(env: Env) -> Iterator[Server]:
    with serving(env) as running:
        yield running


def text(result: CallToolResult) -> str:
    return " ".join(getattr(block, "text", "") for block in result.content)


def arguments(server: Server) -> dict[str, dict[str, Any]]:
    return {
        "get_employee_info": {"employee_id": PRIYA},
        "get_policy_limits": {"role": "engineering"},
        "check_request_eligibility": {"employee_id": PRIYA, "item": "MON-27"},
        "flag_for_human_review": {
            "employee_id": PRIYA,
            "request": server.number,
            "reason": "A person should look.",
        },
    }


class TestListing:
    def test_serves_exactly_the_four_tools_with_the_lab_signatures(self, server: Server) -> None:
        tools = {t.name: t for t in server.tools()}

        assert sorted(tools) == sorted(LAB_SIGNATURES)
        for name, required in LAB_SIGNATURES.items():
            schema = tools[name].input_schema
            assert list(schema["properties"]) == required, name
            assert sorted(schema["required"]) == sorted(required), name
            assert schema["additionalProperties"] is False, name
            assert tools[name].description, name
            assert tools[name].output_schema, name

    def test_only_flagging_is_marked_as_a_write(self, server: Server) -> None:
        read_only = {t.name: t.annotations.read_only_hint for t in server.tools()}  # type: ignore[union-attr]

        assert read_only == {
            "get_employee_info": True,
            "get_policy_limits": True,
            "check_request_eligibility": True,
            "flag_for_human_review": False,
        }


class TestCalls:
    @pytest.mark.parametrize("tool", sorted(LAB_SIGNATURES))
    def test_each_tool_answers(self, server: Server, tool: str) -> None:
        result = server.call(tool, arguments(server)[tool])

        assert not result.is_error, text(result)
        assert result.structured_content

    def test_eligibility_evaluates_the_tokens_request(self, server: Server) -> None:
        result = server.call(
            "check_request_eligibility", arguments(server)["check_request_eligibility"]
        )

        assert result.structured_content is not None
        assert result.structured_content["basis"] == "request"

    @pytest.mark.parametrize(
        ("subject", "by"), [("kestrel-agent", "agent"), (CODE_SUBJECT, "code")]
    )
    def test_the_token_says_who_flagged(self, server: Server, subject: str, by: str) -> None:
        server.call(
            "flag_for_human_review",
            arguments(server)["flag_for_human_review"],
            server.token(subject=subject),
        )

        with server.env.records.reading() as view:
            record = view.requests.get(server.number)
        assert record is not None and record.flag is not None and record.flag.by == by


class TestScope:
    @pytest.mark.parametrize(
        ("tool", "changed"),
        [
            ("get_employee_info", {"employee_id": MARCUS}),
            ("get_policy_limits", {"role": "executive"}),
            ("check_request_eligibility", {"employee_id": MARCUS}),
            ("flag_for_human_review", {"employee_id": MARCUS}),
            ("flag_for_human_review", {"request": "REQ-999999"}),
        ],
    )
    def test_an_argument_the_token_does_not_name_is_refused(
        self, server: Server, tool: str, changed: dict[str, str]
    ) -> None:
        result = server.call(tool, {**arguments(server)[tool], **changed})

        assert result.is_error
        assert "[forbidden]" in text(result)
        assert "Marcus" not in text(result)

    @pytest.mark.parametrize("tool", sorted(LAB_SIGNATURES))
    @pytest.mark.parametrize("claims", [{"employee": None}, {"request": None}])
    def test_a_token_without_both_claims_is_refused(
        self, server: Server, tool: str, claims: dict[str, None]
    ) -> None:
        result = server.call(tool, arguments(server)[tool], server.token(**claims))

        assert result.is_error and "[forbidden]" in text(result)

    def test_a_read_token_cannot_flag(self, server: Server) -> None:
        result = server.call(
            "flag_for_human_review",
            arguments(server)["flag_for_human_review"],
            server.token(roles=(READ_ROLE,)),
        )

        assert result.is_error and "[forbidden]" in text(result)
        with server.env.records.reading() as view:
            record = view.requests.get(server.number)
        assert record is not None and record.flag is None

    @pytest.mark.parametrize("tool", sorted(LAB_SIGNATURES))
    def test_a_write_only_token_cannot_read(self, server: Server, tool: str) -> None:
        if tool == "flag_for_human_review":
            pytest.skip("the write tool")
        result = server.call(tool, arguments(server)[tool], server.token(roles=(WRITE_ROLE,)))

        assert result.is_error and "[forbidden]" in text(result)


class TestAuthentication:
    def _status(self, server: Server, headers: dict[str, str]) -> int:
        response = httpx2.post(
            f"{server.base_url}/mcp",
            headers={"Accept": "application/json, text/event-stream", **headers},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            timeout=10,
        )
        return response.status_code

    def test_a_call_without_a_token_is_refused(self, server: Server) -> None:
        assert self._status(server, {}) == 401

    @pytest.mark.parametrize(
        "bad",
        [
            {"audience": "someone-else"},
            {"issuer": "someone-else"},
            {"now": datetime.now(UTC) - timedelta(hours=1)},
        ],
        ids=["audience", "issuer", "expired"],
    )
    def test_a_bad_token_is_refused(self, server: Server, bad: dict[str, Any]) -> None:
        headers = {"Authorization": f"Bearer {server.token(**bad)}"}

        assert self._status(server, headers) == 401


class TestErrors:
    @pytest.mark.parametrize(
        ("tool", "changed"),
        [
            ("get_employee_info", {"employee_id": "KES-1"}),
            ("check_request_eligibility", {"item": ""}),
            ("flag_for_human_review", {"reason": ""}),
            ("flag_for_human_review", {"request": "1"}),
            ("get_employee_info", {"extra": "argument"}),
        ],
    )
    def test_invalid_arguments_are_errors(
        self, server: Server, tool: str, changed: dict[str, str]
    ) -> None:
        result = server.call(tool, {**arguments(server)[tool], **changed})

        assert result.is_error
        assert "Traceback" not in text(result)

    def test_a_crash_says_nothing_about_itself(
        self, server: Server, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*args: object, **kwargs: object) -> None:
            raise RuntimeError("secret path /var/db")

        monkeypatch.setattr(server.env.functions, "get_employee_info", boom)

        result = server.call("get_employee_info", {"employee_id": PRIYA})

        assert result.is_error
        assert "[internal]" in text(result) and "secret" not in text(result)


def test_health_needs_no_token_and_returns_no_data(server: Server) -> None:
    response = httpx2.get(f"{server.base_url}/healthz", timeout=10)

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
