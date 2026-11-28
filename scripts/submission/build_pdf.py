"""Build the Week 7 submission PDF from live evidence: commands, code, the paid run, Phoenix.

Usage::

    uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py
    ... build_pdf.py --skip-phoenix        # no Phoenix screenshots (Phoenix not running)
    ... build_pdf.py --run <path.json>     # a specific run_four_requests.py result

Every rebuild reruns the free checks (the one-tool check, the unit tests, the Inspector
check, the CI-equivalent suite, ``gh run``), re-reads the code, and reuses the latest paid
run (``.data/submission/runs/latest-foundry.json``) instead of calling the model again.
Terminal output is captured from the real command and drawn as a terminal window; long
output is cut in the middle with a visible marker. Phoenix screenshots come from the local
Phoenix through headless system Chrome. The PDF goes to
``.data/submission/kestrel-week7-submission.pdf``; the build fails above 50 pages.

Needs Playwright (system Chrome, ``channel="chrome"``) and pypdf, passed with ``--with`` so
they stay out of the project's lockfile.
"""

from __future__ import annotations

import argparse
import ast
import html
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / ".data" / "submission"
BUILD = OUT_DIR / "build"
PDF = OUT_DIR / "kestrel-week7-submission.pdf"
RUNS = OUT_DIR / "runs"
PAGE_LIMIT = 50
TERMINAL_MAX_LINES = 64
OFFLINE_ENV = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RETRIEVAL_MODELS": "fake",
}
MD = MarkdownIt("commonmark").enable("table")


# --- small helpers ---------------------------------------------------------------------


def esc(text: object) -> str:
    return html.escape(str(text))


def sh(cmd: str, *, env: dict[str, str] | None = None, timeout: int = 900) -> tuple[int, str]:
    """Run a shell command in the repo; return (exit code, stdout+stderr)."""
    full = {**os.environ, **(env or {})}
    full.pop("VIRTUAL_ENV", None)  # the builder's own --with env must not leak into uv run
    for key in ("KESTREL_AS_OF",):
        if env is None or key not in env:
            full.pop(key, None)
    done = subprocess.run(
        cmd,
        shell=True,
        cwd=ROOT,
        env=full,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return done.returncode, (done.stdout + done.stderr).rstrip()


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clip(text: str, max_lines: int = TERMINAL_MAX_LINES) -> str:
    """Cut long output in the middle, saying how much was cut."""
    lines = ANSI.sub("", text).splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = max_lines * 2 // 3
    tail = max_lines - head - 1
    cut = len(lines) - head - tail
    return "\n".join([*lines[:head], f"... [{cut} lines cut here for length] ...", *lines[-tail:]])


def code_html(source: str, language: str = "python", first_line: int = 1) -> str:
    formatter = HtmlFormatter(
        linenos="inline", linenostart=first_line, cssclass="code", nowrap=False
    )
    return highlight(source, get_lexer_by_name(language), formatter)


def symbol_lines(path: Path, name: str) -> tuple[int, int]:
    """First and last line of a function or class called ``name`` (methods included)."""
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.name == name
        ):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            return start, int(node.end_lineno or node.lineno)
    raise KeyError(f"{name} not in {path}")


def snippet(
    rel: str, name: str | None = None, lines: tuple[int, int] | None = None, max_lines: int = 90
) -> str:
    """A highlighted excerpt of a repo file, captioned with its path and line numbers."""
    path = ROOT / rel
    text = path.read_text().splitlines()
    if name is not None:
        start, end = symbol_lines(path, name)
    elif lines is not None:
        start, end = lines
    else:
        start, end = 1, len(text)
    body = text[start - 1 : end]
    note = ""
    if len(body) > max_lines:
        cut = len(body) - max_lines
        body = body[:max_lines]
        note = f'<div class="cut">... {cut} more lines in the file ...</div>'
    language = {"md": "markdown", "yaml": "yaml", "yml": "yaml"}.get(
        path.suffix.lstrip("."), "python"
    )
    label = f"{rel}:{start}-{start + len(body) - 1}" + (f" ({name})" if name else "")
    return (
        f'<figure class="snippet"><figcaption>{esc(label)}</figcaption>'
        f"{code_html(chr(10).join(body), language, start)}{note}</figure>"
    )


def git(cmd: str) -> str:
    return sh(f"git {cmd}")[1]


# --- terminal and browser screenshots ---------------------------------------------------


