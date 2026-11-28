"""Run the six reference conversations live against Foundry, under a hard spend cap.

Usage::

    uv run python scripts/demo_check.py                       # free: the plan and estimate
    uv run python scripts/demo_check.py --confirm-paid        # paid, about $0.10; cap $0.50
    uv run python scripts/demo_check.py --only 1 3 --confirm-paid

The client demo (ADR 0035) runs these conversations live, so this is the check to run
before it. Each one goes through the real Conversation API, conversation and decision
graphs, MCP server, policy gate and worker, as ``make up`` runs them. The models are the
real ones from ``config/models.yaml``, and retrieval uses the real local models. Records
and the vector store are in memory, so ``.data/`` is left alone.

1. Reference 1, Marcus: a policy question gets a cited answer.
2. Reference 2, Priya: a second monitor is approved.
3. Reference 3, Marcus: a slow laptop waits for sign-off, and Dana signs off a denial.
4. Reference 4, Aisha: a GPU workstation is escalated by ReAct with reflection.
5. Reference 5, Priya: "I need better equipment" gets a clarifying question.
6. Reference 6, Lena: a medical need goes to a private hand-off, with no model call.

Each conversation signs in as one of the five demo personas the app's picker offers
(ADR 0036). Reference 5's golden case was written for Raj, who isn't one, so it runs as
Priya; the golden case itself is frozen and unchanged.

Each card is compared with the reference's golden case (``eval/golden/dev.jsonl``):
the card type, and the golden clauses being among the card's. Spans go to Phoenix
project ``kestrel-demo-check`` if Phoenix is up. Without ``--confirm-paid`` nothing is
sent. The cap refuses any call whose worst case (the full output allowance) would cross
``--budget``. A budget over $10 needs the owner's OK (CLAUDE.md), so it's refused here.
The Foundry key is read from ``.env`` by the factory only.
"""

from __future__ import annotations

import argparse
import logging
import math
import os
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # the API harness lives with the tests

from dotenv import load_dotenv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from opentelemetry import trace  # noqa: E402

from kestrel.config import Settings  # noqa: E402
from kestrel.domain.cost import Prices, cost_usd  # noqa: E402
from kestrel.domain.llm import (  # noqa: E402
    CallSettings,
    LLMRefusalError,
    LLMResult,
    LLMTruncatedError,
)
from kestrel.domain.prompts import Prompt  # noqa: E402
from kestrel.factory import (  # noqa: E402
    build_client_token_issuer,
    build_container,
    build_service,
    build_tool_deps,
    open_checkpointer,
)
from kestrel.mcp_server.demo import seed_demo  # noqa: E402
from kestrel.ports.models import ModelProvider  # noqa: E402
from kestrel.telemetry.setup import build_tracer_provider, phoenix_is_reachable  # noqa: E402
from tests.api.conftest import Api  # noqa: E402
from tests.api.test_reference_conversations import golden  # noqa: E402
from tests.live_mcp import ENVIRON, serving  # noqa: E402

MAX_BUDGET_USD = 10.0
PROJECT = "kestrel-demo-check"
REVIEWER = "KES-1004"  # Dana, the seeded IT Equipment Review lead
CHARS_PER_TOKEN_FLOOR = 2  # real prompts measured 2.3-2.7 characters per token (ADR 0031)
# Rough expected cost per reference at list price, from the 2026-11-28 recordings
# (by request type; unverified per reference). The cap, not this, bounds the spend.
ESTIMATE_USD = {1: 0.02, 2: 0.005, 3: 0.005, 4: 0.06, 5: 0.01, 6: 0.0}
TITLES = {
    1: "Marcus asks how often laptops are refreshed",
    2: "Priya asks for a second monitor",
    3: "Marcus's slow laptop, then Dana's sign-off",
    4: "Aisha asks for a GPU workstation",
    5: 'Priya says "I need better equipment"',
    6: "Lena's medical need, handed off privately",
}
# References whose golden employee isn't a demo persona run as one (ADR 0036).
EMPLOYEE_FOR = {5: "KES-1001"}  # Priya, instead of Raj (KES-1007)


