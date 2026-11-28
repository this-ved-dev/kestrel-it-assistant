"""Build the Week 7 submission PDF from evidence gathered while it builds.

Usage::

    uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py
    ... build_pdf.py --run .data/submission/runs/<stamp>-live    # a specific live run
    ... build_pdf.py --repo owner/name                           # where CI runs

The sections follow the brief's order (``PROJECT_BRIEF.md`` section 9). While it builds it:

- reruns the free commands (the one-tool check, the tool tests, the reflection tests and
  the CI suite) and shows their real output, cut in the middle when long
- reads code excerpts from the files, with their paths and line numbers
- takes the decisions and steps from the newest live run of ``run_four_requests.py``; it
  never calls the model itself
- starts the app offline on a copy of that run's database and screenshots its pages
- asks ``gh`` for the latest CI run on ``main``

The PDF goes to ``.data/submission/kestrel-week7-submission.pdf``. Playwright (with the
system Chrome) and pypdf come in through ``--with``, so they stay out of the lockfile.
"""

from __future__ import annotations

import argparse
import ast
import base64
import html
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
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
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
REPO = "this-ved-dev/kestrel-it-assistant"
PAGE_LIMIT = 45
MAX_LINES = 60
AS_OF = "2026-11-27"
MD = MarkdownIt("commonmark").enable("table")
ELIGIBILITY_TESTS = "tests/tools/test_check_request_eligibility.py"
LOOP_TESTS = "tests/agent/test_loop.py"
CLEAR = "Approves or denies a clear-cut request"
UNCLEAR = "Escalates an ambiguous request, with its reasons"
PRIVATE = "No steps: a private hand-off makes no model call and keeps no steps."
REVIEW_CAPTION = (
    "The Review page: the escalated cases with their reasons and steps. "
    "Lena's case shows none of her words."
)

RUBRIC = (
    ("1", "Requirements doc and policy rules, clear and testable", 8),
    ("2", "Minimal one-tool server and client connection confirmed", 7),
    ("3", "MCP server implements all four tools", 12),
    ("4", "Unit tests cover normal and edge cases for each tool, and pass", 13),
    ("5", "Agent connects to the MCP server and follows ReAct", 15),
    ("6", "Approves or denies clear-cut requests correctly", 10),
    ("6", "Escalates ambiguous requests with clear reasons", 15),
    ("7", "Reflection improves or confirms at least one draft", 10),
    ("8", "Submitted and passing through the pipeline", 10),
)


# --- helpers -------------------------------------------------------------------------


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def sh(command: str, timeout: int = 900) -> tuple[int, str]:
    """Run a shell command in the repo; return its exit code and its output."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "KESTREL_AS_OF")}
    done = subprocess.run(
        command, shell=True, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout
    )
    return done.returncode, (done.stdout + done.stderr).rstrip()


def clip(text: str, max_lines: int = MAX_LINES) -> str:
    """Cut long output in the middle and say how much was cut."""
    lines = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = max_lines * 2 // 3
    tail = max_lines - head - 1
    cut = len(lines) - head - tail
    return "\n".join([*lines[:head], f"... [{cut} lines cut here] ...", *lines[-tail:]])


def terminal(command: str, max_lines: int = MAX_LINES) -> str:
    """Run a command now and show it as a terminal window, with its exit code."""
    code, output = sh(command)
    stamp = f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC"
    return (
        f'<figure class="term"><div class="bar">$ {esc(command)}</div>'
        f"<pre>{esc(clip(output, max_lines))}\n[exit code {code}]</pre>"
        f"<figcaption>Captured output, run {stamp} while this PDF was built.</figcaption></figure>"
    )


def symbol_lines(path: Path, name: str) -> tuple[int, int]:
    """The first and last line of a function or class called ``name``."""
    for node in ast.walk(ast.parse(path.read_text())):
        if (
            isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.name == name
        ):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            return start, int(node.end_lineno or node.lineno)
    raise KeyError(f"{name} is not in {path}")


def snippet(rel: str, name: str | None = None, max_lines: int = 80) -> str:
    """A highlighted excerpt of a repo file, captioned with its path and line numbers."""
    path = ROOT / rel
    lines = path.read_text().splitlines()
    start, end = symbol_lines(path, name) if name else (1, len(lines))
    body = lines[start - 1 : end]
    note = ""
    if len(body) > max_lines:
        note = f'<div class="cut">... {len(body) - max_lines} more lines in the file ...</div>'
        body = body[:max_lines]
    language = {".yml": "yaml", ".yaml": "yaml"}.get(path.suffix, "python")
    formatter = HtmlFormatter(linenos="inline", linenostart=start, cssclass="code")
    code = highlight("\n".join(body), get_lexer_by_name(language), formatter)
    label = f"{rel}:{start}-{start + len(body) - 1}" + (f" ({name})" if name else "")
    return f'<figure class="snippet"><figcaption>{esc(label)}</figcaption>{code}{note}</figure>'


def brief_html(start_heading: str, end_heading: str) -> str:
    """A slice of PROJECT_BRIEF.md, rendered as HTML."""
    text = (ROOT / "PROJECT_BRIEF.md").read_text()
    start = text.index(start_heading)
    end = text.index(end_heading, start + len(start_heading))
    return f'<div class="md">{MD.render(text[start:end])}</div>'


def find_run(root: Path) -> Path | None:
    """The newest live run under ``root/runs``, or None. Offline runs are never shown."""
    runs = sorted(p for p in (root / "runs").glob("*-live") if (p / "result.json").is_file())
    return runs[-1] if runs else None


def action_line(step: Mapping[str, Any]) -> str:
    """``tool(arguments)``, as the app's "Show steps" writes it."""
    arguments = step.get("arguments") or {}
    if not arguments:
        return str(step["action"])
    shown = ", ".join(f"{k}={json.dumps(v, sort_keys=True)}" for k, v in sorted(arguments.items()))
    return f"{step['action']}({shown})"


