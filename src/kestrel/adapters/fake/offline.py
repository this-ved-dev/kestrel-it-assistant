"""An offline model for the demo and the free tests (``KESTREL_LLM_PROVIDER=fake``).

It plays each role from the prompt alone, the way the real model is asked to:

- intake: matches the employee's words against the catalogue in the prompt, and reads
  quantity, replacement, delivery and a "because" reason;
- the agent: checks eligibility for the item the facts name, flags when the check says
  escalate, then proposes what the check found (so the gate sees an agreeing proposal);
- the critic: accepts;
- a policy answer: quotes the first passage offered, or says it can't answer.

It never decides anything itself: every outcome comes from the real tool results.
"""

from __future__ import annotations

import json
import re

from kestrel.adapters.fake.model import FakeReply
from kestrel.domain.prompts import (
    UNTRUSTED_TAG,
    Json,
    Prompt,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
)

INTAKE = "intake.v1"
DECIDER = "agent.v1"
CRITIC = "agent_critic.v1"
ANSWER = "grounded_answer.v3"

CHECK, FLAG, PROPOSE = "check_request_eligibility", "flag_for_human_review", "propose_decision"
_GATE_ONLY = frozenset({"run_cost_ceiling", "engine_disagreement", "flagged_for_review"})
_LABEL = re.compile(r'call check_request_eligibility with item "([^"]+)"')
_WORDS = re.compile(r"[a-z0-9]+")
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_QUANTITY = re.compile(r"(?<![\w-])(\d{1,2}|one|two|three|four|five)(?![\w-])\s+[a-z]")
_REPLACE = re.compile(r"\b(replace|replacement|broke|broken|faulty|stopped working)\b")
_NEW_ONE = re.compile(r"\b(new one|another one|upgrade)\b")
_MY = re.compile(r"\bmy\s+([a-z0-9-]+)")
_HELD = re.compile(r"^Current equipment: (.+)\.$", flags=re.M)
_PLURALS = {"mice": "mouse", "laptops": "laptop", "monitors": "monitor", "headsets": "headset"}


def respond(prompt: Prompt) -> str | FakeReply:
    """The reply for ``prompt``.

    Raises:
        ValueError: For a prompt this model doesn't play.
    """
    if prompt.template_id == INTAKE:
        return _intake(prompt)
    if prompt.template_id == DECIDER:
        return _decide(prompt)
    if prompt.template_id == CRITIC:
        return json.dumps({"verdict": "accept", "problems": [], "feedback": ""})
    if prompt.template_id == ANSWER:
        return _answer(prompt)
    raise ValueError(f"the offline model has no reply for {prompt.template_id}")


# --- intake -------------------------------------------------------------------------------


def _intake(prompt: Prompt) -> str:
    text = _employee_text(prompt)
    lowered = text.lower()
    catalogue = _catalogue(prompt)
    item = _match(lowered, catalogue)
    # As the prompt asks: replacing something they hold means the held item's ID.
    renewing = bool(_NEW_ONE.search(lowered))
    held = _held_item(lowered, _held(prompt, catalogue), catalogue)
    if held is not None and (renewing or _REPLACE.search(lowered)):
        item = held
    quantity = _QUANTITY.search(lowered)
    count = 1
    if quantity:
        word = quantity.group(1)
        count = max(1, min(10, _NUMBERS[word] if word in _NUMBERS else int(word)))
    because = re.search(r"\bbecause\s+(.+)$", text, flags=re.I | re.S)
    delivery = (
        "home" if "home" in lowered else "office" if re.search(r"office|desk", lowered) else None
    )
    return json.dumps(
        {
            "sensitive": False,
            "manipulation": False,
            "item_id": item,
            "description": "" if item else text.strip()[:200],
            "quantity": count,
            "replacement": bool(_REPLACE.search(lowered)) or (renewing and item == held),
            "reason": because.group(1).strip()[:300] if because else None,
            "delivery": delivery,
        }
    )


def _employee_text(prompt: Prompt) -> str:
    block = prompt.messages[0].blocks[0]
    assert isinstance(block, TextBlock)
    found = re.search(rf"<{UNTRUSTED_TAG}>\n(.*)\n</{UNTRUSTED_TAG}>", block.text, flags=re.S)
    return found.group(1) if found else block.text


def _catalogue(prompt: Prompt) -> dict[str, set[str]]:
    """Item ID to the words of its name and category, from the prompt's catalogue."""
    items: dict[str, set[str]] = {}
    for block in prompt.system:
        for line in block.text.splitlines():
            found = re.match(r"([A-Z0-9-]+): (.+) \(([a-z_]+)\)$", line)
            if found:
                words = _WORDS.findall(f"{found.group(2)} {found.group(3)}".lower())
                items[found.group(1)] = {w for w in words if w != "inch"}
    return items