def employee_for(reference: int) -> str:
    """Who the reference signs in as: its golden employee, or the persona standing in."""
    return EMPLOYEE_FOR.get(reference, str(golden(reference)["employee_id"]))


class BudgetExceededError(RuntimeError):
    """A call was refused because its worst case would cross the budget.

    Not an ``LLMError``, so no pipeline turns it into an escalation.
    """


@dataclass
class Meter:
    """Sends a call only while its worst case fits the budget, and adds up what it cost."""

    inner: ModelProvider
    prices: Callable[[str], Prices]
    budget_usd: float
    spent_usd: float = 0.0
    calls: int = 0

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Send the call if its worst case fits, and count what it cost."""
        prices = self.prices(prompt.role)
        tokens = math.ceil(len(prompt.canonical()) / CHARS_PER_TOKEN_FLOOR)
        worst = (
            tokens * max(prices.input, prices.cache_write) + call.max_tokens * prices.output
        ) / 1_000_000
        if self.spent_usd + worst > self.budget_usd:
            raise BudgetExceededError(
                f"a {prompt.role} call could cost up to ${worst:.4f}; "
                f"${self.spent_usd:.4f} of ${self.budget_usd:.2f} is spent"
            )
        self.calls += 1
        try:
            result = self.inner.complete(prompt, call)
        except (LLMRefusalError, LLMTruncatedError):
            self.spent_usd += worst  # billed, but no usage comes back
            raise
        self.spent_usd += cost_usd(result, prices)
        return result


@dataclass(frozen=True)
class Outcome:
    """What one reference conversation ended on, against its golden case."""

    reference: int
    expected: str
    got: str
    clauses_ok: bool
    note: str = ""

    @property
    def passed(self) -> bool:
        """The golden card type, with the golden clauses among the card's."""
        return self.got == self.expected and self.clauses_ok


def converse(api: Api, reference: int) -> Outcome:
    """Run one reference conversation through the API, as the employee and Dana would."""
    case = golden(reference)
    conversation = api.start(employee_for(reference))
    card: dict[str, Any] = {}
    for i, text in enumerate(case["turns"]):
        card = api.turn(conversation, text, turn_id=f"demo-{reference}-{i}")
    expected = case["expected_card"]
    if card["type"] == "confirm_request":
        body: dict[str, Any] = {}
        if not card["data"].get("delivery"):  # the employee picks it on the card
            body["delivery"] = case["structured_request"]["delivery"]
        number = str(api.submit(conversation, **body)["request_number"])
        api.work()
        card = api.request(conversation, number)
        if reference == 3 and card["type"] == "awaiting_signoff":
            dana = api.reviewer(REVIEWER)
            reviewed = api.review(dana, number, "sign_off", "Refresh not due; no fault on record.")
            if reviewed.status_code != 200:
                return Outcome(reference, "denied", "sign-off refused", False, reviewed.text)
            card, expected = api.request(conversation, number), "denied"
    clauses_ok = set(case["expected_clauses"]) <= set(card.get("clauses") or [])
    note = (
        "" if clauses_ok else f"clauses {card.get('clauses')} (golden {case['expected_clauses']})"
    )
    return Outcome(reference, expected, card["type"], clauses_ok, note)


