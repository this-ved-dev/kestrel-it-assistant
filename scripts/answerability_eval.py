"""Run the answerability set and report wrong answers and wrong refusals (ADR 0012).

Usage::

    uv run python scripts/answerability_eval.py                       # offline, eager fake
    uv run python scripts/answerability_eval.py --fake-mode fabricating
    uv run python scripts/answerability_eval.py --provider foundry    # estimate only, exit 2
    uv run python scripts/answerability_eval.py --provider foundry --confirm-paid

Offline is the default and free. ``--provider foundry`` first retrieves every question
with the fake model, builds the prompts the paid run would send, prints a cost estimate and
stops (exit 2) unless ``--confirm-paid`` is given. A run whose high estimate is over
``--max-usd`` (default $10) is refused even with ``--confirm-paid``.

Results go to ``.data/eval/answerability-<provider>-<UTC time>.json`` unless ``--out`` is
given. Retrieval uses the real models unless ``KESTREL_RETRIEVAL_MODELS=fake``.

Every run is traced to Phoenix (project ``kestrel-eval``): one trace per question, and the
run as one session whose ID is the run ID. With Foundry, the LLM calls are traced too, with
their token counts. If Phoenix isn't reachable the run continues untraced, with a warning.
``--no-trace`` turns tracing off.

``KESTREL_AS_OF`` must be set to the dataset's as_of date (2026-11-27), or the run fails
before anything is retrieved or estimated (ADR 0013).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from opentelemetry import trace

from kestrel.config import Settings
from kestrel.data.dataset import load_dataset
from kestrel.errors import ConfigurationError
from kestrel.evaluation.answerability import (
    Question,
    Row,
    eager_responder,
    estimate_cost,
    fabricating_responder,
    load_questions,
    run,
    summarise,
)
from kestrel.evaluation.clock import require_pinned_clock
from kestrel.factory import build_container
from kestrel.retrieval.generation import evidence_prompt
from kestrel.telemetry.setup import (
    build_tracer_provider,
    phoenix_is_reachable,
    phoenix_trace_url,
)

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = ROOT / "eval" / "answerability" / "questions.yaml"
RESPONDERS = {"eager": eager_responder, "fabricating": fabricating_responder}
PROJECT = "kestrel-eval"
OUTPUT_TOKENS = (150, 600)  # per call, low-high; unverified until a paid run measures it


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, run, print the report and save the result."""
    args = _parser().parse_args(argv)
    load_dotenv(ROOT / ".env")
    questions = load_questions(args.questions)[: args.limit]
    try:
        settings = replace(Settings.from_env(os.environ, ROOT), llm_provider="fake")
        require_pinned_clock(settings, load_dataset(settings.seed_dir).as_of)
        if args.provider == "foundry":
            status = _gate(settings, questions, args)
            if status is not None:
                return status
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"answerability-{args.provider}-{stamp}"
        provider = None if args.no_trace else _tracing(settings, args.provider)
        try:
            if args.provider == "foundry":
                with build_container(
                    replace(settings, llm_provider="foundry"), environ=os.environ
                ) as c:
                    rows = run(c.answerer, questions, run_id=run_id)
                    version = c.answerer.template.version
            else:
                responder = RESPONDERS[args.fake_mode]
                with build_container(settings, environ={}, fake_responder=responder) as c:
                    rows = run(c.answerer, questions, run_id=run_id)
                    version = c.answerer.template.version
        finally:
            if provider is not None:
                provider.force_flush(10_000)
                provider.shutdown()
    except (ConfigurationError, FileNotFoundError, ValueError) as exc:
        print(f"answerability eval failed: {exc}", file=sys.stderr)
        return 1
    summary = summarise(rows)
    _report(rows, summary, simulated=args.provider == "fake")
    phoenix = settings.phoenix_url if provider is not None else None
    if phoenix and rows and rows[0].trace_id:
        print(f"\nPhoenix: project {PROJECT}, session {run_id}")
        print(f"First trace: {phoenix_trace_url(rows[0].trace_id, base_url=phoenix)}")
    out = args.out or settings.data_dir / "eval" / f"{run_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {
        "provider": args.provider,
        "fake_mode": args.fake_mode if args.provider == "fake" else None,
        "template_version": version,
        "cost_is_simulated": args.provider == "fake",
        "questions_file": str(args.questions.relative_to(ROOT))
        if args.questions.is_relative_to(ROOT)
        else str(args.questions),
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "tracing": {"phoenix": phoenix, "project": PROJECT, "run_id": run_id},
        "summary": summary,
    }
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved {out}")
    return 0


