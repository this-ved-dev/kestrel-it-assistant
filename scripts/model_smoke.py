"""Smoke and caching check for one role's model, through the real registry and adapter.

Usage::

    uv run python scripts/model_smoke.py --role router                  # describe, exit 2
    uv run python scripts/model_smoke.py --role router --confirm-paid   # two paid calls

It makes two identical calls with a system prompt longer than the model's cache minimum
(``cache_min_tokens`` in ``config/models.yaml``) and a small structured-output schema.
The first call should write the cache and the second should read it. It checks the
deployment name, that the request is accepted with this model's settings (no ``effort``
on Haiku 4.5), that structured output parses, and that caching works. Both calls are
traced to Phoenix (project ``kestrel-local``). Without ``--confirm-paid`` nothing is sent.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

from kestrel.config import Settings
from kestrel.domain.cost import cost_usd
from kestrel.domain.prompts import PromptTemplate, build_prompt
from kestrel.errors import ConfigurationError
from kestrel.factory import build_model_provider
from kestrel.orchestration.model_registry import ModelRegistry
from kestrel.telemetry.setup import (
    build_tracer_provider,
    correlate,
    phoenix_is_reachable,
    phoenix_trace_url,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = {
    "type": "object",
    "properties": {"status": {"type": "string", "enum": ["ready"]}},
    "required": ["status"],
    "additionalProperties": False,
}
RULE = (
    "Rule {n}: Equipment requests are checked against the employee's role bundle, the items "
    "they already hold, the refresh cycle and the cost tier before any decision; anything "
    "ambiguous is escalated to a human reviewer with a case summary."
)


def cached_template(min_tokens: int) -> PromptTemplate:
    """A stable system prompt about 1.5x the cache minimum (4 characters per token)."""
    lines = ['Reply with JSON {"status": "ready"} and nothing else.', ""]
    n = 0
    while len("\n".join(lines)) / 4 < min_tokens * 1.5:
        n += 1
        lines.append(RULE.format(n=n))
    return PromptTemplate("smoke.v1", "\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    """Describe the calls, then make them only with ``--confirm-paid``."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--role", required=True)
    parser.add_argument("--confirm-paid", action="store_true")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")
    settings = Settings.from_env(os.environ, ROOT)
    try:
        role = ModelRegistry.from_yaml(settings.models_config).resolve(args.role)
    except (KeyError, ConfigurationError) as exc:
        print(f"model smoke failed: {exc}", file=sys.stderr)
        return 1
    call, model = role.call, role.model
    template = cached_template(model.cache_min_tokens)
    prompt = build_prompt(
        role=args.role,
        template=template,
        request_context="Smoke check.",
        employee_text="Are you there?",
        output_schema=dict(SCHEMA),
    )
    prefix = math.ceil(len(template.text) / 4)
    write = prefix * model.prices.cache_write + 50 * model.prices.input + 20 * model.prices.output
    read = prefix * model.prices.cache_read + 50 * model.prices.input + 20 * model.prices.output
    effort = call.effort or "not sent (the model doesn't accept it)"
    print(f"Role {args.role}: model {model.name}, deployment {call.deployment}")
    print(f"effort: {effort}; max_tokens {call.max_tokens}; cache minimum {model.cache_min_tokens}")
    if role.fallback_used:
        print(f"note: {role.configured_model} isn't provisioned; using fallback {model.name}")
    print(f"Cached prefix: ~{prefix} tokens (estimated at 4 characters per token)")
    print(f"Estimated cost: ${(write + read) / 1e6:.4f} for 2 calls at list price")
    if not args.confirm_paid:
        print("No calls made. Rerun with --confirm-paid to send them.")
        return 2
    return _send(settings, prompt, call, model, args.role)


def _send(settings, prompt, call, model, role_name) -> int:  # type: ignore[no-untyped-def]
    phoenix = settings.phoenix_url
    tracer_provider = None
    if phoenix_is_reachable(phoenix):
        tracer_provider = build_tracer_provider(
            project_name="kestrel-local", environment="local", endpoint=f"{phoenix}/v1/traces"
        )
        from openinference.instrumentation.anthropic import AnthropicInstrumentor

        AnthropicInstrumentor().instrument(tracer_provider=tracer_provider)
    else:
        print(f"warning: Phoenix is not reachable at {phoenix}; calls not traced")
    provider = build_model_provider(replace(settings, llm_provider="foundry"), os.environ)
    results = []
    tracer = tracer_provider.get_tracer(__name__) if tracer_provider else None
    with correlate(conversation_id=f"smoke-{role_name}"):
        for attempt in (1, 2):
            if tracer is None:
                result = provider.complete(prompt, call)
            else:
                with tracer.start_as_current_span(f"smoke.{role_name}.{attempt}") as span:
                    result = provider.complete(prompt, call)
                    trace_id = span.get_span_context().trace_id
            results.append(result)
            print(
                f"call {attempt}: model={result.model} in={result.input_tokens} "
                f"out={result.output_tokens} cache_write={result.cache_write_tokens} "
                f"cache_read={result.cache_read_tokens} text={result.text.strip()!r}"
            )
    if tracer_provider is not None:
        print("trace:", phoenix_trace_url(trace_id, base_url=phoenix))
        tracer_provider.force_flush(10_000)
        tracer_provider.shutdown()
    total = sum(cost_usd(r, model.prices) for r in results)
    parsed = all(json.loads(r.text) == {"status": "ready"} for r in results)
    cached = results[1].cache_read_tokens > 0
    print(f"total cost: ${total:.4f} at list price")
    print("structured output:", "OK" if parsed else "NOT AS EXPECTED")
    print("prompt caching:", "WORKS (second call read from cache)" if cached else "NOT OBSERVED")
    return 0 if parsed and cached else 1


if __name__ == "__main__":
    sys.exit(main())