def run(references: list[int], budget: float) -> tuple[list[Outcome], Meter]:
    """Build a fresh live stack in a temporary directory and run each reference on it."""
    load_dotenv(ROOT / ".env")
    with tempfile.TemporaryDirectory() as tmp:
        env = {
            **os.environ,
            "KESTREL_DATA_DIR": tmp,
            "KESTREL_ENV": "eval",
            "KESTREL_LLM_PROVIDER": "foundry",
            "KESTREL_RECORDS": "memory",
            "KESTREL_VECTOR_STORE": "memory",
            "KESTREL_RETRIEVAL_MODELS": "local",
            "KESTREL_AS_OF": "2026-11-27",
            **ENVIRON,  # a throwaway MCP signing key: tokens never leave this process
        }
        settings = Settings.from_env(env, ROOT)
        if phoenix_is_reachable(settings.phoenix_url):
            trace.set_tracer_provider(
                build_tracer_provider(
                    project_name=PROJECT,
                    environment="eval",
                    endpoint=f"{settings.phoenix_url}/v1/traces",
                )
            )
        else:
            print(f"warning: Phoenix is not reachable at {settings.phoenix_url}; no traces")
        with build_container(settings, environ=env) as container:
            meter = Meter(
                container.model_provider,
                lambda role: container.models.resolve(role).model.prices,
                budget,
            )
            container.model_provider = meter
            demo = seed_demo(container.conversations, container.ticketing)
            with (
                serving(container, build_tool_deps(container), demo) as mcp,
                open_checkpointer(settings) as checkpointer,
            ):
                service = build_service(
                    container, mcp_url=mcp.url, environ=ENVIRON, checkpointer=checkpointer
                )
                token = build_client_token_issuer(ENVIRON)(client_id="kestrel-ui")
                outcomes = []
                with TestClient(service.app) as client:
                    api = Api(client, mcp, meter, service, token, checkpointer)
                    for reference in references:
                        try:
                            outcomes.append(converse(api, reference))
                        except BudgetExceededError as exc:
                            outcomes.append(
                                Outcome(reference, "-", "stopped by the cap", False, str(exc))
                            )
                            break
                        except AssertionError as exc:  # the API refused a step
                            first = str(exc).splitlines()[0][:160]
                            outcomes.append(Outcome(reference, "-", "API error", False, first))
                return outcomes, meter


def main(argv: list[str] | None = None) -> int:
    """Estimate, and run only with ``--confirm-paid``. Exit 0 only if every reference passed."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--only", nargs="+", type=int, metavar="N", help="references 1-6")
    parser.add_argument("--budget", type=float, default=0.5, help="USD cap (default 0.50)")
    parser.add_argument("--confirm-paid", action="store_true")
    args = parser.parse_args(argv)
    if not 0 < args.budget <= MAX_BUDGET_USD:
        print(f"--budget must be over $0 and at most ${MAX_BUDGET_USD:.0f}", file=sys.stderr)
        return 1
    references = sorted(set(args.only or TITLES))
    unknown = [r for r in references if r not in TITLES]
    if unknown:
        print(f"not a reference conversation: {unknown} (use 1-6)", file=sys.stderr)
        return 1

    print("Reference conversations, live (ADR 0035):")
    for reference in references:
        case = golden(reference)
        print(
            f"  {reference}. {TITLES[reference]} ({case['case_id']}, as "
            f"{employee_for(reference)}): expect "
            f"{case['expected_card']}, about ${ESTIMATE_USD[reference]:.3f}"
        )
    expected = sum(ESTIMATE_USD[r] for r in references)
    print(f"Estimated cost: about ${expected:.2f} at list price (rough; see ESTIMATE_USD)")
    print(f"Spend cap: ${args.budget:.2f}, enforced before every call")
    if not args.confirm_paid:
        print("No calls made. Rerun with --confirm-paid to send them.")
        return 2

    logging.disable(logging.WARNING)
    outcomes, meter = run(references, args.budget)
    for o in outcomes:
        mark = "PASS" if o.passed else "FAIL"
        extra = f"; {o.note}" if o.note else ""
        print(f"  {mark} {o.reference}. got {o.got} (want {o.expected}){extra}")
    print(
        f"Spent: ${meter.spent_usd:.4f} of ${args.budget:.2f} in {meter.calls} calls (from usage)"
    )
    passed = sum(o.passed for o in outcomes)
    print(f"{passed} of {len(references)} reference conversations passed")
    return 0 if passed == len(references) else 1


if __name__ == "__main__":
    sys.exit(main())