def _tracing(settings: Settings, provider_name: str) -> Any:
    """Send this run's spans to Phoenix, or return None (with a warning) if it is down."""
    if not phoenix_is_reachable(settings.phoenix_url):
        print(f"warning: Phoenix is not reachable at {settings.phoenix_url}; run not traced")
        return None
    provider = build_tracer_provider(
        project_name=PROJECT, environment="eval", endpoint=f"{settings.phoenix_url}/v1/traces"
    )
    trace.set_tracer_provider(provider)
    if provider_name == "foundry":
        from openinference.instrumentation.anthropic import AnthropicInstrumentor

        AnthropicInstrumentor().instrument(tracer_provider=provider)
    return provider


def _gate(settings: Settings, questions: list[Question], args: argparse.Namespace) -> int | None:
    """Estimate the paid run offline; return an exit status unless it may go ahead."""
    with build_container(settings, environ={}, fake_responder=eager_responder) as c:
        prompts = []
        for q in questions:
            retrieval = c.retriever.retrieve(q.question, q.employee, q.profile)
            if retrieval.supported:
                prompts.append(evidence_prompt(q.question, retrieval.passages, c.answerer.template))
        prices = c.answerer.prices
        deployment = c.answerer.call.deployment
    estimate = estimate_cost(prompts, prices, output_tokens=OUTPUT_TOKENS)
    print(
        f"Estimated cost: ${estimate.low_usd:.2f}-${estimate.high_usd:.2f} "
        f"({estimate.calls} calls to {deployment} out of {len(questions)} questions; "
        f"~{estimate.input_tokens} input tokens, {OUTPUT_TOKENS[0]}-{OUTPUT_TOKENS[1]} output "
        "tokens per call; rough, unverified until measured)"
    )
    if estimate.high_usd > args.max_usd:
        print(f"Refused: the high estimate is over --max-usd {args.max_usd:.2f}.")
        return 2
    if not args.confirm_paid:
        print("No paid calls made. Rerun with --confirm-paid to run it on Foundry.")
        return 2
    return None


def _report(rows: list[Row], summary: dict[str, Any], *, simulated: bool) -> None:
    kind = "simulated by the fake model, nothing billed" if simulated else "at list price"
    print(
        f"Questions: {summary['total']}, model calls: {summary['model_calls']}, "
        f"cost ${summary['cost_usd']:.4f} ({kind})"
    )
    print("Verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(summary["verdicts"].items())))
    print("By category:")
    for category, counts in summary["by_category"].items():
        print(f"  {category}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for title, verdicts in (
        ("Leaks", {"leak"}),
        ("Wrong answers", {"wrong_answer"}),
        ("Wrong refusals", {"wrong_refusal"}),
        ("Misgrounded answers", {"misgrounded"}),
    ):
        hits = [r for r in rows if r.verdict in verdicts]
        print(f"\n{title} ({len(hits)}):")
        for r in hits:
            cited = ", ".join(c.section_code for c in r.outcome.answer.citations) or "-"
            why = r.outcome.refusal or f"cited {cited}"
            print(
                f"  {r.question.id} [{r.question.employee}, {r.question.profile}] "
                f"{r.question.question!r}: {why}"
            )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--provider", choices=("fake", "foundry"), default="fake")
    parser.add_argument("--fake-mode", choices=tuple(RESPONDERS), default="eager")
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--confirm-paid", action="store_true")
    parser.add_argument("--max-usd", type=float, default=10.0)
    parser.add_argument("--no-trace", action="store_true", help="don't send spans to Phoenix")
    return parser


if __name__ == "__main__":
    sys.exit(main())
