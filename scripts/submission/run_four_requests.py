"""Run the brief's four demo requests, a private hand-off and a sign-off, through the service.

Usage::

    uv run python scripts/submission/run_four_requests.py                 # plan and estimate
    uv run python scripts/submission/run_four_requests.py --offline       # free, no network
    uv run python scripts/submission/run_four_requests.py --confirm-paid  # Claude on Foundry

Each request goes the way the Request page sends it: intake reads the text, the employee
confirms the fields, then ``Service.submit`` runs the ReAct agent over MCP and the policy
gate decides. Then Dana, the reviewer, loads the queue and signs off Marcus's denial.

In one process: a fresh SQLite database (seeded, the clock pinned to the seed's
2026-11-27), the four tools served over streamable HTTP on a free 127.0.0.1 port with a
throwaway signing key, and the service built by ``factory.build_app_service``, exactly as
the app builds it. Ask policy isn't part of this run, so retrieval uses the offline models
in both modes.

Every case's form, confirmation, outcome, steps (Thought, Action, Observation, the
critic's verdicts and the gate) and cost go to ``<out>/latest-<mode>.json`` and
``<out>/runs/<stamp>-<mode>/``, with that run's database. The exit code is 0 only when
every case reaches its expected outcome and the ledger verifies.

Without ``--offline`` or ``--confirm-paid`` nothing is written and no model is called: it
measures the prompts offline and prints the plan, the estimate and the ceiling.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import secrets
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from kestrel.app_config import load_app_config
from kestrel.config import Settings
from kestrel.domain.ledger import verify_chain
from kestrel.domain.models import Delivery
from kestrel.domain.requests import RequestStatus, Step
from kestrel.errors import ConfigurationError
from kestrel.factory import (
    build_app_service,
    build_equipment_functions,
    build_token_verifier,
    open_ledger,
)
from kestrel.logs import configure_logging
from kestrel.mcp_server.serving import serving_in_thread
from kestrel.model_registry import ModelRegistry
from kestrel.service import Confirmed, Form, Service

ROOT = Path(__file__).resolve().parents[2]
AS_OF = "2026-11-27"
REVIEWER = "KES-1004"  # Dana Whitfield, IT Support Lead
SIGN_OFF_NOTE = "Not due: the laptop is inside its 48-month refresh cycle and has no fault."
FOUNDRY = ("ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE")
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Case:
    """One request, what the employee confirms, and the outcome the brief expects."""

    key: str
    employee_id: str
    name: str
    text: str
    item_id: str | None
    description: str
    replacement: bool
    expected: RequestStatus
    expected_final: RequestStatus
    rule: str


CASES = (
    Case(
        "priya-monitor",
        "KES-1001",
        "Priya Raman",
        "I need a second monitor for the migration project.",
        "MON-27",
        "",
        False,
        RequestStatus.APPROVED,
        RequestStatus.APPROVED,
        "R6: within the bundle's monitor limit",
    ),
    Case(
        "marcus-laptop",
        "KES-1002",
        "Marcus Bell",
        "My laptop is slow, can I get a new one?",
        "LAP-14-STD",
        "",
        True,
        RequestStatus.AWAITING_SIGNOFF,
        RequestStatus.DENIED,
        "R11: refresh not due and no confirmed fault; the denial waits for sign-off",
    ),
    Case(
        "aisha-workstation",
        "KES-1003",
        "Aisha Karim",
        "I need a high-end GPU workstation for a new ML-based usability project.",
        "WKS-GPU",
        "",
        False,
        RequestStatus.ESCALATED,
        RequestStatus.ESCALATED,
        "R4 and R14: in the catalogue but not her design bundle, and $6,800 is over $2,500",
    ),
    Case(
        "hannah-monitor",
        "KES-1013",
        "Hannah Brooks",
        "Could I have a 27-inch monitor, please?",
        "MON-27",
        "",
        False,
        RequestStatus.ESCALATED,
        RequestStatus.ESCALATED,
        "R3: a role change is in progress on her HR record",
    ),
    Case(
        "lena-private",
        "KES-1006",
        "Lena Fischer",
        "I have a repetitive strain injury and need a vertical mouse.",
        None,
        "",
        False,
        RequestStatus.ESCALATED,
        RequestStatus.ESCALATED,
        "R1: a medical need goes to a person privately, with no model call",
    ),
)


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Run in the chosen mode; see the module docstring for the exit codes."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="the offline model; free")
    mode.add_argument("--confirm-paid", action="store_true", help="Claude on Foundry; costs money")
    parser.add_argument("--out", type=Path, default=ROOT / ".data" / "submission")
    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    _quiet_logs()
    if not (args.offline or args.confirm_paid):
        return _plan(env)
    name = "offline" if args.offline else "live"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = args.out / "runs" / f"{stamp}-{name}"
    try:
        result = run(name, run_dir, env)
    except ConfigurationError as exc:
        print(f"run_four_requests failed: {exc}", file=sys.stderr)
        return 1
    text = json.dumps(result, indent=2, default=str)
    (run_dir / "result.json").write_text(text, encoding="utf-8")
    (args.out / f"latest-{name}.json").write_text(text, encoding="utf-8")
    _print(result)
    print(f"\nwritten: {args.out / f'latest-{name}.json'} (and {run_dir})")
    return 0 if result["ok"] else 1


def run(mode: str, data_dir: Path, environ: Mapping[str, str]) -> dict[str, Any]:
    """Run every case in a fresh database under ``data_dir``; returns the evidence.

    Raises:
        ConfigurationError: If the configuration is incomplete (checked before any call).
    """
    env = _environment(mode, data_dir, environ)
    settings = Settings.from_env(env, ROOT)
    data_dir.mkdir(parents=True, exist_ok=True)
    functions = build_equipment_functions(settings)
    with serving_in_thread(functions, build_token_verifier(env)) as base_url:
        service = build_app_service(settings, environ=env, mcp_url=f"{base_url}/mcp")
        cases = [_submit(service, case) for case in CASES]
        queue = service.review_queue(REVIEWER)
        marcus = next(c for c in cases if c["key"] == "marcus-laptop")
        service.review(REVIEWER, marcus["request_number"], "deny", SIGN_OFF_NOTE)
        marcus["review"] = {"reviewer": REVIEWER, "action": "deny", "note": SIGN_OFF_NOTE}
        for found, case in zip(cases, CASES, strict=True):
            (mine,) = [
                v
                for v in service.my_requests(case.employee_id)
                if v.request_number == found["request_number"]
            ]
            found["final_status"] = mine.status.value
            found["final_text"] = mine.text
            found["ok"] = (
                found["status"] == case.expected.value
                and found["final_status"] == case.expected_final.value
            )
    entries = open_ledger(settings.database_path).entries()
    broken = verify_chain(entries)
    models = ModelRegistry.from_yaml(settings.models_config)
    return {
        "mode": mode,
        "ran_at": datetime.now(UTC).isoformat(),
        "as_of": AS_OF,
        "models": {
            role: models.resolve(role).model.deployment for role in ("intake", "decider", "critic")
        },
        "cases": cases,
        "review_queue": [_queued(item) for item in queue],
        "ledger": {"entries": len(entries), "verified": not broken},
        "total_cost_usd": round(sum(c["cost_usd"] for c in cases), 6),
        "ok": all(c["ok"] for c in cases) and not broken,
    }


def _submit(service: Service, case: Case) -> dict[str, Any]:
    before = service.usage.cost_since(EPOCH)
    form = service.read_request(case.employee_id, case.text)
    confirmed = _confirm(case, form)
    view = service.submit(case.employee_id, form.draft_id, confirmed)
    return {
        "key": case.key,
        "employee_id": case.employee_id,
        "name": case.name,
        "text": case.text,
        "rule": case.rule,
        "expected": case.expected.value,
        "expected_final": case.expected_final.value,
        "form": _form(form),
        "confirmed": asdict(confirmed),
        "request_number": view.request_number,
        "status": view.status.value,
        "label": view.label,
        "reply": view.text,
        "clauses": list(view.clauses),
        "steps": [_step(s) for s in view.steps],
        "cost_usd": round(service.usage.cost_since(EPOCH) - before, 6),
    }


def _confirm(case: Case, form: Form) -> Confirmed:
    """What the employee submits: the case's item, with intake's delivery and reason.

    The employee corrects what intake misread, as they would on the Request page; the JSON
    keeps intake's form beside the confirmation, so a misreading shows.
    """
    return Confirmed(
        item_id=case.item_id,
        description=case.description,
        quantity=1,
        replacement=case.replacement,
        delivery=form.delivery or Delivery.OFFICE,
        reason=form.reason,
    )


def _form(form: Form) -> dict[str, Any]:
    found = asdict(form)
    found.pop("draft_id")
    return found


def _step(step: Step) -> dict[str, Any]:
    return {**asdict(step), "arguments": dict(step.arguments)}


def _queued(item: Any) -> dict[str, Any]:
    return {
        "request_number": item.request_number,
        "name": item.name,
        "label": item.label,
        "private": item.private,
        "summary": item.summary,
        "why": item.why,
        "steps": [_step(s) for s in item.steps],
    }


def _environment(mode: str, data_dir: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """This run's settings: its own database, the demo clock and a throwaway signing key."""
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    env = {
        "KESTREL_DATA_DIR": str(data_dir),
        "KESTREL_AS_OF": AS_OF,
        "KESTREL_LLM_PROVIDER": "fake" if mode == "offline" else "foundry",
        "KESTREL_RETRIEVAL_MODELS": "fake",
        "KESTREL_VECTOR_STORE": "memory",
        "KESTREL_MCP_SIGNING_KEY": key,
    }
    if mode == "live":
        dotenv = Path(environ.get("KESTREL_DOTENV") or ROOT / ".env")
        values = {k: v for k, v in dotenv_values(dotenv).items() if v}
        env.update({name: (environ.get(name) or values.get(name) or "") for name in FOUNDRY})
    return env


