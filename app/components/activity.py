"""The Activity panel: what each run did, step by step (ADR 0037).

The API builds the steps from stored spans (``kestrel.domain.activity``), so it has
already decided what may be shown: tool arguments and results, passages and scores,
model, tokens, cost and time, and the gate's rules. Never a prompt or a thought. This
module only lays them out:

- **Every string from the payload is plain text.** A step's title can hold a tool name
  the model asked for, and its facts and payloads come from tool results, so they go
  through ``st.text`` and ``st.code``, which render no Markdown or HTML. Expander labels
  and captions are this module's own constants.
- **Newest run first.** The newest one is open; older ones are collapsed.
- **A private run shows its one step, "Handed off privately", and nothing else.**
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import streamlit as st

EMPTY = "Nothing yet. Each step the assistant takes shows up here."
UNAVAILABLE = "The steps can't be loaded right now."
FACT = "· "  # before each fact, under its step
ICONS: Mapping[str, str] = {
    "route": "↪",
    "tool": "🔧",
    "retrieval": "🔎",
    "model": "🧠",
    "answer": "💬",
    "gate": "⚖",
    "wait": "⏳",
    "private": "🔒",
}
RUN_ICONS: Mapping[str, str] = {
    "Turn": ":material/chat:",
    "Submit": ":material/send:",
    "Request form": ":material/assignment:",
    "Action": ":material/touch_app:",
    "Decision run": ":material/rule:",
    "Review": ":material/how_to_reg:",
}


def render_activity(runs: Sequence[Mapping[str, Any]]) -> None:
    """Every run, newest first, each in an expander with its steps."""
    if not runs:
        st.caption(EMPTY)
        return
    for index, run in enumerate(reversed(runs)):
        _run(run, newest=index == 0)


def run_label(run: Mapping[str, Any]) -> str:
    """The expander label: written here from the run's fixed label, number and time."""
    label = str(run.get("label", "Run"))
    label = label if label in RUN_ICONS else "Run"
    number = str(run.get("request_number") or "")
    if number and _is_request_number(number):
        label += f" · {number}"
    duration = run.get("duration_ms")
    if run.get("running"):
        label += " · running…"
    elif isinstance(duration, (int, float)):
        label += f" · {_duration(float(duration))}"
    return label


def _run(run: Mapping[str, Any], *, newest: bool) -> None:
    label = str(run.get("label", ""))
    with st.expander(run_label(run), expanded=newest, icon=RUN_ICONS.get(label)):
        steps = [s for s in run.get("steps") or [] if isinstance(s, Mapping)]
        if not steps:
            st.caption("No steps recorded.")
        for step in steps:
            _step(step)


def _step(step: Mapping[str, Any]) -> None:
    kind = str(step.get("kind", ""))
    icon = ICONS.get(kind, "•")
    duration = step.get("duration_ms")
    timing = f" · {_duration(float(duration))}" if isinstance(duration, (int, float)) else ""
    failed = "" if step.get("ok", True) else " · failed"
    st.text(f"{icon} {step.get('title', '')}{timing}{failed}")
    facts = [f for f in step.get("facts") or [] if isinstance(f, Sequence) and len(f) == 2]
    for label, value in facts:
        st.text(f"{FACT}{label}: {value}")
    if kind == "private":
        return
    for heading, field in (("Arguments", "input"), ("Result", "output")):
        payload = step.get(field)
        if isinstance(payload, str) and payload:
            st.caption(heading)
            st.code(payload, language="json", wrap_lines=True)


def _duration(ms: float) -> str:
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms"


def _is_request_number(value: str) -> bool:
    prefix, _, digits = value.partition("-")
    return prefix == "REQ" and digits.isdigit()