@dataclass
class Shots:
    """Queues terminal renders and browser captures; :meth:`take` makes the PNGs."""

    terminals: list[tuple[str, str, str]] = field(default_factory=list)  # (file, title, body)
    pages: list[tuple[str, str, Callable[[Any], None] | None, int]] = field(default_factory=list)

    def terminal(self, name: str, command: str, output: str, exit_code: int | None = None) -> str:
        """Queue a terminal capture; return its figure HTML."""
        status = "" if exit_code is None else f"\n[exit code {exit_code}]"
        body = f"$ {command}\n{clip(output)}{status}"
        file = f"term-{name}.png"
        self.terminals.append((file, command, body))
        return (
            f'<figure class="shot"><img src="{file}"/><figcaption>Terminal capture of '
            f"<code>{esc(command)}</code>, run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC "
            f"(real output; long output cut where marked)</figcaption></figure>"
        )

    def page(
        self,
        name: str,
        url: str,
        caption: str,
        action: Callable[[Any], None] | None = None,
        height: int = 1500,
    ) -> str:
        """Queue a browser screenshot; return its figure HTML."""
        file = f"web-{name}.png"
        self.pages.append((file, url, action, height))
        return f'<figure class="shot"><img src="{file}"/><figcaption>{esc(caption)}</figcaption></figure>'

    def take(self, browser: Any) -> list[str]:
        """Make every queued PNG in BUILD; return the problems met."""
        problems = []
        page = browser.new_page(viewport={"width": 1180, "height": 800}, device_scale_factor=2)
        for file, title, body in self.terminals:
            page.set_content(TERMINAL_HTML.format(title=esc(title), body=esc(body)))
            page.locator(".win").screenshot(path=str(BUILD / file))
        page.close()
        for file, url, action, height in self.pages:
            web = browser.new_page(
                viewport={"width": 1600, "height": height}, device_scale_factor=1.5
            )
            try:
                web.goto(url, timeout=20000)
                web.wait_for_load_state("networkidle", timeout=20000)
                web.wait_for_timeout(2000)
                if action is not None:
                    action(web)
                    web.wait_for_timeout(1500)
                web.screenshot(path=str(BUILD / file))
            except Exception as exc:  # a missing screenshot must not stop the build
                problems.append(f"{file}: {exc}")
                page_ = browser.new_page()
                page_.set_content(
                    f"<p style='font:20px sans-serif'>Screenshot failed: {esc(exc)}</p>"
                )
                page_.screenshot(path=str(BUILD / file))
                page_.close()
            finally:
                web.close()
        return problems


TERMINAL_HTML = """<html><head><style>
body {{ margin: 0; background: #fff; }}
.win {{ width: 1120px; border-radius: 9px; overflow: hidden; background: #1e1f24;
  box-shadow: 0 2px 8px rgba(0,0,0,.25); font-family: Menlo, 'SF Mono', monospace; }}
.bar {{ background: #33343a; color: #c8c8cc; font: 12px -apple-system, sans-serif;
  padding: 7px 12px; display: flex; gap: 7px; align-items: center; }}
.dot {{ width: 11px; height: 11px; border-radius: 50%; display: inline-block; }}
pre {{ margin: 0; padding: 12px 16px; color: #e6e6e6; font-size: 12.5px; line-height: 1.42;
  white-space: pre-wrap; word-break: break-word; }}
</style></head><body><div class="win"><div class="bar">
<span class="dot" style="background:#ff5f57"></span><span class="dot" style="background:#febc2e"></span>
<span class="dot" style="background:#28c840"></span>&nbsp; zsh — {title}</div><pre>{body}</pre></div></body></html>"""


# --- sections ------------------------------------------------------------------------


def brief_slice(start_heading: str, end_heading: str) -> str:
    text = (ROOT / "PROJECT_BRIEF.md").read_text()
    start = text.index(start_heading)
    end = text.index(end_heading, start + len(start_heading))
    return text[start:end]


def standard_sections(codes: Sequence[str]) -> str:
    """The named sections, in the order given, from whichever policy document holds each."""
    parts = [
        part
        for path in sorted((ROOT / "policy").glob("*.md"))
        for part in re.split(r"(?m)^(?=## )", path.read_text())
    ]
    keep = [next(p for p in parts if p.startswith(f"## {c} ")) for c in codes]
    return "\n".join(keep)


def section_requirements(shots: Shots) -> str:
    golden = [
        json.loads(line) for line in (ROOT / "eval/golden/dev.jsonl").read_text().splitlines()
    ]
    golden += [
        json.loads(line) for line in (ROOT / "eval/golden/test.jsonl").read_text().splitlines()
    ]
    counts: dict[str, int] = {}
    for case in golden:
        counts[case["expected_outcome"]] = counts.get(case["expected_outcome"], 0) + 1
    rows = "".join(f"<tr><td>{esc(k)}</td><td>{v}</td></tr>" for k, v in sorted(counts.items()))
    code, out = sh(
        "uv run pytest tests/unit/test_policy_engine.py tests/unit/test_reference_cases_engine.py -q -p no:randomly"
    )
    return f"""
<h1 id="s1">1. Requirements document and policy rules</h1>
<p class="lead">The requirements source is <code>PROJECT_BRIEF.md</code> (639 lines). Every rule
below is testable: the policy is held twice, as Markdown for people and citations and as
structured records for the deterministic engine, and a drift test fails if the two disagree.
The engine's rules are pinned by unit tests and by a frozen golden set of
{len(golden)} labelled cases.</p>
<h2>1.1 The requirement (excerpts from PROJECT_BRIEF.md, section 1)</h2>
<div class="md">{MD.render(brief_slice("### What the system does", "### Success measures"))}</div>
<div class="md">{MD.render(brief_slice("### Success measures", "### The interfaces"))}</div>
<h2>1.2 Policy rules as structured, testable records</h2>
<p><code>policy/entitlements.yaml</code> is the single source of every number the engine checks
(ADR 0008). Each rule names the clause the decision cites.</p>
{snippet("policy/entitlements.yaml", lines=(1, 100), max_lines=100)}
<h2>1.3 The same rules for people: the policy documents (cited clauses)</h2>
<div class="md small">{MD.render(standard_sections(["EQ-4.1", "EQ-4.2", "EQ-5.1", "EQ-6.1", "EQ-11.2"]))}</div>
<h2>1.4 How the rules are tested</h2>
<table><tr><th>Golden expected outcome</th><th>Cases (dev + held-out test)</th></tr>{rows}</table>
<p>The engine's rule tests and the reference cases, run now:</p>
{shots.terminal("engine-tests", "uv run pytest tests/unit/test_policy_engine.py tests/unit/test_reference_cases_engine.py -q", out, code)}
"""


