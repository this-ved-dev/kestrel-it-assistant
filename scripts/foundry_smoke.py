"""M0 check: one Foundry call, then two identical calls to prove prompt caching works.

Costs about $0.02 at Sonnet 5.5 list prices. Every call is traced to the local Phoenix
(OpenInference Anthropic instrumentation plus a parent span), so the LLM spans and their
cache token counts can be checked in the UI.

Usage:
    uv run python scripts/foundry_smoke.py
"""

from __future__ import annotations

import os
import sys

from anthropic import AnthropicFoundry
from dotenv import load_dotenv
from openinference.instrumentation.anthropic import AnthropicInstrumentor

from kestrel.adapters.foundry.claude import ClaudeFoundryModel
from kestrel.telemetry.setup import (
    build_tracer_provider,
    correlate,
    phoenix_is_reachable,
    phoenix_trace_url,
)

# Sonnet 5.5 list prices per million tokens; M2 moves these into config/models.yaml.
PRICE = {"input": 2.0, "output": 10.0, "cache_write": 2.5, "cache_read": 0.10}

# A stable system prompt well above the 512-token cache minimum. Its text never changes
# between the two caching calls, so the second must read it from the cache.
CACHED_SYSTEM = "You are the Kestrel IT equipment assistant. Answer in one short sentence.\n\n" + (
    "\n".join(
        f"Rule {n}: Equipment requests are checked against the employee's role bundle, the "
        f"items they already hold, the refresh cycle and the cost tier before any decision; "
        f"anything ambiguous is escalated to a human reviewer with a case summary."
        for n in range(1, 41)
    )
)


def cost(result) -> float:
    """USD cost of one call from its token counts."""
    return (
        result.input_tokens * PRICE["input"]
        + result.output_tokens * PRICE["output"]
        + result.cache_write_tokens * PRICE["cache_write"]
        + result.cache_read_tokens * PRICE["cache_read"]
    ) / 1_000_000


def main() -> int:
    load_dotenv()
    phoenix = os.environ.get("KESTREL_PHOENIX_URL", "http://127.0.0.1:6006")
    if not phoenix_is_reachable(phoenix):
        print(f"warning: Phoenix is not reachable at {phoenix}; spans will be dropped")
    provider = build_tracer_provider(
        project_name="kestrel-local", environment="local", endpoint=f"{phoenix}/v1/traces"
    )
    AnthropicInstrumentor().instrument(tracer_provider=provider)
    tracer = provider.get_tracer("kestrel.scripts.foundry_smoke")

    client = AnthropicFoundry(
        api_key=os.environ["ANTHROPIC_FOUNDRY_API_KEY"],
        resource=os.environ["ANTHROPIC_FOUNDRY_RESOURCE"],
        timeout=60,
        max_retries=2,
    )
    model = ClaudeFoundryModel(client, model="claude-sonnet-5-5", effort="low", max_tokens=1024)

    total = 0.0
    with (
        correlate(conversation_id="m0-smoke"),
        tracer.start_as_current_span("m0.foundry_smoke") as root,
    ):
        trace_id = root.get_span_context().trace_id
        smoke = model.complete("Reply with the single word: ready.", "Are you there?")
        total += cost(smoke)
        print(f"smoke: {smoke.text.strip()!r} in={smoke.input_tokens} out={smoke.output_tokens}")

        results = []
        for attempt in (1, 2):
            result = model.complete(CACHED_SYSTEM, "How are requests decided?", cache_system=True)
            total += cost(result)
            results.append(result)
            print(
                f"cache call {attempt}: in={result.input_tokens} out={result.output_tokens} "
                f"cache_write={result.cache_write_tokens} cache_read={result.cache_read_tokens}"
            )

    print(f"total cost: ${total:.4f}")
    print("trace:", phoenix_trace_url(trace_id, base_url=phoenix))
    provider.force_flush(10_000)
    provider.shutdown()

    cached = results[1].cache_read_tokens > 0
    print("prompt caching:", "WORKS (second call read from cache)" if cached else "NOT OBSERVED")
    return 0 if cached else 1


if __name__ == "__main__":
    sys.exit(main())
