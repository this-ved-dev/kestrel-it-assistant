"""Check the MCP server with the official MCP Inspector CLI (brief section 4.4).

Starts ``python -m kestrel.mcp_server --demo-data`` on a free localhost port, with memory
records, the fake model and a throwaway signing key (never the one in ``.env``). Then it drives
the Inspector CLI (pinned, non-interactive, ``--stored-auth-only``) to:

- list the tools with ``--strict`` and confirm all of them have strict, typed schemas
- call every tool once with a token holding only the role it needs
- confirm a missing role is refused, for a read tool and a write tool
- confirm the server rejects no token, a malformed one, an expired one, one for another
  audience and one from another issuer

It prints one line per check, writes ``.data/inspector/report.json`` and exits 1 if any check
failed. Needs Node and npx. Free: no model calls, no cloud.

    uv run python scripts/inspector_check.py
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kestrel.mcp_server.auth import READ_ROLE, REVIEW_ROLE, WRITE_ROLE, issue_token  # noqa: E402
from kestrel.mcp_server.demo import DemoIds  # noqa: E402
from kestrel.mcp_server.tools import TOOL_NAMES  # noqa: E402

INSPECTOR = ("npx", "-y", "@modelcontextprotocol/inspector@2.17.0")
SUBJECT = "inspector-check"
REVIEWER = "KES-1004"  # Dana Whitfield, a reviewer in the seed data
_DEMO_LINE = re.compile(
    r"demo data: conversations (?P<a>\S+), (?P<b>\S+); requests (?P<ra>\S+), (?P<rb>\S+)"
)


@dataclass(frozen=True)
class Call:
    """One tools/call and what it should produce: ``ok``, or an error code."""

    name: str
    tool: str
    arguments: dict[str, Any]
    roles: tuple[str, ...]
    expect: str = "ok"
    subject: str = SUBJECT


@dataclass(frozen=True)
class Rejection:
    """A token the server must refuse with 401. ``claims=None`` means send no token."""

    name: str
    claims: dict[str, Any] | None = field(default_factory=dict)
    raw: str | None = None


@dataclass
class Result:
    """One check's outcome."""

    name: str
    passed: bool
    detail: str


def plan(demo: DemoIds) -> list[Call]:
    """Every tool once with only its own role, in an order where each can succeed."""
    read, write = (READ_ROLE,), (WRITE_ROLE,)
    priya = {"conversation_id": demo.priya}
    new_request = {
        **priya,
        "summary": "USB-C dock",
        "idempotency_key": "inspector-check-dock",
        "request_type": "in_bundle_request",
        "lines": [{"item_id": "DOCK-USBC", "quantity": 1}],
        "delivery": "office",
    }
    number = demo.ethan_request
    return [
        Call("profile", "get_my_profile", priya, read),
        Call("entitlements", "get_my_entitlements", priya, read),
        Call("equipment", "list_my_equipment", priya, read),
        Call("requests", "list_my_requests", priya, read),
        Call("request", "get_my_request", {**priya, "request_number": demo.priya_request}, read),
        Call(
            "policy search",
            "search_policy",
            {**priya, "query": "How many monitors can I have?", "profile": "policy_for_role"},
            read,
        ),
        Call("request context", "get_request_context", {"request_number": number}, read),
        Call("policy check", "check_policy", {"request_number": number}, read),
        Call("create request", "create_equipment_request", new_request, write),
        Call(
            "diagnostic ticket",
            "create_diagnostic_ticket",
            {
                **priya,
                "asset_tag": "KA-0001",
                "summary": "Fan is loud",
                "idempotency_key": "inspector-check-diag",
            },
            write,
        ),
        Call(
            "ticket for a request",
            "create_ticket_for_request",
            {**priya, "request_number": demo.priya_request},
            write,
        ),
        Call("checking policy", "mark_checking_policy", {"request_number": number}, write),
        Call(
            "decision",
            "record_decision",
            {
                "request_number": number,
                "outcome": "escalate",
                "clauses": ["EQ-3.1"],
                "reasons": ["off_catalogue"],
                "pipeline": "rules_first",
                "strategy": "rules-first",
                "explanation": "Inspector check.",
                "lines": [
                    {"outcome": "escalate", "clauses": ["EQ-3.1"], "reasons": ["off_catalogue"]}
                ],
            },
            write,
        ),
        Call(
            "review",
            "record_review",
            {"request_number": number, "action": "approve", "note": "Inspector check."},
            (REVIEW_ROLE,),
            subject=REVIEWER,
        ),
        Call(
            "work note",
            "add_work_note",
            {"request_number": number, "text": "Inspector check."},
            write,
        ),
        Call(
            "assignment",
            "assign_request",
            {"request_number": number, "queue": "IT Equipment Review"},
            write,
        ),
        Call("read without Tools.Read", "get_my_profile", priya, write, expect="forbidden"),
        Call(
            "review by a non-reviewer",
            "record_review",
            {"request_number": number, "action": "deny", "note": "Inspector check."},
            (REVIEW_ROLE,),
            expect="forbidden",
        ),
        Call(
            "write without Decisions.Write",
            "add_work_note",
            {"request_number": number, "text": "should not be written"},
            read,
            expect="forbidden",
        ),
    ]