def transcript(steps: Sequence[Mapping[str, Any]]) -> str:
    """Thought, Action and Observation for each step, as plain escaped text."""
    rows = []
    for number, step in enumerate(steps, start=1):
        by = " (called by code)" if step.get("by") == "code" else ""
        parts = [f'<div class="stephead">Step {number}: {esc(step["kind"])}{by}</div>']
        if step.get("thought"):
            parts.append(f'<div class="thought"><b>Thought</b> {esc(step["thought"])}</div>')
        parts.append(f'<div class="act"><b>Action</b> {esc(action_line(step))}</div>')
        if step.get("observation"):
            parts.append(f'<div class="obs"><b>Observation</b> {esc(step["observation"])}</div>')
        rows.append("".join(parts))
    return f'<div class="transcript">{"".join(rows)}</div>'


def shot(file: str | None, caption: str) -> str:
    if not file:
        return f'<p class="note">Screenshot not taken: {esc(caption)}</p>'
    return (
        f'<figure class="shot"><img src="{file}"/><figcaption>{esc(caption)}</figcaption></figure>'
    )


# --- the app, offline, on a copy of the live run's database --------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait(url: str, seconds: float = 120) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2)  # noqa: S310 - a loopback URL we built
            return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"{url} did not answer within {seconds:.0f}s")


@contextmanager
def app_on(run_dir: Path) -> Iterator[str]:
    """The MCP server and Streamlit on loopback ports, reading a copy of the run's data.

    The copy keeps the evidence untouched. The model is the offline one: the pages shown
    only read what the live run stored, and the request form is labelled as offline.
    """
    data = Path(tempfile.mkdtemp(prefix="kestrel-pdf-"))
    shutil.copy2(run_dir / "kestrel.db", data / "kestrel.db")
    mcp, ui = _free_port(), _free_port()
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith(("KESTREL_", "ANTHROPIC_"))},
        "KESTREL_DOTENV": os.devnull,
        "KESTREL_DATA_DIR": str(data),
        "KESTREL_AS_OF": AS_OF,
        "KESTREL_LLM_PROVIDER": "fake",
        "KESTREL_RETRIEVAL_MODELS": "fake",
        "KESTREL_VECTOR_STORE": "memory",
        "KESTREL_MCP_SIGNING_KEY": key,
        "KESTREL_MCP_URL": f"http://127.0.0.1:{mcp}/mcp",
        "KESTREL_LOG_LEVEL": "WARNING",
    }
    log = (BUILD / "app.log").open("w")
    python = sys.executable
    procs = [
        subprocess.Popen(
            [python, "-m", "kestrel.mcp_server", "--port", str(mcp)],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=log,
        )
    ]
    try:
        _wait(f"http://127.0.0.1:{mcp}/healthz")
        procs.append(
            subprocess.Popen(
                [python, "-m", "streamlit", "run", "app/streamlit_app.py"]
                + ["--server.port", str(ui), "--server.headless", "true"],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=log,
            )
        )
        _wait(f"http://127.0.0.1:{ui}/_stcore/health")
        yield f"http://127.0.0.1:{ui}"
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            proc.wait(timeout=20)
        log.close()
        shutil.rmtree(data, ignore_errors=True)