def _held(prompt: Prompt, catalogue: dict[str, set[str]]) -> list[str]:
    """The catalogue IDs of the equipment the request context says they hold."""
    block = prompt.messages[0].blocks[0]
    assert isinstance(block, TextBlock)
    found = _HELD.search(block.text)
    words = set(re.findall(r"[A-Z0-9-]+", found.group(1))) if found else set()
    return [item_id for item_id in catalogue if item_id in words]


def _held_item(lowered: str, held: list[str], catalogue: dict[str, set[str]]) -> str | None:
    """The held item "my <thing>" names, if exactly one matches."""
    mine = {_PLURALS.get(w, w) for w in _MY.findall(lowered)}
    found = [item_id for item_id in held if catalogue[item_id] & mine]
    return found[0] if len(found) == 1 else None


def _match(lowered: str, catalogue: dict[str, set[str]]) -> str | None:
    for item_id in catalogue:
        if item_id.lower() in lowered:
            return item_id
    words = {_PLURALS.get(w, w) for w in _WORDS.findall(lowered)}
    scores = {item_id: len(names & words) for item_id, names in catalogue.items()}
    best = max(scores.values(), default=0)
    top = [item_id for item_id, score in scores.items() if score == best]
    return top[0] if best > 0 and len(top) == 1 else None


# --- the agent ----------------------------------------------------------------------------


def _decide(prompt: Prompt) -> FakeReply:
    results = _results(prompt)
    check = results.get(CHECK)
    if check is None:
        block = prompt.messages[0].blocks[0]
        assert isinstance(block, TextBlock)
        label = _LABEL.search(block.text)
        item = label.group(1) if label else "the requested item"
        return _turn("I'll check this request against the policy first.", CHECK, {"item": item})
    content, failed = check
    data = _json(content) if not failed else None
    if data is None:
        if FLAG not in results:
            reason = "The eligibility check failed, so a person should decide."
            return _turn(
                "The check failed; a person should look at this.", FLAG, {"reason": reason}
            )
        return _propose("escalate", [], ["no_supporting_policy"], "The check could not run.")
    outcome = str(data.get("outcome", "escalate"))
    clauses = _strings(data.get("clauses"))
    reasons = [r for r in _strings(data.get("reasons")) if r not in _GATE_ONLY]
    if outcome == "escalate" and FLAG not in results:
        why = ", ".join(r.replace("_", " ") for r in reasons) or "the policy doesn't settle it"
        return _turn("The check says a person decides.", FLAG, {"reason": f"Escalate: {why}."})
    steps = _strings(data.get("next_steps"))
    return _propose(outcome, clauses, reasons or ["no_supporting_policy"], " ".join(steps))


def _results(prompt: Prompt) -> dict[str, tuple[str, bool]]:
    """The latest result of each tool the agent called, with whether it failed."""
    names: dict[str, str] = {}
    results: dict[str, tuple[str, bool]] = {}
    for message in prompt.messages:
        for block in message.blocks:
            if isinstance(block, ToolUseBlock):
                names[block.id] = block.name
            elif isinstance(block, ToolResultBlock) and block.tool_use_id in names:
                results[names[block.tool_use_id]] = (block.content, block.is_error)
    return results


def _propose(outcome: str, clauses: list[str], reasons: list[str], next_step: str) -> FakeReply:
    proposal: dict[str, Json] = {
        "outcome": outcome,
        "clauses": list[Json](clauses),
        "reasons": list[Json](reasons) if outcome == "escalate" else [],
        "why": f"The eligibility check says {outcome}, under the cited clauses.",
        "next_step": next_step or "Nothing more is needed.",
        "rationale": "This follows the eligibility check's result.",
    }
    return _turn(f"The check supports {outcome}; I'll propose it.", PROPOSE, proposal)


def _turn(thought: str, tool: str, arguments: dict[str, Json]) -> FakeReply:
    return FakeReply(text=f"Thought: {thought}", tool_calls=((tool, arguments),))


def _json(content: str) -> dict[str, Json] | None:
    try:
        data = json.loads(content)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _strings(value: Json) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


# --- a policy answer ----------------------------------------------------------------------


def _answer(prompt: Prompt) -> str:
    block = prompt.messages[0].blocks[0]
    assert isinstance(block, TextBlock)
    passages = re.split(r"^\[(\d+)\] ", block.text, flags=re.M)[1:]
    if not passages:
        return json.dumps({"answerable": "no", "statements": []})
    number, passage = passages[0], passages[1]
    body = " ".join(passage.partition("\n")[2].split())
    sentence = re.split(r"(?<=\.)\s", body, maxsplit=1)[0]
    statement = {"text": sentence, "passage": int(number), "quote": " ".join(body.split()[:6])}
    return json.dumps({"answerable": "yes", "statements": [statement]})