def rejections() -> list[Rejection]:
    """The tokens the brief says must be refused."""
    past = datetime.now(UTC) - timedelta(hours=1)
    return [
        Rejection("no_token", claims=None),
        Rejection("malformed", raw="not-a-token"),
        Rejection("expired", claims={"now": past}),
        Rejection("wrong_audience", claims={"audience": "some-other-server"}),
        Rejection("wrong_issuer", claims={"issuer": "someone-else"}),
    ]


def inspector_command(
    url: str,
    *,
    method: str,
    token: str | None,
    tool: str | None = None,
    arguments: Mapping[str, Any] | None = None,
    strict: bool = False,
    inspector: Sequence[str] = INSPECTOR,
) -> list[str]:
    """The Inspector CLI argv (no shell), non-interactive and JSON-formatted."""
    argv = [*inspector, "--cli", url, "--transport", "http", "--method", method]
    argv += ["--format", "json", "--stored-auth-only"]
    if token is not None:
        argv += ["--header", f"Authorization: Bearer {token}"]
    if tool is not None:
        argv += ["--tool-name", tool, "--tool-args-json", json.dumps(dict(arguments or {}))]
    if strict:
        argv.append("--strict")
    return argv


def inspector_env(base: Mapping[str, str], state_dir: Path) -> dict[str, str]:
    """``base`` with the Inspector's catalog and client config kept in ``state_dir``."""
    return {
        **base,
        "MCP_CATALOG_PATH": str(state_dir / "catalog.json"),
        "MCP_CLIENT_CONFIG_PATH": str(state_dir / "clients.json"),
    }


def parse_demo(line: str) -> DemoIds | None:
    """The demo IDs from the server's ``demo data:`` line."""
    found = _DEMO_LINE.search(line)
    if not found:
        return None
    return DemoIds(found["a"], found["b"], found["ra"], found["rb"])


# --- running -------------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _server_env(key: str, data_dir: Path) -> dict[str, str]:
    """The server's environment: throwaway key and data, fake models, memory stores only."""
    keep = ("PATH", "HOME", "TMPDIR", "KESTREL_PHOENIX_URL")
    return {
        **{k: os.environ[k] for k in keep if k in os.environ},
        "KESTREL_DOTENV": os.devnull,  # never read the real .env or its key
        "KESTREL_MCP_SIGNING_KEY": key,
        "KESTREL_DATA_DIR": str(data_dir),
        "KESTREL_RECORDS": "memory",
        "KESTREL_VECTOR_STORE": "memory",
        "KESTREL_LLM_PROVIDER": "fake",
        "KESTREL_RETRIEVAL_MODELS": "fake",
        "KESTREL_AS_OF": "2026-11-27",
        "KESTREL_ENV": "test",
    }


def _start_server(
    port: int, key: str, log: Path, data_dir: Path
) -> tuple[subprocess.Popen[bytes], DemoIds]:
    out = log.open("wb")
    process = subprocess.Popen(
        [sys.executable, "-m", "kestrel.mcp_server", "--port", str(port), "--demo-data"],
        cwd=ROOT,
        env=_server_env(key, data_dir),
        stdout=out,
        stderr=subprocess.STDOUT,
    )
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SystemExit(f"the MCP server exited; see {log}")
        demo = parse_demo(log.read_text(errors="replace"))
        if demo is not None and _answers(port):
            return process, demo
        time.sleep(0.25)
    process.terminate()
    raise SystemExit(f"the MCP server did not start in 90 s; see {log}")


def _answers(port: int) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/mcp", timeout=1)  # noqa: S310
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False
    return True


def _run(argv: list[str], env: Mapping[str, str]) -> tuple[int, Any, str]:
    done = subprocess.run(argv, capture_output=True, text=True, env=dict(env), timeout=120)
    try:
        payload = json.loads(done.stdout) if done.stdout.strip() else None
    except json.JSONDecodeError:
        payload = None
    return done.returncode, payload, (done.stdout + done.stderr)