def section_one_tool(shots: Shots) -> str:
    code, out = sh("uv run python scripts/submission/one_tool_check.py")
    log = git(
        "log --reverse --format='%h %ad %s' --date=short --all -- src/kestrel/mcp_server tests/mcp | head -8"
    )
    return f"""
<h1 id="s2">2. Minimal one-tool server and client connection (Suggested Approach step 3)</h1>
<div class="note"><b>Honest timing note.</b> The project's history has no separate one-tool
commit: the MCP server was built test-first, its red tests first and then all the tools at
once in the green commit (see the log at the end of this section). The check on this page was written and run on
{datetime.now(UTC):%Y-%m-%d}, after the full server existed, to show the minimal connection
working end to end. It does not prove the order in which the work was done.</div>
{snippet("scripts/submission/one_tool_check.py", name="build_one_tool_server")}
{snippet("scripts/submission/one_tool_check.py", name="_exercise")}
{shots.terminal("one-tool", "uv run python scripts/submission/one_tool_check.py", out, code)}
<h2>First MCP server commits</h2>
{shots.terminal("mcp-log", "git log --reverse --all -- src/kestrel/mcp_server tests/mcp | head -8", log)}
"""


TOOLS = ("get_request_context", "list_my_equipment", "check_policy", "record_decision")


def tool_table() -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from kestrel.mcp_server.tools import READ_TOOLS, TOOL_ROLES

    tree = ast.parse((ROOT / "src/kestrel/mcp_server/tools.py").read_text())
    docs = {
        n.name: (ast.get_docstring(n) or "").split("\n")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name in TOOL_ROLES
    }
    rows = []
    for name, role in TOOL_ROLES.items():
        mark = ' class="hl"' if name in TOOLS else ""
        kind = "read" if name in READ_TOOLS else "write"
        rows.append(
            f"<tr{mark}><td><code>{name}</code></td><td>{kind}</td><td>{role}</td><td>{esc(docs.get(name, ''))}</td></tr>"
        )
    return (
        "<table><tr><th>Tool</th><th>Kind</th><th>Role needed</th><th>What it does</th></tr>"
        + "".join(rows)
        + "</table>"
    )


def section_server(shots: Shots) -> str:
    code, out = sh("uv run python scripts/inspector_check.py", timeout=600)
    parts = "".join(snippet("src/kestrel/mcp_server/tools.py", name=t, max_lines=70) for t in TOOLS)
    return f"""
<h1 id="s3">3. The MCP server: the four tools</h1>
<p class="lead">The server (<code>src/kestrel/mcp_server/</code>) uses the official MCP Python SDK
(2.3.0) over streamable HTTP on 127.0.0.1, behind locally signed tokens (ADR 0016). It has 15
tools; the four this submission is graded on are highlighted. No tool takes an employee ID:
the server resolves the employee from the conversation or the request, so a model can never
choose whose records to read. Errors are coded tool errors such as <code>[not_found]</code>.</p>
{tool_table()}
<p>The ReAct agent's model sees four argument-free tools bound to the request being decided:
<code>get_requester_entitlements</code> and <code>list_requester_equipment</code> (answered by
<code>get_request_context</code>), <code>check_policy</code>, and <code>propose_decision</code>;
the decision graph then writes the gated result with <code>record_decision</code>
(section 5).</p>
<h2>3.1 The four tools' code</h2>
{parts}
<h2>3.2 Auth and server construction</h2>
{snippet("src/kestrel/mcp_server/server.py", name="build_server")}
<h2>3.3 Every tool listed and called by the official MCP Inspector CLI</h2>
{shots.terminal("inspector", "uv run python scripts/inspector_check.py", out, code)}
"""


TOOL_TESTS = {
    "get_request_context": [
        "tests/mcp/test_tools.py::TestRequestScope",
        "tests/contract/test_record_access.py",
    ],
    "list_my_equipment": [
        "tests/mcp/test_tools.py::TestConversationScope::test_equipment_is_only_theirs",
        "tests/mcp/test_tools.py::TestConversationScope::test_an_unbound_conversation_is_refused",
        "tests/mcp/test_tools.py::TestConversationScope::test_an_extra_employee_argument_is_refused",
        "tests/contract/test_asset_inventory.py",
    ],
    "check_policy": [
        "tests/mcp/test_tools.py::TestPolicyCheck",
        "tests/orchestration/test_policy_check.py",
    ],
    "record_decision": [
        "tests/mcp/test_tools.py::TestWrites::test_checking_policy_then_a_decision",
        "tests/mcp/test_tools.py::TestWrites::test_a_different_second_decision_is_a_conflict",
        "tests/mcp/test_tools.py::TestWrites::test_a_denial_waits_for_sign_off",
        "tests/mcp/test_tools.py::TestWrites::test_reasons_go_with_escalations_only",
        "tests/mcp/test_tools.py::TestWrites::test_per_item_outcomes_must_match_the_requests_lines",
        "tests/unit/test_request_records.py",
        "tests/contract/test_ticketing_system.py",
    ],
    "roles (every tool)": ["tests/mcp/test_tools.py::TestRoles", "tests/mcp/test_http_auth.py"],
}
TEST_SNIPPETS = (
    ("tests/mcp/test_tools.py", "test_request_context_is_the_requesters"),
    ("tests/mcp/test_tools.py", "test_an_unknown_request"),
    ("tests/mcp/test_tools.py", "test_equipment_is_only_theirs"),
    ("tests/mcp/test_tools.py", "test_an_extra_employee_argument_is_refused"),
    ("tests/mcp/test_tools.py", "test_it_is_the_engine_on_the_requesters_records"),
    ("tests/mcp/test_tools.py", "test_a_different_second_decision_is_a_conflict"),
    ("tests/mcp/test_tools.py", "test_reasons_go_with_escalations_only"),
)


