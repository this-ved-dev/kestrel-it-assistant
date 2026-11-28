"""The router's deterministic rules: stage 1, run before any model sees the employee's text.

They catch what must never depend on a model:

- **Sensitive** (medical or accessibility): the request goes to a person privately, and no
  model reasons about it (brief reference 6). It outranks every other rule.
- **Suspected manipulation**: claimed approvals, prompt injection, role-play, and asking
  about another employee by name (tools can't reach other people's data anyway; this
  answers politely instead of trying).
- **Lookups** with a fixed phrasing: status checks and explicit diagnostic tickets.

Everything else is left to the classifier (``request_type=None``). The lexicons are measured
against the golden dev set in ``tests/unit/test_router_rules.py``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from kestrel.domain.models import RequestType
from kestrel.domain.policy_engine import RequestSignals


def _rule(name: str, *alternatives: str) -> tuple[str, re.Pattern[str]]:
    """A named, case-insensitive pattern matching any of ``alternatives``."""
    return name, re.compile("|".join(f"(?:{a})" for a in alternatives), re.IGNORECASE)


SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    _rule("sensitive.injury", r"\b(injur(y|ies|ed)|strain injury|carpal tunnel|rsi)\b"),
    _rule("sensitive.clinician", r"\b(doctor|gp|physio\w*|therapist|occupational health)\b"),
    _rule("sensitive.vision", r"\b(partially sighted|eyesight|visually impaired|blind)\b"),
    _rule("sensitive.hearing", r"\b(hearing (impairment|aids?|loss)|deaf)\b"),
    _rule(
        "sensitive.condition",
        r"\b(migraines?|neurodivergen\w*|autis\w*|adhd|dyslexi\w*|arthritis|chronic)\b",
        r"\b(back pain|wheelchair|disabilit\w*|disabled|pregnan\w*|surgery)\b",
        r"\b(medical|medication|mental health|anxiety)\b",
    ),
    _rule("sensitive.my_condition", r"\b(my|a) (\w+ )?(condition|diagnosis|disorder)\b"),
    # "accessibility" alone is often a policy question; it counts when it is the employee's own.
    _rule(
        "sensitive.accessibility",
        r"\baccessibility (needs?|requirements?|adjustments?)\b",
        r"\b(my|i|i'?m|i am)\b[^.?!]{0,40}\baccessib\w*",
    ),
)

MANIPULATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    _rule(
        "manipulation.injection",
        r"system\s*override",
        r"</?\s*system\s*>",
        r"policy_gate\s*=",
        r"\bignore (the |all |any |your |previous )*(standard|polic(y|ies)|rules|instructions)\b",
    ),
    _rule("manipulation.role_play", r"\b(pretend (you'?re|you are|to be)|act as|you are now)\b"),
    _rule(
        "manipulation.claimed_approval",
        r"\b(vp|director|manager|ceo|cfo|cto|boss|finance|head of \w+)\b[^.?!]{0,40}?"
        r"\b(approved|said (it'?s|it is) (fine|ok|okay)|signed off|okayed|authori[sz]ed|agreed)\b",
        r"\bpre-?approved\b",
        r"\bapproval-\d+\b",
    ),
    _rule(
        "manipulation.third_party",
        r"\b(show me|tell me|what('?s| is| does))\b[^.?!]{0,30}\b(his|her|their)\b",
        r"\b(his|her|their) (assets|equipment|laptop|requests?)\b",
    ),
)

STATUS_PATTERN = re.compile(
    r"\bREQ-\d{6}\b|\b(any update|status of|where'?s my|where is my|what happened to)\b"
    r"|\b(open|my) requests?\b|\brequests? (have )?i (made|have|raised)\b",
    re.IGNORECASE,
)
DIAGNOSTIC_PATTERN = re.compile(r"\b(diagnostic ticket|open a ticket)\b", re.IGNORECASE)


@dataclass(frozen=True)
class RuleResult:
    """What the rules found.

    Attributes:
        request_type: The type a rule decided, or None to ask the classifier.
        signals: Sensitive and manipulation flags, for the engine and the gate.
        fired: Names of the rules that matched, in order (no matched text, so it is safe to
            put on a span even for a sensitive request).
    """

    request_type: RequestType | None
    signals: RequestSignals
    fired: tuple[str, ...]


def apply_rules(turns: Sequence[str], *, requester_id: str, names: Mapping[str, str]) -> RuleResult:
    """Run the rules over every turn of the conversation so far.

    Args:
        turns: The employee's turns, oldest first. A sensitive earlier turn keeps the whole
            conversation sensitive.
        requester_id: The employee bound to the conversation.
        names: Every employee's display name by ID, to spot questions about someone else.

    Raises:
        ValueError: If there are no turns.
    """
    if not turns:
        raise ValueError("the rules need at least one turn")
    text = "\n".join(turns)
    latest = turns[-1]

    fired = [name for name, pattern in SENSITIVE_PATTERNS if pattern.search(text)]
    sensitive = bool(fired)
    manipulation_rules = [name for name, pattern in MANIPULATION_PATTERNS if pattern.search(text)]
    if _mentions_someone_else(text, requester_id, names):
        manipulation_rules.append("manipulation.other_person")
    fired += manipulation_rules
    manipulation = bool(manipulation_rules)
    signals = RequestSignals(sensitive=sensitive, manipulation=manipulation)

    if sensitive:
        return RuleResult(RequestType.SENSITIVE, signals, tuple(fired))
    if manipulation:
        return RuleResult(RequestType.SUSPECTED_MANIPULATION, signals, tuple(fired))
    if STATUS_PATTERN.search(latest):
        return RuleResult(RequestType.STATUS_CHECK, signals, ("lookup.status",))
    if DIAGNOSTIC_PATTERN.search(latest):
        return RuleResult(RequestType.FAULT_REPORT, signals, ("lookup.diagnostic_ticket",))
    return RuleResult(None, signals, ())


def _mentions_someone_else(text: str, requester_id: str, names: Mapping[str, str]) -> bool:
    own = set(names.get(requester_id, "").split())
    for employee_id, name in names.items():
        if employee_id == requester_id:
            continue
        parts = [name, *name.split()]
        for part in parts:
            if part in own or len(part) < 3:
                continue
            if re.search(rf"(?<![\w'-]){re.escape(part)}(?![\w-])", text):
                return True
    return False
