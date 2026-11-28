# 0014. Haiku 4.5 for the router and extractor, with per-model effort support

- **Status:** Accepted;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M2 (follow-up). Amends ADR 0007.

## Context

ADR 0007 put the router and extractor on Haiku 5.5, as a placeholder that falls back to
Sonnet 5.5. On 2026-11-27 the owner provisioned **Haiku 4.5** on Foundry instead.

Haiku 4.5 differs from the 5.x models in ways that matter here. From the Claude API
reference in the claude-api skill, and the pricing page read on 2026-11-27:

- **It rejects `output_config.effort`** ("`effort` errors on Claude Haiku 4.5"). Our
  adapter sent `effort` on every call, per the Sonnet 5.5 rules, so every Haiku 4.5 call
  would have failed.
- It thinks only when asked. We send no `thinking`, so it doesn't think.
- **Structured outputs and strict tools are supported.**
- **Its minimum cacheable prefix is 4,096 tokens**, against 512 on Sonnet 5.5 and Haiku
  5.5. A shorter prefix silently doesn't cache.
- **Prices** (per million tokens): $1 input, $5 output, $1.25 cache write (5-minute),
  $0.10 cache read. That is half of Sonnet 5.5 ($2 / $10), and 10× Haiku 5.5 ($0.10 /
  $0.50). Foundry bills the same standard rates, in CCUs.

## Decision

- **`config/models.yaml` gains `haiku45`:**
  - deployment `claude-haiku-4-5`, `provisioned: true`
  - `supports_effort: false`, `cache_min_tokens: 4096`
  - the prices above
- **Router and extractor use `haiku45`,** with Sonnet as the fallback.
- **The Haiku 5.5 entry stays** as an unprovisioned placeholder. It's still the cheaper
  option if the owner provisions it later.
- **Two new per-model settings in the registry:**
  - `supports_effort` (default true). A model without it gets `CallSettings.effort = None`,
    whatever the role says. A role that falls back to Sonnet keeps its effort.
  - `cache_min_tokens` (default 512). Prompt layouts and checks use it, so a router prompt
    for Haiku 4.5 must pass 4,096 tokens in its stable prefix to be cached.
- **The adapter sends `output_config.effort` only when effort is set,** and leaves
  `output_config` out entirely when there is neither effort nor a schema. The other Sonnet
  5.5 rules still apply to every model: no `thinking`, `temperature` or `top_p`, no
  prefill, no forced `tool_choice`, and only `text` blocks read.
- **`scripts/model_smoke.py --role <role>`** checks any role's model through the real
  registry and adapter: two identical calls with a stable prefix above that model's cache
  minimum, and a small schema. It prints the calls and an estimate, and sends them only
  with `--confirm-paid`. The calls are traced to Phoenix.

## Verified (2026-11-27)

`model_smoke.py --role router --confirm-paid` cost $0.0072:

| Call | Model reported | Input | Output | Cache write | Cache read | Text |
|---|---|---|---|---|---|---|
| 1 | `claude-haiku-4-5-20251001` | 27 | 9 | 5,210 | 0 | `{"status": "ready"}` |
| 2 | `claude-haiku-4-5-20251001` | 27 | 9 | 0 | 5,210 | `{"status": "ready"}` |

This confirms:

- the deployment name
- that the request is accepted without `effort`
- that structured output parses
- that prompt caching works on Foundry for Haiku 4.5

The real prefix was 5,210 tokens; the 4-characters-per-token estimate said ~6,182.

**Not verified by us:** that sending `effort` to Haiku 4.5 fails on Foundry. That comes
from the documentation; we didn't spend a call to prove it.

## Alternatives considered

- **Wait for Haiku 5.5.** Rejected: the owner provisioned Haiku 4.5. The entry stays, so
  switching later is a one-line config change.
- **Strip `effort` per model name inside the adapter.** Rejected: the model's capabilities
  belong in the config, next to its deployment and prices. The adapter only follows
  `CallSettings`.
- **Keep the router on Sonnet.** Rejected for now. M7 measures the router candidates:
  Haiku 4.5, MiniLM kNN and Kev-0.8B.

## Consequences

- The router and extractor cost half as much per token as on Sonnet, not the 20× saving
  ADR 0007 expected from Haiku 5.5. The M7 cost figures use Haiku 4.5's prices.
- The router and extractor prompts (built in M4) must keep a stable prefix above 4,096
  tokens, or they won't cache on Haiku 4.5. Few-shot examples can fill it.
- Haiku 4.5's tokenizer differs from the 5.x models, so token counts aren't comparable
  across models (from the claude-api skill).