def section_tests(shots: Shots) -> str:
    rows, blocks = [], []
    for tool, targets in TOOL_TESTS.items():
        code, out = sh(f"uv run pytest {' '.join(targets)} -v -p no:randomly --no-header", env={})
        summary = next(
            (ln for ln in reversed(out.splitlines()) if " passed" in ln or " failed" in ln),
            "no result",
        )
        rows.append(
            f"<tr><td><code>{esc(tool)}</code></td><td>{'<br/>'.join(esc(t) for t in targets)}</td>"
            f"<td>{esc(summary.strip('= '))}</td></tr>"
        )
        lines = [
            ln
            for ln in out.splitlines()
            if "PASSED" in ln or "FAILED" in ln or "ERROR" in ln or ln.startswith("=")
        ]
        blocks.append(
            f"<h3>{esc(tool)}</h3>"
            + shots.terminal(
                f"tests-{re.sub(r'[^a-z]+', '-', tool)}",
                f"uv run pytest <{tool} tests> -v",
                "\n".join(lines),
                code,
            )
        )
    code_snips = "".join(snippet(p, name=n, max_lines=40) for p, n in TEST_SNIPPETS)
    return f"""
<h1 id="s4">4. Unit tests for each tool's underlying function</h1>
<p class="lead">Each tool is tested twice: through a real server on localhost with the official
client (<code>tests/mcp/</code>: scope, edge cases, coded errors, roles), and at the function
underneath it (the record adapters' contract suites, the policy engine, the request records).
Normal and edge cases for each are listed below and run now.</p>
<table><tr><th>Tool</th><th>Test targets (normal and edge cases)</th><th>Result now</th></tr>{"".join(rows)}</table>
<h2>4.1 Selected tests</h2>
{code_snips}
<h2>4.2 The runs</h2>
{"".join(blocks)}
"""


def section_agent() -> str:
    return f"""
<h1 id="s5">5. The agent and its MCP client connection</h1>
<p class="lead">The agent never touches records directly: every read and write is an MCP tool
call over streamable HTTP, with a fresh short-lived signed token per call
(<code>McpToolGateway</code>). <code>factory.build_agent_tools</code> is the only place that
connection is made. The ReAct pipeline runs a tool loop with a revision-capped critic, and
deterministic code (the policy gate) has the final say.</p>
<h2>5.1 The MCP client connection</h2>
{snippet("src/kestrel/factory.py", name="build_agent_tools")}
{snippet("src/kestrel/adapters/mcp_client/gateway.py", name="McpToolGateway", max_lines=95)}
<h2>5.2 The ReAct loop (Thought → Action → Observation), the tools and the critic</h2>
{snippet("src/kestrel/orchestration/pipelines/react_reflect.py", name="_run")}
{snippet("src/kestrel/orchestration/pipelines/react_reflect.py", name="_turn")}
{snippet("src/kestrel/orchestration/pipelines/react_reflect.py", name="_tool", max_lines=50)}
<h2>5.3 The decider's prompt</h2>
{snippet("prompts/" + _react_template() + ".md")}
"""


def _react_template() -> str:
    text = (ROOT / "src/kestrel/orchestration/pipelines/react_reflect.py").read_text()
    match = re.search(r'REACT_TEMPLATE_ID = "([^"]+)"', text)
    return match.group(1) if match else "react.v1"


# --- the paid run --------------------------------------------------------------------


def pretty_obs(content: str, limit: int = 700) -> str:
    try:
        text = json.dumps(json.loads(content), sort_keys=True, separators=(", ", ": "))
    except (json.JSONDecodeError, TypeError):
        text = content
    if len(text) > limit:
        text = text[:limit] + f"\n... [{len(text) - limit} more characters, cut for length]"
    return text


def react_transcript(result: dict[str, Any]) -> str:
    """Thought / Action / Observation / Reflection, from the recorded model calls."""
    out: list[str] = []
    calls = result["calls"]
    deciders = [c for c in calls if c["role"] == "decider"]
    critics = [c for c in calls if c["role"] == "critic"]
    names: dict[str, str] = {}
    step = 0
    for i, call in enumerate(calls):
        if call["role"] == "decider":
            step += 1
            if call["observations"] and step > 1:
                for obs in call["observations"]:
                    label = names.get(obs["tool_use_id"] or "", "nudge")
                    out.append(
                        f'<div class="obs"><b>Observation</b> ({esc(label)}{", error" if obs["is_error"] else ""})'
                        f"<pre>{esc(pretty_obs(obs['content']))}</pre></div>"
                    )
            thought = call["text"].strip() or " ".join(call["thinking"]).strip()
            thought = re.sub(r"^Thought:\s*", "", thought)
            out.append(
                f'<div class="stephead">Step {step} · decider ({esc(call["template_id"])})</div>'
            )
            if thought:
                out.append(f'<div class="thought"><b>Thought</b> {esc(thought)}</div>')
            else:
                out.append(
                    '<div class="thought missing"><b>Thought</b> (the model wrote no text this turn)</div>'
                )
            for tool in call["tool_calls"]:
                names[tool["id"]] = tool["name"]
                args = json.dumps(tool["input"], indent=1) if tool["input"] else "{}"
                out.append(
                    f'<div class="act"><b>Action</b> <code>{esc(tool["name"])}</code><pre>{esc(args)}</pre></div>'
                )
            out.append(
                f'<div class="meta">tokens: {call["input_tokens"]} in, {call["cache_read_tokens"]} cache read, '
                f"{call['cache_write_tokens']} cache write, {call['output_tokens']} out · ${call['cost_usd']:.4f}</div>"
            )
        else:
            try:
                verdict = json.loads(call["text"])
            except json.JSONDecodeError:
                verdict = {"verdict": "?", "feedback": call["text"]}
            out.append(
                f'<div class="reflect"><b>Reflection (critic, {esc(call["template_id"])}):</b> '
                f"verdict <b>{esc(verdict.get('verdict'))}</b>"
                f"{'; problems: ' + esc('; '.join(verdict.get('problems') or [])) if verdict.get('problems') else ''}"
                f"<br/>{esc(verdict.get('feedback', ''))}"
                f'<div class="meta">${call["cost_usd"]:.4f}</div></div>'
            )
        del i
    summary = (
        f"{len(deciders)} decider calls, {len(critics)} critic calls, ${result['cost_usd']:.4f}"
    )
    return (
        f'<div class="transcript">{"".join(out)}<div class="meta">Run total: {summary}</div></div>'
    )