def _check_list(url: str, token: str, env: Mapping[str, str], inspector: Sequence[str]) -> Result:
    code, payload, output = _run(
        inspector_command(url, method="tools/list", token=token, strict=True, inspector=inspector),
        env,
    )
    tools = ((payload or {}).get("result") or {}).get("tools") or []
    names = {t.get("name") for t in tools}
    typed = all(t.get("outputSchema") for t in tools)
    passed = code == 0 and names == set(TOOL_NAMES) and typed
    detail = f"{len(names)} tools, exit {code}" + ("" if typed else ", some without outputSchema")
    if not passed and names != set(TOOL_NAMES):
        detail += f"; missing {sorted(set(TOOL_NAMES) - names)}"
    if code != 0:
        detail += f"; {output.strip()[-300:]}"
    return Result("tools/list --strict", passed, detail)


def _check_call(
    url: str, call: Call, token: str, env: Mapping[str, str], inspector: Sequence[str]
) -> Result:
    code, payload, output = _run(
        inspector_command(
            url,
            method="tools/call",
            token=token,
            tool=call.tool,
            arguments=call.arguments,
            inspector=inspector,
        ),
        env,
    )
    result = (payload or {}).get("result") or {}
    is_error = bool(result.get("isError"))
    text = " ".join(b.get("text", "") for b in result.get("content") or [])
    if call.expect == "ok":
        passed = code == 0 and not is_error and isinstance(result.get("structuredContent"), dict)
        detail = "structured result" if passed else (text or output.strip())[-300:]
    else:
        passed = is_error and f"[{call.expect}]" in text
        detail = text[-200:] if text else output.strip()[-300:]
    return Result(f"{call.tool}: {call.name}", passed, detail)


def _check_rejection(
    url: str, rejection: Rejection, key: bytes, env: Mapping[str, str], inspector: Sequence[str]
) -> Result:
    token: str | None
    if rejection.raw is not None:
        token = rejection.raw
    elif rejection.claims is None:
        token = None
    else:
        token = issue_token(key, subject=SUBJECT, roles=[READ_ROLE], **rejection.claims)
    status = _raw_status(url, token)
    code, payload, output = _run(
        inspector_command(url, method="tools/list", token=token, inspector=inspector), env
    )
    listed = bool(((payload or {}).get("result") or {}).get("tools"))
    passed = status == 401 and code != 0 and not listed
    return Result(f"rejected: {rejection.name}", passed, f"HTTP {status}; Inspector exit {code}")


def _raw_status(url: str, token: str | None) -> int:
    """The HTTP status for a well-formed tools/list with this token."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 (localhost)
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def main(argv: list[str] | None = None) -> int:
    """Run every check; 0 if all pass."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--inspector",
        default=" ".join(INSPECTOR),
        help="how to run the Inspector (default: %(default)s)",
    )
    parser.add_argument("--state-dir", type=Path, default=ROOT / ".data" / "inspector")
    args = parser.parse_args(argv)
    inspector = args.inspector.split()
    state: Path = args.state_dir
    state.mkdir(parents=True, exist_ok=True)

    raw_key = secrets.token_bytes(32)
    key = base64.urlsafe_b64encode(raw_key).decode().rstrip("=")
    port = _free_port()
    url = f"http://127.0.0.1:{port}/mcp"
    env = inspector_env({k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}, state)
    data_dir = Path(tempfile.mkdtemp(prefix="server-data-", dir=state))
    server, demo = _start_server(port, key, state / "server.log", data_dir)
    results: list[Result] = []
    try:
        read_token = issue_token(raw_key, subject=SUBJECT, roles=[READ_ROLE])
        results.append(_check_list(url, read_token, env, inspector))
        for call in plan(demo):
            token = issue_token(raw_key, subject=call.subject, roles=list(call.roles))
            results.append(_check_call(url, call, token, env, inspector))
        for rejection in rejections():
            results.append(_check_rejection(url, rejection, raw_key, env, inspector))
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(data_dir, ignore_errors=True)  # created above, by this run

    width = max(len(r.name) for r in results)
    for r in results:
        print(f"{'PASS' if r.passed else 'FAIL'}  {r.name:<{width}}  {r.detail}")
    failed = [r for r in results if not r.passed]
    report = {
        "inspector": " ".join(inspector),
        "checks": [r.__dict__ for r in results],
        "passed": len(results) - len(failed),
        "failed": len(failed),
    }
    (state / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed; report in {state}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
