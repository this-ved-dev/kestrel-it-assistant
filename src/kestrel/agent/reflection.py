"""Reflection: checking a proposed decision in code, then reading the critic's verdict.

A proposal is checked in code first (outcome, reasons, plain text, clause IDs that exist
for the requester). Clause IDs that don't exist are dropped, never trusted. The critic then
answers with a structured verdict, accept or revise.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from kestrel.domain.gate import GATE_ONLY_REASONS
from kestrel.domain.models import EscalationReason, Outcome
from kestrel.domain.prompts import Json

TEXT_LIMIT = 400  # characters kept of each model-written text field
PROPOSABLE_REASONS = tuple(r.value for r in EscalationReason if r not in GATE_ONLY_REASONS)

DECISION_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "outcome": {"type": "string", "enum": ["approve", "deny", "escalate"]},
        "clauses": {"type": "array", "items": {"type": "string"}},
        "reasons": {
            "type": "array",
            "items": {"type": "string", "enum": [*PROPOSABLE_REASONS]},
        },
        "why": {"type": "string"},
        "next_step": {"type": "string"},
        "rationale": {"type": "string"},
    },
    "required": ["outcome", "clauses", "reasons", "why", "next_step", "rationale"],
}
CRITIQUE_SCHEMA: dict[str, Json] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["accept", "revise"]},
        "problems": {"type": "array", "items": {"type": "string"}},
        "feedback": {"type": "string"},
    },
    "required": ["verdict", "problems", "feedback"],
}


class Malformed(ValueError):
    """A proposal the code refuses before the critic sees it."""


@dataclass(frozen=True)
class Draft:
    """A proposal that passed the code's checks.

    Attributes:
        outcome: Approve, deny or escalate.
        clauses: Cited clause IDs that exist for the requester, in the model's order.
        dropped: Cited IDs that don't exist (or that the requester may not see).
        reasons: Escalation reasons (empty unless escalating).
        why: Plain text: why a person must look, or what the decision rests on.
        next_step: Plain text: the suggested next step.
        rationale: Plain text: how the evidence leads to the outcome.
    """

    outcome: Outcome
    clauses: tuple[str, ...]
    dropped: tuple[str, ...]
    reasons: tuple[EscalationReason, ...]
    why: str
    next_step: str
    rationale: str

    def as_json(self) -> dict[str, Json]:
        """The draft as plain JSON, for the critic and the result data."""
        return {
            "outcome": self.outcome.value,
            "clauses": list(self.clauses),
            "dropped_clauses": list(self.dropped),
            "reasons": [r.value for r in self.reasons],
            "why": self.why,
            "next_step": self.next_step,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class Critique:
    """The critic's verdict on one draft."""

    accept: bool
    problems: tuple[str, ...]
    feedback: str


def parse_draft(raw: Mapping[str, Json], valid: frozenset[str]) -> Draft:
    """Check a ``propose_decision`` call. Clause IDs that don't exist are dropped, not trusted.

    Raises:
        Malformed: With a message the model can act on.
    """
    unknown = set(raw) - set(DECISION_SCHEMA["properties"])  # type: ignore[arg-type]
    if unknown:
        raise Malformed(f"Unknown fields: {', '.join(sorted(unknown))}.")
    try:
        outcome = Outcome(str(raw["outcome"]))
        if outcome not in (Outcome.APPROVE, Outcome.DENY, Outcome.ESCALATE):
            raise ValueError(outcome)
    except (KeyError, ValueError):
        raise Malformed("outcome must be approve, deny or escalate.") from None
    clauses_raw = raw.get("clauses")
    reasons_raw = raw.get("reasons")
    if not isinstance(clauses_raw, list) or not isinstance(reasons_raw, list):
        raise Malformed("clauses and reasons must be lists.")
    try:
        reasons = unique(EscalationReason(str(r)) for r in reasons_raw)
    except ValueError:
        raise Malformed(f"reasons must be from: {', '.join(PROPOSABLE_REASONS)}.") from None
    if set(reasons) & GATE_ONLY_REASONS:
        raise Malformed(f"reasons must be from: {', '.join(PROPOSABLE_REASONS)}.")
    if outcome is Outcome.ESCALATE and not reasons:
        raise Malformed("An escalation needs at least one reason.")
    cited = unique(str(c).strip() for c in clauses_raw)
    texts = {name: plain(raw.get(name)) for name in ("why", "next_step", "rationale")}
    empty = [name for name, text in texts.items() if not text]
    if empty:
        raise Malformed(f"These must be plain text and not empty: {', '.join(empty)}.")
    return Draft(
        outcome=outcome,
        clauses=tuple(c for c in cited if c in valid),
        dropped=tuple(c for c in cited if c not in valid),
        reasons=reasons if outcome is Outcome.ESCALATE else (),
        why=texts["why"],
        next_step=texts["next_step"],
        rationale=texts["rationale"],
    )


def parse_critique(text: str) -> Critique:
    """The critic's structured verdict.

    Raises:
        Malformed: If it doesn't fit the schema.
    """
    try:
        data = json.loads(text)
        verdict = data["verdict"]
        if verdict not in ("accept", "revise"):
            raise ValueError(verdict)
        problems = tuple(p for p in (plain(p) for p in data["problems"]) if p)
        return Critique(verdict == "accept", problems, plain(data["feedback"]))
    except (ValueError, KeyError, TypeError) as exc:
        raise Malformed("malformed critique") from exc


_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_TAG = re.compile(r"<[^>]*>")
_URL = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
_MARKUP = re.compile(r"[*_`#>|~\[\]<]")


def plain(value: object, limit: int = TEXT_LIMIT) -> str:
    """Model text as plain text: no Markdown, HTML or links, one line, capped."""
    if not isinstance(value, str):
        return ""
    text = _LINK.sub(r"\1", value)
    text = _TAG.sub(" ", text)
    text = _URL.sub(" ", text)
    text = _MARKUP.sub(" ", text)
    return " ".join(text.split())[:limit].strip()


def unique[T](items: Iterator[T] | Sequence[T]) -> tuple[T, ...]:
    """The items in order, without repeats."""
    return tuple(dict.fromkeys(items))