def expected_html(result: dict[str, Any]) -> str:
    e = result["expected"]
    reasons = ", ".join(e["reasons"]) or "none"
    return f"expected <b>{esc(e['outcome'])}</b> · clauses {esc(', '.join(e['clauses']))} · reasons {esc(reasons)}"


def section_traces(run: dict[str, Any] | None, shots: Shots, phoenix: bool) -> str:
    if run is None:
        return '<h1 id="s6">6. ReAct traces</h1><div class="note">No paid run yet: run scripts/submission/run_four_requests.py --confirm-paid.</div>'
    react = [r for r in run["results"] if r["run"] == "react"]
    parts = []
    for n, result in enumerate(react, start=1):
        decision = result.get("decision") or {}
        shot = ""
        if phoenix and decision.get("trace_url"):
            shot = shots.page(
                f"trace-{result['case']}",
                decision["trace_url"],
                f"Phoenix (local), project {run['phoenix_project']}: the full trace of this run "
                f"({decision['trace_id']}). Agent spans, MCP client spans and the server's tool spans share one trace.",
                action=_expand_trace,
                height=1150,
            )
        parts.append(
            f"""<h2 class="pb">6.{n} {esc(result["title"])} ({esc(result["golden_id"])}, {esc(result["request_number"])})</h2>
<p><b>Employee's words:</b> “{esc(result["employee_words"])}” · golden {expected_html(result)}</p>
{react_transcript(result)}
{shot}"""
        )
    extra = ""
    if phoenix and react and (react[0].get("decision") or {}).get("trace_url"):
        first = react[0]["decision"]
        extra = shots.page(
            "trace-observation",
            first["trace_url"],
            "Phoenix: in the same trace, the MCP client span for check_policy (an Action) with the "
            "tool result the agent received (its Observation) in the span's output.",
            action=lambda page: _select(page, "mcp.call check_policy"),
            height=1150,
        ) + shots.page(
            "traces-list",
            "http://127.0.0.1:6006/projects",
            "Phoenix projects: kestrel-submission holds the traces of these runs.",
            height=800,
        )
    return f"""
<h1 id="s6">6. Full ReAct traces for the four test requests</h1>
<p class="lead">Recorded from the real run of {esc(run["stamp"])} on Microsoft Foundry
(decider <code>{esc(run["models"]["decider"])}</code>, critic <code>{esc(run["models"]["critic"])}</code>),
clock pinned to {esc(run["as_of"])}. Each request was created with the
<code>create_equipment_request</code> MCP tool and decided by the decision graph with
<code>react_reflect</code> as its pipeline (the brief's "ReAct for every request" baseline), so
every request has a full loop. <b>Thought</b> is the text the model wrote in that turn;
<b>Action</b> is each tool call it made; <b>Observation</b> is the tool result the agent sent
back, as the next call received it (long JSON cut where marked); <b>Reflection</b> is the
separate critic's verdict on the proposed decision. Total model cost of the run:
${run["total_cost_usd"]:.4f}.</p>
{"".join(parts)}
<h2 class="pb">6.5 The traces in Phoenix</h2>
{extra}
"""


def _expand_trace(page: Any) -> None:
    """Select the ReAct pipeline span so its attributes show beside the tree."""
    _select(page, "react_reflect")


def _select(page: Any, span: str) -> None:
    try:
        page.get_by_text(span, exact=True).first.click(timeout=5000)
        page.get_by_text("Attributes", exact=True).first.click(timeout=3000)
    except Exception:
        pass
    page.mouse.move(2, 2)  # no hover tooltip in the picture


