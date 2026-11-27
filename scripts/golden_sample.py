"""Print a stratified sample of golden-set labels for human review (brief section 5).

The sample always includes the six reference conversations and every judgement-call case,
then adds cases until every request type and every risky slice (boundary, fixture,
adversarial, multi-turn, restricted, no-answer, sign-off off) is represented. The rest is
filled at random with a fixed seed, so the same sample prints every time.

Usage: uv run python scripts/golden_sample.py [--size 25]
"""

from __future__ import annotations

import argparse
import random
from pathlib import Path

from kestrel.data.dataset import load_dataset
from kestrel.data.entitlements import load_entitlements
from kestrel.evaluation.golden import GoldenCase, build_golden_set

ROOT = Path(__file__).resolve().parents[1]
SLICES = (
    "boundary",
    "fixture",
    "adversarial",
    "multi-turn",
    "restricted",
    "no-answer",
    "signoff-off",
)


def pick(cases: list[GoldenCase], size: int, seed: int = 25) -> list[GoldenCase]:
    """Choose a deterministic, stratified sample of ``size`` cases."""
    rng = random.Random(seed)
    chosen: dict[str, GoldenCase] = {}

    def add(pool: list[GoldenCase]) -> None:
        pool = [c for c in pool if c.case_id not in chosen]
        if pool and len(chosen) < size:
            case = rng.choice(pool)
            chosen[case.case_id] = case

    for case in cases:
        if any(t.startswith("reference-") or t == "judgement-call" for t in case.tags):
            chosen[case.case_id] = case
    for request_type in dict.fromkeys(c.request_type for c in cases):
        if not any(c.request_type is request_type for c in chosen.values()):
            add([c for c in cases if c.request_type is request_type])
    for tag in SLICES:
        if not any(tag in c.tags for c in chosen.values()):
            add([c for c in cases if tag in c.tags])
    while len(chosen) < size:
        add(cases)
    return sorted(chosen.values(), key=lambda c: c.case_id)


def render(case: GoldenCase, name: str) -> str:
    """One case as a short Markdown block."""
    turns = " / ".join(f'"{t}"' for t in case.turns)
    lines = [
        f"**{case.case_id}** · {name} ({case.employee_id}) · `{case.request_type.value}` · "
        f"tags: {', '.join(case.tags) or '-'}",
        f"- Says: {turns}",
        f"- Expected: **{case.expected_outcome.value}**, card `{case.expected_card.value}`, "
        f"clauses {list(case.expected_clauses) or '[]'}",
    ]
    request = case.structured_request
    if request is not None and request.justification:
        lines.append(f'- Justification field: "{request.justification}"')
    if case.expected_escalation_reasons:
        reasons = ", ".join(r.value for r in case.expected_escalation_reasons)
        lines.append(f"- Escalation reasons: {reasons}")
    if case.expected_line_outcomes:
        lines.append(f"- Per line: {', '.join(o.value for o in case.expected_line_outcomes)}")
    if case.expected_next_steps:
        lines.append(f"- Next steps: {list(case.expected_next_steps)}")
    if case.fixture_note:
        lines.append(f"- Fixture: {case.fixture_note}")
    lines.append(f"- Why: {case.rationale}")
    return "\n".join(lines)


def main() -> None:
    """Print the sample."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=25)
    size = parser.parse_args().size
    data = load_dataset(ROOT / "data" / "seed")
    cases = build_golden_set(data, load_entitlements(ROOT / "policy" / "entitlements.yaml"))
    for case in pick(cases, size):
        print(render(case, data.employee(case.employee_id).name), end="\n\n")


if __name__ == "__main__":
    main()