def _plan(environ: Mapping[str, str]) -> int:
    """Measure the prompts offline (free), then print the plan and the cost bounds."""
    with tempfile.TemporaryDirectory() as tmp:
        measured = run("offline", Path(tmp) / "data", environ)
    app = load_app_config(ROOT / "config" / "app.yaml")
    agent_cases = [c for c in CASES if c.key != "lena-private"]
    ceiling = len(agent_cases) * app.run_cost_ceiling_usd + measured["total_cost_usd"]
    print("Plan: these requests, then Dana signs off Marcus's denial.\n")
    for case in CASES:
        print(f"  {case.name:<14} {case.text}")
        print(f"  {'':<14} expect {case.expected_final.value}: {case.rule}")
    print(f"\nPrompt cost measured offline: ${measured['total_cost_usd']:.4f}.")
    print("Live adds the model's real replies and thinking, and may take more turns.")
    print(
        f"Hard ceiling: about ${ceiling:.2f} ({len(agent_cases)} runs, each stopped at the "
        f"${app.run_cost_ceiling_usd:.2f} run cost ceiling, plus intake)."
    )
    print("Nothing was sent. Run with --offline (free) or --confirm-paid (Claude on Foundry).")
    return 2


def _print(result: dict[str, Any]) -> None:
    print(f"mode: {result['mode']}; models: {result['models']}")
    for case in result["cases"]:
        mark = "ok" if case["ok"] else "UNEXPECTED"
        print(f"\n{case['name']} ({case['request_number']}): {case['text']}")
        status = case["status"]
        if case["final_status"] != status:
            status = f"{status}, then {case['final_status']} after review"
        print(f"  {status} [{mark}]; expected {case['expected_final']} ({case['rule']})")
        for step in case["steps"]:
            who = " (called by code)" if step["by"] == "code" else ""
            if step["thought"]:
                print(f"    Thought: {step['thought']}")
            print(f"    {step['kind'].title()}: {step['action']}{who}")
            if step["observation"]:
                print(f"      -> {_short(step['observation'])}")
        print(f"  cost: ${case['cost_usd']:.4f}")
    ledger = result["ledger"]
    print(f"\nledger: {ledger['entries']} entries, verified {ledger['verified']}")
    print(f"total cost: ${result['total_cost_usd']:.4f}; all as expected: {result['ok']}")


def _quiet_logs() -> None:
    """Only this script's report on stdout: warnings and errors still reach stderr as JSON."""
    configure_logging("WARNING")
    for name in ("httpx", "httpx2", "mcp", "uvicorn"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _short(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


if __name__ == "__main__":
    sys.exit(main())