def section_decisions(run: dict[str, Any] | None) -> str:
    if run is None:
        return ""
    by = {(r["run"], r["case"]): r for r in run["results"]}
    rows, details = [], []
    for case in dict.fromkeys(r["case"] for r in run["results"]):
        react, routed = by.get(("react", case)), by.get(("routed", case))
        ref = react or routed
        assert ref is not None

        def cell(r: dict[str, Any] | None) -> str:
            if r is None:
                return "not run (sensitive text never goes to the large model)"
            d = r.get("decision") or {}
            ok = d.get("outcome") == r["expected"]["outcome"] or (
                r["expected"]["outcome"] == "deny" and r["status"] == "awaiting_signoff"
            )
            return (
                f"{'✅' if ok else '❌'} <b>{esc(r['status'])}</b> via {esc(d.get('pipeline'))}<br/>"
                f"<small>{esc(', '.join(d.get('clauses') or []))}; reasons: {esc(', '.join(d.get('reasons') or []) or 'none')}</small>"
            )

        rows.append(
            f"<tr><td>{esc(ref['title'])}<br/><small>{esc(ref['golden_id'])}</small></td>"
            f"<td><small>{expected_html(ref)}</small></td><td>{cell(react)}</td><td>{cell(routed)}</td></tr>"
        )
        shown = react or routed
        assert shown is not None
        d = shown.get("decision") or {}
        notes = (
            "".join(f"<pre class='note-text'>{esc(n['text'])}</pre>" for n in shown["work_notes"])
            or "<p><small>No work note (not an escalation, or a private case: ADR 0025).</small></p>"
        )
        details.append(
            f"""<h3>{esc(shown["title"])} — {esc(shown["request_number"])}: {esc(shown["status"])}</h3>
<table class="kv"><tr><td>Outcome (after the gate)</td><td>{esc(d.get("outcome"))} → status {esc(shown["status"])}</td></tr>
<tr><td>Cited clauses</td><td>{esc(", ".join(d.get("clauses") or []))}</td></tr>
<tr><td>Escalation reasons</td><td>{esc(", ".join(d.get("reasons") or []) or "none")}</td></tr>
<tr><td>Assigned to</td><td>{esc(shown.get("assigned_to") or "—")}</td></tr>
<tr><td>What the employee is told</td><td>{esc(d.get("explanation"))}</td></tr></table>
<p><b>Case summary for the reviewer</b> (work note written by the graph):</p>{notes}"""
        )
    return f"""
<h1 id="s7" class="pb">7. Final decision for each request, with escalation reasons</h1>
<p class="lead">Left: the four requests decided by ReAct with the critic, then the policy gate.
Right: the same requests through the production router (rules-first for clear cases, ReAct for
off-catalogue, guarded hand-off for sensitive). A denial is shown as <i>awaiting_signoff</i>:
denials need a reviewer's sign-off by default (ADR 0021), so the employee is never told a
denial is final before a person confirms it.</p>
<table><tr><th>Request</th><th>Golden label</th><th>ReAct + critic + gate</th><th>Production routing</th></tr>{"".join(rows)}</table>
{"".join(details)}
"""


def section_reflection(run: dict[str, Any] | None, shots: Shots) -> str:
    critic_rows = []
    if run is not None:
        for r in run["results"]:
            for c in r["calls"]:
                if c["role"] != "critic":
                    continue
                try:
                    v = json.loads(c["text"])
                except json.JSONDecodeError:
                    v = {"verdict": "?", "feedback": c["text"]}
                critic_rows.append(
                    f"<tr><td>{esc(r['run'])} · {esc(r['golden_id'])}</td><td><b>{esc(v.get('verdict'))}</b></td><td><small>{esc(v.get('feedback'))}</small></td></tr>"
                )
    code, out = sh(
        "uv run pytest tests/orchestration/test_react_reflect.py -v -p no:randomly --no-header -k "
        '"critic or revision or invented_clause or no_real_clause or malformed_critique or overridden_by_the_gate"'
    )
    lines = [
        ln for ln in out.splitlines() if "PASSED" in ln or "FAILED" in ln or ln.startswith("=")
    ]
    return f"""
<h1 id="s8" class="pb">8. The reflection step: confirming and catching drafts</h1>
<p class="lead">Every proposal is checked twice before the gate: first in code (known outcome
and reasons, plain text, clause IDs that exist for this requester), then by a separate critic
call that sees the engine's evaluation, every tool result and the proposal. A
<i>revise</i> goes back to the decider as the tool result, at most twice; a third, or any
failure, escalates.</p>
<h2>8.1 Real run: the critic confirmed every draft</h2>
<p>In the paid run the critic accepted each first proposal, giving its reasons. This is the
"confirms" case of the rubric: the critic checked each cited clause against the policy text and
the outcome against the engine.</p>
<table><tr><th>Run · case</th><th>Verdict</th><th>Critic's reasoning (verbatim)</th></tr>{"".join(critic_rows)}</table>
<h2>8.2 Catching a bad draft (offline test, scripted model)</h2>
<div class="note">The test below uses the fake model with <b>scripted</b> replies, so it shows the
mechanism, not model judgement: the first draft is sent back with a problem, the decider revises,
and the critic accepts the revision. Other tests show an invented clause being dropped and a
proposal with no real clause going back without asking the critic.</div>
{snippet("tests/orchestration/test_react_reflect.py", name="test_the_critic_sends_it_back_once_then_accepts")}
{snippet("src/kestrel/orchestration/pipelines/react_reflect.py", name="_review", max_lines=50)}
{shots.terminal("reflection-tests", "uv run pytest tests/orchestration/test_react_reflect.py -v -k 'critic or revision or ...'", chr(10).join(lines), code)}
"""


