"""The Activity panel: stored spans turned into the steps a run took (ADR 0037).

Spans are stored after redaction (``telemetry.store``). This module decides what an
employee or reviewer sees of them, from an allow-list:

- **Tools:** the name, the arguments and the result.
- **Retrieval:** which passages were found, with their scores.
- **Models:** the model, the role, tokens, cost and time. Never a prompt, a system text or
  the model's thoughts: no span attribute that holds them is read here.
- **The policy gate:** the rules that fired, the proposal and the decision that stands.

A private run (a sensitive turn, a private hand-off, or a request the caller says is
private) shows one step, "Handed off privately", and nothing else.

Pure: standard library only, no I/O.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

AttributeValue = str | bool | int | float | list[str] | list[bool] | list[int] | list[float]

StepKind = Literal["route", "tool", "retrieval", "model", "answer", "gate", "wait", "private"]

PRIVATE_TITLE = "Handed off privately"
PRIVATE_DETAIL = "This request is private. Its steps are not shown."
WITHHELD = "Content withheld (sensitive)"
MAX_PAYLOAD_CHARS = 4000
MAX_PASSAGES = 5

# A trace's root span name -> the run's label. Read-only routes are not runs.
RUN_LABELS: Mapping[str, str] = {
    "api.turn": "Turn",
    "api.submit": "Submit",
    "api.form": "Request form",
    "api.action": "Action",
    "api.review": "Review",
    "worker.job": "Decision run",
}
_IN_PROGRESS = "Decision run"
_REDACTED = "kestrel.content_redacted"


@dataclass(frozen=True)
class SpanRecord:
    """One stored span, as the exporter wrote it.

    Attributes:
        trace_id: 32 lowercase hex characters.
        span_id: 16 lowercase hex characters.
        parent_id: The parent span's ID, or None for a trace's root.
        name: The span name, e.g. ``"mcp.call check_policy"``.
        start_ns: Start, in nanoseconds since the epoch.
        end_ns: End, in nanoseconds since the epoch.
        status: ``"OK"``, ``"ERROR"`` or ``"UNSET"``.
        attributes: The span's attributes after redaction.
        conversation_id: The conversation the span belongs to, if any (``session.id``).
        request_number: The request the span belongs to, if any.
    """

    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    start_ns: int
    end_ns: int
    status: str
    attributes: Mapping[str, AttributeValue] = field(default_factory=dict)
    conversation_id: str | None = None
    request_number: str | None = None

    @property
    def duration_ms(self) -> float:
        """How long the span took."""
        return round((self.end_ns - self.start_ns) / 1e6, 1)


@dataclass(frozen=True)
class Step:
    """One line in the Activity panel.

    Attributes:
        kind: What sort of step it is (picks the icon).
        title: One line, written by code from allow-listed fields.
        duration_ms: How long it took.
        ok: False when the span ended in error.
        facts: Short label and value pairs (model, tokens, cost, scores).
        input: The tool's arguments as JSON, or None.
        output: The tool's result as JSON, or None.
    """

    kind: StepKind
    title: str
    duration_ms: float
    ok: bool = True
    facts: tuple[tuple[str, str], ...] = ()
    input: str | None = None
    output: str | None = None


@dataclass(frozen=True)
class Run:
    """One trace: a turn, a submit, a decision run or a review.

    Attributes:
        trace_id: The trace it came from.
        label: "Turn", "Decision run" and so on.
        started_ns: When it started.
        duration_ms: How long it took, or None while it is still running.
        steps: What it did, in order.
        request_number: The request it was about, if any.
        private: True when only the private hand-off marker is shown.
    """

    trace_id: str
    label: str
    started_ns: int
    duration_ms: float | None
    steps: tuple[Step, ...]
    request_number: str | None = None
    private: bool = False

    @property
    def running(self) -> bool:
        """True while the run's root span hasn't ended."""
        return self.duration_ms is None


def present(spans: Iterable[SpanRecord], *, private: frozenset[str] = frozenset()) -> list[Run]:
    """Group spans into runs, oldest first, keeping only what may be shown.

    Args:
        spans: Stored spans, in any order, from any number of traces.
        private: Request numbers whose runs show only the private hand-off marker.
    """
    traces: dict[str, list[SpanRecord]] = {}
    for span in spans:
        traces.setdefault(span.trace_id, []).append(span)
    runs = [_run(trace_id, found, private) for trace_id, found in traces.items()]
    return sorted((r for r in runs if r is not None), key=lambda r: r.started_ns)


def _run(trace_id: str, spans: list[SpanRecord], private: frozenset[str]) -> Run | None:
    spans = sorted(spans, key=lambda s: (s.start_ns, s.end_ns))
    root = next((s for s in spans if s.parent_id is None), None)
    if root is not None and root.name not in RUN_LABELS:
        return None  # a read route, or something else that isn't a run
    number = next((s.request_number for s in spans if s.request_number), None)
    if root is None and number is None:
        return None  # a turn still in flight: shown once it ends
    label = RUN_LABELS[root.name] if root is not None else _IN_PROGRESS
    started = root.start_ns if root is not None else spans[0].start_ns
    duration = root.duration_ms if root is not None else None
    if _is_private(spans, number, private):
        marker = Step("private", PRIVATE_TITLE, 0.0, facts=(("Note", PRIVATE_DETAIL),))
        return Run(trace_id, label, started, duration, (marker,), number, private=True)
    by_id = {s.span_id: s for s in spans}
    steps = tuple(step for s in spans if (step := _step(s, by_id, spans)) is not None)
    return Run(trace_id, label, started, duration, steps, number)


def _is_private(spans: Sequence[SpanRecord], number: str | None, private: frozenset[str]) -> bool:
    if number is not None and number in private:
        return True
    for s in spans:
        if s.name == "conversation.handoff":
            return True
        if s.name == "router" and s.attributes.get("kestrel.router.sensitive") is True:
            return True
        if s.attributes.get("kestrel.pipeline") == "guarded_handoff":
            return True
    return False


def _step(
    span: SpanRecord, by_id: Mapping[str, SpanRecord], spans: Sequence[SpanRecord]
) -> Step | None:
    name, a = span.name, span.attributes
    ok = span.status != "ERROR"
    if name == "router":
        return _route(span)
    if name.startswith("mcp.call "):
        parent = by_id.get(span.parent_id or "")
        if parent is not None and parent.name == "react_reflect.tool":
            return None  # shown as the model's tool call
        return Step(
            "tool",
            name.removeprefix("mcp.call "),
            span.duration_ms,
            ok,
            _withheld(a),
            _payload(a.get("input.value")),
            _payload(a.get("output.value")),
        )
    if name == "react_reflect.tool":
        return _react_tool(span, spans)
    if name in ("model.call", "react_reflect.decide", "react_reflect.critique"):
        return _model(span)
    if name == "retrieve":
        return _retrieval(span)
    if name == "grounded_answer":
        return _answer(span)
    if name == "policy_gate":
        return _gate(span)
    if name == "decision.await_review":
        return Step("wait", "Waiting for a reviewer", span.duration_ms, ok)
    return None


def _route(span: SpanRecord) -> Step:
    a = span.attributes
    facts = [
        ("Type", _text(a.get("kestrel.request_type"))),
        ("Pipeline", _text(a.get("kestrel.pipeline"))),
        ("Decided by", _text(a.get("kestrel.router.source"))),
        ("In scope", _text(a.get("kestrel.router.in_scope"))),
    ]
    fired = a.get("kestrel.router.rules_fired")
    if isinstance(fired, list) and fired:
        facts.append(("Rules fired", ", ".join(str(f) for f in fired)))
    if "kestrel.router.type_confidence" in a:
        facts.append(("Confidence", _text(a["kestrel.router.type_confidence"])))
    facts += _tokens(a)
    if "kestrel.router.cost_usd" in a:
        facts.append(("Cost", _usd(a["kestrel.router.cost_usd"])))
    title = f"Routed as {_text(a.get('kestrel.request_type'))}"
    return Step("route", title, span.duration_ms, span.status != "ERROR", tuple(facts))


def _react_tool(span: SpanRecord, spans: Sequence[SpanRecord]) -> Step:
    a = span.attributes
    call = next(
        (s for s in spans if s.parent_id == span.span_id and s.name.startswith("mcp.call ")), None
    )
    facts = [("Step", _text(a.get("kestrel.react.step")))]
    if "kestrel.react.mcp_tool" in a:
        facts.append(("MCP tool", _text(a["kestrel.react.mcp_tool"])))
    if a.get("kestrel.react.refused") is True:
        facts.append(("Refused", "yes: an unknown tool or an argument"))
    output = _payload(call.attributes.get("output.value")) if call is not None else None
    if call is not None:
        facts += _withheld(call.attributes)
    title = f"{_text(a.get('tool.name'))} (asked for by the model)"
    return Step("tool", title, span.duration_ms, span.status != "ERROR", tuple(facts), None, output)


def _model(span: SpanRecord) -> Step:
    a = span.attributes
    role = _text(a.get("kestrel.model.role"))
    facts = [("Model", _text(a.get("llm.model_name"))), ("Role", role)]
    if "kestrel.prompt.template_id" in a:
        facts.append(("Prompt", _text(a["kestrel.prompt.template_id"])))
    facts += _tokens(a)
    if "kestrel.cost_usd" in a:
        facts.append(("Cost", _usd(a["kestrel.cost_usd"])))
    calls = a.get("kestrel.react.tool_calls")
    if isinstance(calls, list) and calls:
        facts.append(("Asked for", ", ".join(str(c) for c in calls)))
    if "kestrel.react.verdict" in a:
        facts.append(("Verdict", _text(a["kestrel.react.verdict"])))
    error = a.get("kestrel.model.error") or a.get("kestrel.react.error")
    if error:
        facts.append(("Error", _text(error)))
    step = a.get("kestrel.react.step")
    title = f"Model call: {role}" + (f", step {step}" if step is not None else "")
    return Step("model", title, span.duration_ms, span.status != "ERROR", tuple(facts))


def _retrieval(span: SpanRecord) -> Step:
    a = span.attributes
    facts = [("Profile", _text(a.get("kestrel.retrieval.profile")))]
    if "kestrel.retrieval.supported" in a:
        facts.append(("Supported", _text(a["kestrel.retrieval.supported"])))
    if "kestrel.retrieval.reason" in a:
        facts.append(("Reason", _text(a["kestrel.retrieval.reason"])))
    passages = _passages(a)
    facts += [(f"#{i + 1}", f"{pid}  score {score:.2f}") for i, (pid, score) in enumerate(passages)]
    if not passages and a.get(_REDACTED) is True:
        facts.append(("Passages", WITHHELD))
    title = f"Searched the policy: {len(passages)} passage{'s' if len(passages) != 1 else ''}"
    return Step("retrieval", title, span.duration_ms, span.status != "ERROR", tuple(facts))


def _passages(a: Mapping[str, AttributeValue]) -> list[tuple[str, float]]:
    found: list[tuple[str, float]] = []
    for i in range(MAX_PASSAGES):
        pid = a.get(f"retrieval.documents.{i}.document.id")
        score = a.get(f"retrieval.documents.{i}.document.score")
        if pid is None:
            break
        found.append((str(pid), float(score) if isinstance(score, (int, float)) else 0.0))
    return found


def _answer(span: SpanRecord) -> Step:
    a = span.attributes
    facts = [("Answered", _text(a.get("kestrel.answer.answered")))]
    cited = a.get("kestrel.answer.citations")
    if isinstance(cited, list) and cited:
        facts.append(("Cited", ", ".join(str(c) for c in cited)))
    if "kestrel.answer.refusal" in a:
        facts.append(("Refusal", _text(a["kestrel.answer.refusal"])))
    if "kestrel.cost_usd" in a:
        facts.append(("Cost", _usd(a["kestrel.cost_usd"])))
    return Step("answer", "Grounded answer", span.duration_ms, span.status != "ERROR", tuple(facts))


def _gate(span: SpanRecord) -> Step:
    a = span.attributes
    facts = [
        ("Proposed", _text(a.get("kestrel.gate.proposed"))),
        ("Engine", _text(a.get("kestrel.gate.engine_outcome"))),
        ("Final", _text(a.get("kestrel.gate.final"))),
        ("Status", _text(a.get("kestrel.gate.status"))),
    ]
    for key, label in (
        ("kestrel.gate.rules_fired", "Rules fired"),
        ("kestrel.gate.rules_passed", "Rules passed"),
        ("kestrel.gate.clauses", "Clauses"),
    ):
        value = a.get(key)
        if isinstance(value, list):
            facts.append((label, ", ".join(str(v) for v in value) or "none"))
    if "kestrel.gate.override_reason" in a:
        facts.append(("Override", _text(a["kestrel.gate.override_reason"])))
    title = f"Policy gate: {_text(a.get('kestrel.gate.final'))}"
    return Step("gate", title, span.duration_ms, span.status != "ERROR", tuple(facts))


def _tokens(a: Mapping[str, AttributeValue]) -> list[tuple[str, str]]:
    facts: list[tuple[str, str]] = []
    if "llm.token_count.prompt" in a:
        facts.append(("Tokens in", _text(a["llm.token_count.prompt"])))
    if "llm.token_count.completion" in a:
        facts.append(("Tokens out", _text(a["llm.token_count.completion"])))
    read = a.get("llm.token_count.prompt_details.cache_read")
    if isinstance(read, int) and read:
        facts.append(("Cache read", str(read)))
    write = a.get("llm.token_count.prompt_details.cache_write")
    if isinstance(write, int) and write:
        facts.append(("Cache write", str(write)))
    return facts


def _withheld(a: Mapping[str, AttributeValue]) -> tuple[tuple[str, str], ...]:
    return (("Content", WITHHELD),) if a.get(_REDACTED) is True else ()


def _payload(value: AttributeValue | None) -> str | None:
    """A JSON payload, pretty-printed and capped; None if there is none."""
    if not isinstance(value, str) or not value:
        return None
    try:
        text = json.dumps(json.loads(value), indent=2, ensure_ascii=False, sort_keys=True)
    except ValueError:
        text = value
    if len(text) > MAX_PAYLOAD_CHARS:
        text = text[:MAX_PAYLOAD_CHARS] + "\n… (cut)"
    return text


def _text(value: AttributeValue | None) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value)


def _usd(value: AttributeValue) -> str:
    return f"${float(value):.4f}" if isinstance(value, (int, float)) else _text(value)


def run_to_json(run: Run) -> dict[str, object]:
    """A run as plain JSON values (for the API)."""
    return {
        "trace_id": run.trace_id,
        "label": run.label,
        "started_ns": run.started_ns,
        "duration_ms": run.duration_ms,
        "running": run.running,
        "request_number": run.request_number,
        "private": run.private,
        "steps": [
            {
                "kind": s.kind,
                "title": s.title,
                "duration_ms": s.duration_ms,
                "ok": s.ok,
                "facts": [list(f) for f in s.facts],
                "input": s.input,
                "output": s.output,
            }
            for s in run.steps
        ],
    }
