"""McpRunTools: the four tools for one decision run, over MCP, with a timeout."""

import socket
import time
from collections.abc import Iterator
from functools import partial

import pytest

from kestrel.adapters.mcp_client.run_tools import McpRunTools
from kestrel.mcp_server.auth import issue_token
from kestrel.ports.tools import RunTools, ToolCallError

from .conftest import MARCUS, PRIYA, Env
from .serving import KEY, serving


@pytest.fixture
def base_url(env: Env) -> Iterator[str]:
    with serving(env.functions) as url:
        yield url


def tools(base_url: str, number: str, *, timeout_s: float = 10.0) -> McpRunTools:
    return McpRunTools(
        url=f"{base_url}/mcp",
        issue_token=partial(issue_token, KEY),
        employee_id=PRIYA,
        request_number=number,
        timeout_s=timeout_s,
    )


def test_is_a_run_tools(base_url: str, env: Env) -> None:
    assert isinstance(tools(base_url, env.request(PRIYA, "MON-27")), RunTools)


def test_reads_the_runs_employee(base_url: str, env: Env) -> None:
    run = tools(base_url, env.request(PRIYA, "MON-27"))

    info = run.call("get_employee_info", {"employee_id": PRIYA})

    assert info["employee_id"] == PRIYA and info["role"] == "engineering"


def test_cannot_read_anyone_else(base_url: str, env: Env) -> None:
    run = tools(base_url, env.request(PRIYA, "MON-27"))

    with pytest.raises(ToolCallError) as caught:
        run.call("get_employee_info", {"employee_id": MARCUS})

    assert caught.value.code == "forbidden"


@pytest.mark.parametrize("by", ["agent", "code"])
def test_the_flag_records_who_called_it(base_url: str, env: Env, by: str) -> None:
    number = env.request(PRIYA, "MON-27")
    arguments = {"employee_id": PRIYA, "request": number, "reason": "A person should look."}

    tools(base_url, number).call("flag_for_human_review", arguments, by=by)

    with env.records.reading() as view:
        record = view.requests.get(number)
    assert record is not None and record.flag is not None and record.flag.by == by


def test_a_slow_tool_times_out(base_url: str, env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*args: object, **kwargs: object) -> None:
        time.sleep(3)

    monkeypatch.setattr(env.functions, "get_employee_info", slow)
    run = tools(base_url, env.request(PRIYA, "MON-27"), timeout_s=0.5)
    started = time.monotonic()

    with pytest.raises(ToolCallError) as caught:
        run.call("get_employee_info", {"employee_id": PRIYA})

    assert caught.value.code == "unavailable"
    assert time.monotonic() - started < 2.5


def test_a_server_that_is_down_is_unavailable() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    run = tools(f"http://127.0.0.1:{port}", "REQ-000001", timeout_s=2)

    with pytest.raises(ToolCallError) as caught:
        run.call("get_employee_info", {"employee_id": PRIYA})

    assert caught.value.code == "unavailable"


def test_only_the_agent_or_the_code_calls(base_url: str, env: Env) -> None:
    with pytest.raises(ValueError):
        tools(base_url, env.request(PRIYA, "MON-27")).call(
            "get_employee_info", {"employee_id": PRIYA}, by="someone"
        )