def section_pipeline(shots: Shots) -> str:
    code_l, runs = sh("gh run list --branch main -L 6")
    run_id = ""
    for line in runs.splitlines():
        if "completed" in line and "success" in line:
            run_id = next((p for p in line.split("\t") if p.isdigit() and len(p) > 8), "")
            break
    view = sh(f"gh run view {run_id}")[1] if run_id else "(no successful run found)"
    jobs = (
        sh(
            f"gh run view {run_id} --log | grep -E 'passed|failed|All checks|Inspector|checks passed' | tail -25"
        )[1]
        if run_id
        else ""
    )
    pr_number = sh("gh pr list --state merged -L 1 --json number --jq '.[0].number'")[1].strip()
    pr_title = sh("gh pr list --state merged -L 1 --json title --jq '.[0].title'")[1].strip()
    pr = f"{pr_number}\t{pr_title}"
    checks = sh(f"gh pr checks {pr_number}")[1] if pr_number else "(no merged PR found)"
    code_t, local = sh(
        'uv run pytest -m "not integration and not foundry" -q -p no:randomly', env={}, timeout=1200
    )
    local_tail = "\n".join(local.splitlines()[-6:])
    return f"""
<h1 id="s9" class="pb">9. A passing pipeline run</h1>
<p class="lead">Every change goes through a pull request; GitHub Actions runs the workflow below on
the PR and again on <code>main</code> after the rebase merge. CI makes no model calls and needs no
cloud access (fake model, recorded responses, in-memory spans).</p>
{snippet(".github/workflows/ci.yml", max_lines=80)}
{shots.terminal("gh-runs", "gh run list --branch main -L 6", runs, code_l)}
{shots.terminal("gh-view", f"gh run view {run_id}", view)}
{shots.terminal("gh-log", f"gh run view {run_id} --log | grep -E 'passed|failed|checks passed' | tail -25", jobs)}
<h2>The checks on the latest merged pull request (#{esc(pr_number)}: {esc(pr.split(chr(9))[-1])})</h2>
{shots.terminal("pr-checks", f"gh pr checks {pr_number}", checks)}
<h2>The same suite locally, now</h2>
{shots.terminal("local-suite", 'uv run pytest -m "not integration and not foundry" -q', local_tail, code_t)}
"""


# --- the document ----------------------------------------------------------------------

RUBRIC = (
    ("1", "Requirements doc and policy rules, clear and testable", 8),
    ("2", "Minimal one-tool server/client connection confirmed", 7),
    ("3", "MCP server implements all four tools", 12),
    ("4", "Unit tests cover normal and edge cases for each tool, and pass", 13),
    ("5–6", "Agent connects to the MCP server and follows ReAct", 15),
    ("7", "Approves or denies clear-cut requests correctly", 10),
    ("7", "Escalates ambiguous requests with clear reasons", 15),
    ("8", "Reflection improves or confirms at least one draft", 10),
    ("9", "Submitted and passing through the pipeline", 10),
)


def cover(run: dict[str, Any] | None) -> str:
    sha = git("rev-parse --short HEAD")
    branch = git("rev-parse --abbrev-ref HEAD")
    rows = "".join(f"<tr><td>§{s}</td><td>{esc(c)}</td><td>{p}</td></tr>" for s, c, p in RUBRIC)
    stamp = run["stamp"] if run else "none yet"
    cost = f"${run['total_cost_usd']:.4f}" if run else "$0"
    return f"""
<div class="cover">
<div class="kicker">Week 7 submission</div>
<div class="title">Kestrel IT Equipment Assistant</div>
<div class="subtitle">An MCP server for IT equipment records and policy, and a ReAct agent with
self-reflection that approves, denies or escalates equipment requests</div>
<table class="kv"><tr><td>Built from</td><td>commit <code>{esc(sha)}</code> on <code>{esc(branch)}</code>, {datetime.now(UTC):%Y-%m-%d %H:%M} UTC</td></tr>
<tr><td>Model run shown</td><td>{esc(stamp)} (Microsoft Foundry; model cost {cost})</td></tr>
<tr><td>Rebuild</td><td><code>uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py</code></td></tr></table>
<h2>Contents, by rubric line</h2>
<table><tr><th>Section</th><th>Criterion</th><th>Points</th></tr>{rows}</table>
<h2>How to read this document</h2>
<ul>
<li>Every terminal image is the captured output of the command in its caption, run while this PDF
was built. Long output is cut in the middle, and the cut is marked.</li>
<li>Code excerpts are read from the files at build time, with real paths and line numbers.</li>
<li>Traces and decisions come from a real run on Microsoft Foundry, recorded by
<code>scripts/submission/run_four_requests.py</code>; Phoenix screenshots are of those traces.</li>
<li>Anything scripted (the fake model in tests) is labelled as such.</li>
<li><b>The four test requests</b> are golden dev cases: Priya's second monitor (clear approval),
Marcus's laptop refresh (clear denial), Aisha's GPU workstation (off-catalogue escalation), and
Hannah's monitor during a role change (conflicting-data escalation). A fifth, a sensitive
accessibility request, is shown only through production routing: by design it is handed to a
person with no large-model reasoning.</li>
</ul>
</div>
"""


