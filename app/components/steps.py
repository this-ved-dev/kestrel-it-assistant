"""A reply and its "Show steps", as plain text only (brief section 7).

Model text (thoughts, explanations, observations) goes through ``st.text``, never Markdown,
so nothing the model or the employee wrote can format or link. Labels and headings are
built here from fixed strings and the service's status labels.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import streamlit as st

from kestrel.domain.requests import Step
from kestrel.service import RequestView


def action_line(step: Step) -> str:
    """``tool(arguments)``, or what the code checked."""
    if not step.arguments:
        return step.action
    arguments = ", ".join(f"{k}={_value(v)}" for k, v in sorted(step.arguments.items()))
    return f"{step.action}({arguments})"


def show_steps(steps: Sequence[Step]) -> None:
    """A collapsed list of Thought, Action and Observation. Nothing for a private run."""
    if not steps:
        return
    with st.expander("Show steps", expanded=False):
        for number, step in enumerate(steps, start=1):
            by = " (called by code)" if step.by == "code" else ""
            st.text(f"Step {number}: {step.kind}{by}")
            if step.thought:
                st.text(f"Thought: {step.thought}")
            st.text(f"Action: {action_line(step)}")
            if step.observation:
                st.text(f"Observation: {step.observation}")


def show_reply(view: RequestView) -> None:
    """Status, the explanation, the clauses and the steps."""
    st.subheader(view.label, anchor=False)
    st.text(view.text)
    if view.clauses:
        st.text(f"Policy: {', '.join(view.clauses)}")
    show_steps(view.steps)


def _value(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, Mapping | list):
        return json.dumps(value, sort_keys=True)
    return str(value)