class Pages:
    """Drives the app in Chrome and saves full-length screenshots into BUILD."""

    def __init__(self, browser: Any, base: str) -> None:
        self.page = browser.new_page(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        self.base = base

    def sign_in(self, name: str) -> None:
        """Sign in as a demo persona from the sidebar picker."""
        page = self.page
        page.goto(self.base)
        page.get_by_role("button", name="Sign in").wait_for()
        page.get_by_test_id("stSidebar").get_by_test_id("stSelectbox").click()
        page.get_by_role("option", name=re.compile(re.escape(name))).click()
        page.get_by_role("button", name="Sign in").click()
        page.get_by_text(f"Signed in as {name}").wait_for()

    def open(self, title: str) -> None:
        """Open a page from the sidebar."""
        self.page.get_by_test_id("stSidebarNav").get_by_text(title, exact=True).click()
        self.page.get_by_role("heading", name=title).first.wait_for()

    def expand(self, label: str | re.Pattern[str]) -> None:
        """Open every expander whose label matches."""
        for summary in self.page.get_by_test_id("stExpander").get_by_text(label).all():
            summary.click()
        time.sleep(0.5)

    def save(self, file: str) -> str:
        """Grow the window to the page's height, so nothing is cut, and screenshot it."""
        time.sleep(0.8)
        height = self.page.evaluate(
            "() => document.querySelector('[data-testid=stMainBlockContainer]').scrollHeight"
        )
        self.page.set_viewport_size({"width": 1280, "height": max(900, int(height) + 120)})
        time.sleep(0.4)
        self.page.screenshot(path=str(BUILD / file))
        self.page.set_viewport_size({"width": 1280, "height": 900})
        return file


def take_screenshots(browser: Any, run_dir: Path, run: Mapping[str, Any]) -> dict[str, str]:
    """Every screenshot the PDF uses, keyed by case or page."""
    files: dict[str, str] = {}
    with app_on(run_dir) as base:
        pages = Pages(browser, base)
        for case in run["cases"]:
            pages.sign_in(case["name"])
            pages.open("My requests")
            pages.expand(re.compile(case["request_number"]))
            pages.expand("Show steps")
            files[case["key"]] = pages.save(f"ui-{case['key']}.png")
        reviewer = next(c["review"] for c in run["cases"] if c.get("review"))["reviewer"]
        name = {"KES-1004": "Dana Whitfield"}.get(reviewer, reviewer)
        pages.sign_in(name)
        pages.open("Review")
        files["review"] = pages.save("ui-review.png")
        pages.sign_in("Priya Raman")
        pages.page.get_by_label("Your request").fill("Could I get a USB-C dock for my desk?")
        pages.page.get_by_role("button", name="Continue").click()
        pages.page.get_by_role("button", name="Submit").wait_for()
        files["form"] = pages.save("ui-form.png")
    return files


# --- sections ------------------------------------------------------------------------


def cover(run: Mapping[str, Any] | None, run_dir: Path | None) -> str:
    sha = sh("git rev-parse --short HEAD")[1]
    rows = "".join(f"<tr><td>{s}</td><td>{esc(c)}</td><td>{p}</td></tr>" for s, c, p in RUBRIC)
    if run and run_dir:
        cost = run["total_cost_usd"]
        shown = f"{esc(run_dir.name)}: Claude on Microsoft Foundry, model cost ${cost:.4f}"
    else:
        shown = "none: run run_four_requests.py --confirm-paid first"
    return f"""
<div class="cover">
<div class="kicker">Week 7 submission</div>
<div class="title">Kestrel IT Equipment Assistant</div>
<div class="subtitle">An MCP server with four tools, and a ReAct agent with reflection that
approves, denies or escalates IT equipment requests. The model proposes; code decides.</div>
<table class="kv">
<tr><td>Built from</td><td>commit <code>{esc(sha)}</code>,
{datetime.now(UTC):%Y-%m-%d %H:%M} UTC</td></tr>
<tr><td>Live run shown</td><td>{shown}</td></tr>
<tr><td>Rebuild</td><td><code>uv run --with playwright==1.58.0 --with pypdf python
scripts/submission/build_pdf.py</code></td></tr>
</table>
<h2>Contents, by rubric line</h2>
<table><tr><th>Section</th><th>Criterion</th><th>Points</th></tr>{rows}</table>
<h2>How to read this document</h2>
<ul>
<li>Every terminal window is the real output of the command above it, run while this PDF was
built. Long output is cut in the middle, and the cut is marked.</li>
<li>Code excerpts are read from the files at build time, with their paths and line numbers.</li>
<li>Decisions, steps and costs come from one live run of
<code>scripts/submission/run_four_requests.py --confirm-paid</code>. It sends each request
through the same service the app uses: intake, confirmation, the agent over MCP, the critic and
the policy gate. The app screenshots show that run's stored results.</li>
<li>Anything produced by the offline model is labelled as such.</li>
</ul>
</div>"""


def section_requirements() -> str:
    return f"""
<h1>1. Requirements and policy rules</h1>
<p class="lead">From <code>PROJECT_BRIEF.md</code>. Each rule names its policy clause and the
test that checks it. <code>policy/entitlements.yaml</code> holds every number, and a test fails
if the policy documents disagree with it.</p>
{brief_html("## 2. Request data", "## 4. Decision flow")}
<h2>Decision flow</h2>
{brief_html("## 4. Decision flow", "## 5. MCP server")}
"""


def section_one_tool() -> str:
    return f"""
<h1>2. The one-tool server and client check</h1>
<p class="lead">The smallest working pair: an MCP server with one tool over streamable HTTP on
localhost, and the official MCP client listing and calling it. No keys, no model calls.</p>
<p class="note">Written after the full server, so it shows that the SDK and transport work end
to end, not when that was first checked.</p>
{terminal("uv run python scripts/submission/one_tool_check.py")}
{snippet("scripts/submission/one_tool_check.py", "build_one_tool_server")}
"""


def section_server() -> str:
    return f"""
<h1>3. The MCP server and its four tools</h1>
<p class="lead">Each tool is a plain function first (<code>mcp_server/functions.py</code>), then
served over streamable HTTP (<code>mcp_server/server.py</code>). Every call carries a signed
token for one run: the server rejects an employee or request the token doesn't name, and only
the write role may flag.</p>
{brief_html("## 5. MCP server", "## 6. Agent")}
{snippet("src/kestrel/mcp_server/server.py", "_tools")}
{snippet("src/kestrel/mcp_server/server.py", "_run")}
{snippet("src/kestrel/mcp_server/functions.py", "check_request_eligibility")}
{snippet("src/kestrel/mcp_server/functions.py", "flag_for_human_review")}
"""


def section_tests() -> str:
    return f"""
<h1>4. Tool tests: normal and edge cases, passing</h1>
<p class="lead">Each tool has its own test file: the four demo cases, an unknown employee,
another employee's request, blank and unknown items, an unknown role, flagging twice. The
server tests call the tools over HTTP with no token, a wrong claim and the wrong role.</p>
{terminal("uv run pytest tests/tools -v -p no:randomly", max_lines=90)}
{snippet(ELIGIBILITY_TESTS, "test_an_unknown_employee_is_not_found")}
{snippet(ELIGIBILITY_TESTS, "test_another_employees_request_is_not_found")}
"""


def section_agent() -> str:
    return f"""
<h1>5. The agent: MCP client and ReAct loop</h1>
<p class="lead">The agent reaches data only through the MCP client: no database access. Each
turn the model writes a short Thought and calls a tool (the Action); the agent's code fills in
the employee and request, calls the tool over MCP with a fresh token, and returns the
Observation. It can't propose before an eligibility check succeeds, and it stops at 8 steps, a
deadline or the cost ceiling.</p>
{snippet("src/kestrel/agent/loop.py", "run")}
{snippet("src/kestrel/agent/loop.py", "_bind")}
{snippet("src/kestrel/adapters/mcp_client/run_tools.py", "McpRunTools")}
<h2>The gate has the final say</h2>
{snippet("src/kestrel/agent/decide.py", "conclude")}
"""


def _final(case: Mapping[str, Any]) -> str:
    return str(case.get("final_status") or case["status"])


def _case_block(case: Mapping[str, Any], shots: Mapping[str, str], group: str) -> str:
    status = case["status"].replace("_", " ")
    if _final(case) != case["status"]:
        status += f", then {_final(case).replace('_', ' ')} after review"
    expected = case.get("expected_final") or case["expected"]
    review = ""
    if case.get("review"):
        r = case["review"]
        review = (
            f"<p><b>Sign-off</b> {esc(r['reviewer'])} chose {esc(r['action'])}: "
            f"{esc(r['note'])}<br/><b>Final reply</b> {esc(case.get('final_text', ''))}</p>"
        )
    steps = transcript(case["steps"]) if case["steps"] else f'<p class="note">{PRIVATE}</p>'
    caption = f"{case['name']} on My requests, with Show steps open: the live run's result."
    title = f"{case['name']} ({case['request_number']}): {status}"
    return f"""
<div class="group pb">{esc(group)}</div>
<h2>{esc(title)}</h2>
<table class="kv"><tr><td>Request</td><td>{esc(case["text"])}</td></tr>
<tr><td>Expected</td><td>{esc(expected)} ({esc(case["rule"])})</td></tr>
<tr><td>Reply</td><td>{esc(case["reply"])}</td></tr>
<tr><td>Clauses</td><td>{esc(", ".join(case["clauses"]) or "none")}</td></tr>
<tr><td>Model cost</td><td>${case["cost_usd"]:.4f}</td></tr></table>
{review}
{steps}
{shot(shots.get(case["key"]), caption)}
"""


def section_decisions(run: Mapping[str, Any] | None, shots: Mapping[str, str]) -> str:
    if not run:
        return '<h1>6. Decisions</h1><p class="note">No live run yet.</p>'
    rows = "".join(
        f"<tr><td>{esc(c['name'])}</td><td>{esc(c['rule'])}</td>"
        f"<td>{esc(c.get('expected_final') or c['expected'])}</td><td>{esc(_final(c))}</td>"
        f"<td>{'yes' if c['ok'] else 'NO'}</td><td>${c['cost_usd']:.4f}</td></tr>"
        for c in run["cases"]
    )
    verdict = (
        "Every request reached its expected outcome."
        if run["ok"]
        else "Not every request reached its expected outcome: see the rows marked NO."
    )
    ledger = run["ledger"]
    chain = "verifies" if ledger["verified"] else "does NOT verify"
    models = ", ".join(f"{k} {v}" for k, v in run["models"].items())
    clear = [c for c in run["cases"] if _final(c) in ("approved", "denied")]
    unclear = [c for c in run["cases"] if c not in clear]
    return f"""
<h1>6. ReAct traces and decisions for the four requests</h1>
<p class="lead">One live run, {esc(run["ran_at"][:16].replace("T", " "))} UTC, as of
{esc(run["as_of"])}. Models: {esc(models)}. {verdict} Total model cost
${run["total_cost_usd"]:.4f}. The decision ledger holds {ledger["entries"]} entries and its hash
chain {chain}.</p>
<table><tr><th>Employee</th><th>Rule</th><th>Expected</th><th>Got</th><th>Match</th>
<th>Cost</th></tr>{rows}</table>
<p>A proposed denial is never final on its own: Marcus's request waits for a reviewer, who
signs it off on the Review page. Escalations show their reason, and when the agent didn't flag
the request itself, code calls <code>flag_for_human_review</code> (labelled "called by code").</p>
{"".join(_case_block(c, shots, CLEAR) for c in clear)}
{"".join(_case_block(c, shots, UNCLEAR) for c in unclear)}
<h2 class="pb">The reviewer's queue after the run</h2>
{shot(shots.get("review"), REVIEW_CAPTION)}
<h2 class="pb">The confirmation form (offline model)</h2>
<p>Before anything is stored, intake reads the request and the employee confirms the fields.
This screenshot used the offline model, so it cost nothing.</p>
{shot(shots.get("form"), "The Request page after Continue: the fields to confirm, offline.")}
"""


def section_reflection(run: Mapping[str, Any] | None) -> str:
    rows, verdicts = "", []
    for case in run["cases"] if run else []:
        for step in case["steps"]:
            if step["kind"] == "reflection":
                rows += (
                    f"<tr><td>{esc(case['name'])}</td><td>{esc(step['action'])}</td>"
                    f"<td>{esc(step['observation'])}</td></tr>"
                )
                if step["action"] == "critic":
                    verdicts.append(step["observation"])
    accepted = sum(v == "Accepted." for v in verdicts)
    live = (
        f"In the live run the critic reviewed {len(verdicts)} drafts and accepted "
        f"{accepted} of them as they were."
    )
    return f"""
<h1>7. Reflection</h1>
<p class="lead">Before a draft is final, code checks it (an outcome, clauses that exist and the
employee may see, a short explanation), then a critic model reviews it against the tool
results and may send it back, at most twice. {live}</p>
<table><tr><th>Employee</th><th>Step</th><th>Result</th></tr>{rows}</table>
<h2>A draft improved by reflection</h2>
<p>These tests show the critic sending a draft back and the code check dropping a clause the
model invented. The model's replies are scripted; the loop, the tools, the critic step and the
code checks are the real ones.</p>
{snippet(LOOP_TESTS, "test_the_critic_sends_it_back_once_then_accepts")}
{snippet(LOOP_TESTS, "test_invented_clauses_are_dropped_and_none_left_is_sent_back")}
{terminal("uv run pytest tests/agent/test_loop.py -v -p no:randomly -k TestReflection")}
{snippet("src/kestrel/agent/loop.py", "_propose")}
"""


def section_pipeline(repo: str) -> str:
    code, runs = sh(f"gh run list --repo {repo} --branch main --limit 5")
    found = re.search(r"\bsuccess\b.*?\t(\d{8,})\t", runs) if code == 0 else None
    if found:
        evidence = terminal(f"gh run list --repo {repo} --branch main --limit 5") + terminal(
            f"gh run view {found.group(1)} --repo {repo}"
        )
    else:
        evidence = f'<p class="note">No successful run on {esc(repo)} yet.</p>'
    return f"""
<h1>8. A passing pipeline run</h1>
<p class="lead">GitHub Actions runs this workflow on every pull request and on
<code>main</code>: lint, format and types; the tests with coverage gates; gitleaks over the
history; a dependency audit; and the container build and smoke test. CI never calls the
model.</p>
{evidence}
{snippet(".github/workflows/ci.yml", max_lines=120)}
<h2>The same suite locally, now</h2>
{terminal('uv run pytest -m "not integration and not foundry" -q -p no:randomly | tail -3')}
"""


CSS = (Path(__file__).parent / "pdf.css").read_text()

FOOTER = (
    "<div style='font-size:7pt;color:#888;width:100%;padding:0 13mm;display:flex;"
    "justify-content:space-between'><span>Kestrel IT Equipment Assistant: Week 7 submission"
    "</span><span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--run", type=Path, help="a live run folder (default: the newest)")
    parser.add_argument("--repo", default=REPO, help=f"where CI runs (default: {REPO})")
    parser.add_argument("--out", type=Path, default=PDF)
    args = parser.parse_args(argv)

    from playwright.sync_api import sync_playwright
    from pypdf import PdfReader

    shutil.rmtree(BUILD, ignore_errors=True)  # only this script's own output
    BUILD.mkdir(parents=True)
    run_dir = args.run or find_run(OUT_DIR)
    run = json.loads((run_dir / "result.json").read_text()) if run_dir else None
    if run is not None and run.get("mode") != "live":
        print(f"{run_dir} is not a live run", file=sys.stderr)
        return 2

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        shots: dict[str, str] = {}
        if run and run_dir:
            print("screenshots: the app on a copy of the live run", flush=True)
            shots = take_screenshots(browser, run_dir, run)
        body = [cover(run, run_dir)]
        for name, build in (
            ("requirements", section_requirements),
            ("one-tool check", section_one_tool),
            ("server", section_server),
            ("tool tests", section_tests),
            ("agent", section_agent),
            ("decisions", lambda: section_decisions(run, shots)),
            ("reflection", lambda: section_reflection(run)),
            ("pipeline", lambda: section_pipeline(args.repo)),
        ):
            print(f"collecting: {name}", flush=True)
            body.append(build())
        style = HtmlFormatter(style="friendly").get_style_defs(".code")
        index = BUILD / "index.html"
        index.write_text(
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>Kestrel Week 7 submission</title><style>{CSS}{style}</style></head>"
            f"<body>{''.join(body)}</body></html>"
        )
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
            footer_template=FOOTER,
            margin={"top": "14mm", "bottom": "16mm", "left": "13mm", "right": "13mm"},
        )
        browser.close()

    pages = len(PdfReader(str(args.out)).pages)
    print(f"wrote {args.out}: {pages} pages (limit {PAGE_LIMIT})")
    if pages > PAGE_LIMIT:
        print(f"{pages} pages is over the {PAGE_LIMIT}-page limit", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