CSS = """
@page { size: A4; margin: 14mm 13mm 16mm 13mm; }
body { font: 10.2pt/1.42 -apple-system, 'Helvetica Neue', Arial, sans-serif; color: #1d1d1f; }
h1 { font-size: 17pt; margin: 0 0 6pt; padding-top: 2pt; border-bottom: 2px solid #0b5cad; color: #0b3d75; break-before: page; }
h2 { font-size: 12.5pt; margin: 12pt 0 4pt; color: #0b3d75; break-after: avoid; }
h2.pb, h1.pb { break-before: page; }
h3 { font-size: 11pt; margin: 9pt 0 3pt; break-after: avoid; }
p.lead { font-size: 10.5pt; }
code { font: 8.6pt Menlo, monospace; background: #f2f4f7; padding: 0 2px; border-radius: 3px; }
table { border-collapse: collapse; width: 100%; margin: 4pt 0 8pt; font-size: 9pt; break-inside: auto; }
th, td { border: 1px solid #d0d5dd; padding: 3pt 5pt; vertical-align: top; text-align: left; }
th { background: #eef3fa; }
tr.hl td { background: #fff7d6; }
table.kv td:first-child { width: 28%; color: #555; }
figure { margin: 6pt 0 10pt; }
figure.snippet { break-inside: auto; }
figcaption { font-size: 8.2pt; color: #555; margin: 2pt 0; }
figure.shot img { width: 100%; border: 1px solid #ddd; border-radius: 4px; }
figure.shot { break-inside: avoid; }
.code { background: #f7f8fa; border: 1px solid #e3e6ea; border-radius: 4px; padding: 5pt 7pt; font: 7.6pt/1.35 Menlo, monospace; white-space: pre-wrap; word-break: break-word; }
.code pre { margin: 0; white-space: pre-wrap; }
.code .linenos { color: #9aa0a6; padding-right: 6px; }
.cut { font-size: 8pt; color: #888; font-style: italic; }
.note { background: #fff8e6; border-left: 4px solid #f0ad00; padding: 5pt 8pt; margin: 6pt 0; font-size: 9.4pt; }
.md h3, .md h2 { font-size: 10.8pt; }
.md.small { font-size: 8.8pt; }
.md.small h2 { font-size: 9.8pt; margin-top: 6pt; }
.transcript { border: 1px solid #d0d5dd; border-radius: 5px; padding: 5pt 8pt; margin: 5pt 0; font-size: 9pt; }
.stephead { font-weight: 600; color: #0b3d75; margin-top: 6pt; border-top: 1px dashed #ccd; padding-top: 3pt; }
.thought { background: #eef6ff; padding: 3pt 6pt; margin: 3pt 0; border-left: 3px solid #3b82f6; }
.thought.missing { background: #f5f5f5; border-left-color: #999; color: #666; }
.act { background: #fff7ed; padding: 3pt 6pt; margin: 3pt 0; border-left: 3px solid #f97316; }
.obs { background: #f0fdf4; padding: 3pt 6pt; margin: 3pt 0; border-left: 3px solid #22c55e; }
.reflect { background: #faf5ff; padding: 4pt 6pt; margin: 4pt 0; border-left: 3px solid #a855f7; }
.transcript pre { font: 7.4pt/1.3 Menlo, monospace; margin: 2pt 0 0; white-space: pre-wrap; word-break: break-word; }
.meta { font-size: 7.8pt; color: #777; }
pre.note-text { font: 8.4pt/1.35 Menlo, monospace; white-space: pre-wrap; background: #f7f8fa; border: 1px solid #e3e6ea; padding: 5pt; }
.cover .kicker { margin-top: 30pt; color: #0b5cad; font-weight: 600; letter-spacing: .08em; text-transform: uppercase; }
.cover .title { font-size: 28pt; font-weight: 700; color: #0b3d75; margin: 4pt 0; }
.cover .subtitle { font-size: 12.5pt; color: #333; margin-bottom: 14pt; }
"""


def shown(path: Path) -> str:
    """A path for messages: relative to the repo when inside it, else whole."""
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def load_run(path: Path | None) -> dict[str, Any] | None:
    candidate = path or RUNS / "latest-foundry.json"
    if not candidate.is_file():
        return None
    return dict(json.loads(candidate.read_text()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--run", type=Path, help="a run_four_requests.py result (default: latest Foundry run)"
    )
    parser.add_argument("--skip-phoenix", action="store_true", help="no Phoenix screenshots")
    parser.add_argument("--out", type=Path, default=PDF)
    args = parser.parse_args(argv)
    from playwright.sync_api import sync_playwright
    from pypdf import PdfReader

    BUILD.mkdir(parents=True, exist_ok=True)
    run = load_run(args.run)
    phoenix = (
        not args.skip_phoenix
        and sh("curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:6006/")[1] == "200"
    )
    if not args.skip_phoenix and not phoenix:
        print("warning: Phoenix is not reachable at http://127.0.0.1:6006; no trace screenshots")
    shots = Shots()
    sections: list[tuple[str, Callable[[], str]]] = [
        ("requirements", lambda: section_requirements(shots)),
        ("one tool", lambda: section_one_tool(shots)),
        ("server", lambda: section_server(shots)),
        ("tests", lambda: section_tests(shots)),
        ("agent", section_agent),
        ("traces", lambda: section_traces(run, shots, phoenix)),
        ("decisions", lambda: section_decisions(run)),
        ("reflection", lambda: section_reflection(run, shots)),
        ("pipeline", lambda: section_pipeline(shots)),
    ]
    body = [cover(run)]
    for name, build in sections:
        print(f"collecting: {name}", flush=True)
        body.append(build())
    style = HtmlFormatter(style="friendly").get_style_defs(".code")
    document = (
        f"<!doctype html><html><head><meta charset='utf-8'><title>Kestrel Week 7 submission</title>"
        f"<style>{CSS}{style}</style></head><body>{''.join(body)}</body></html>"
    )
    index = BUILD / "index.html"
    index.write_text(document)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        problems = shots.take(browser)
        page = browser.new_page()
        page.goto(index.as_uri())
        page.wait_for_load_state("networkidle")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        page.pdf(
            path=str(args.out),
            format="A4",
            print_background=True,
            display_header_footer=True,
            header_template="<span></span>",
            footer_template=(
                "<div style='font-size:7pt;color:#888;width:100%;padding:0 13mm;display:flex;"
                "justify-content:space-between'><span>Kestrel IT Equipment Assistant · Week 7 "
                "submission</span><span><span class='pageNumber'></span> / <span class='totalPages'>"
                "</span></span></div>"
            ),
            margin={"top": "14mm", "bottom": "16mm", "left": "13mm", "right": "13mm"},
        )
        browser.close()
    pages = len(PdfReader(str(args.out)).pages)
    for problem in problems:
        print(f"warning: {problem}")
    print(f"wrote {shown(args.out)}: {pages} pages (limit {PAGE_LIMIT})")
    if pages > PAGE_LIMIT:
        print(f"FAIL: {pages} pages is over the {PAGE_LIMIT}-page limit", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
