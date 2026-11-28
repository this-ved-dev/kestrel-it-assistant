# 0007. Use Sonnet 5.5 and Haiku 5.5 by role, with Haiku as a placeholder until provisioned

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M0 (the code lands in M2)
- **Amended by:** ADR 0014. The owner provisioned Haiku 4.5, not 5.5, and it now serves the
  router and extractor. Haiku 5.5 stays a placeholder.

## Context

The brief (sections 2, 4.5 and 11) asks for:

- the cheapest adequate model for each pipeline step
- a `ModelRegistry` that maps logical roles to deployments
- per-model pricing in configuration, not code

Only `claude-sonnet-5-5` is deployed on Foundry today. On 2026-11-27 the owner decided to
use both Sonnet 5.5 and Haiku 5.5, will provision Haiku 5.5 on Foundry themselves later,
and asked for placeholder code until then. Claude does not deploy models.

Prices below are from the Claude API reference (cached 2026-11-03); Foundry bills at
standard API rates:

| Model | Input | Output | Notes |
|---|---|---|---|
| Sonnet 5.5 | $2 | $10 | Cache read $0.10 |
| Haiku 5.5 | $0.10 | $0.50 | Prompts up to 100K tokens |

All prices are per million tokens. The Haiku cache prices in `config/models.yaml` apply the
reference's general multipliers (write 1.25×, read about 0.1×). **They are unverified for
Haiku**, and will be rechecked before the M7 report quotes them.

## Decision

`config/models.yaml` defines both models and maps each role to one:

| Role | Model | Effort |
|---|---|---|
| `router` | Haiku | `low` |
| `extractor` | Haiku | `low` |
| `conversation` | Sonnet | `low` |
| `decider` | Sonnet | `medium` |
| `critic` | Sonnet | `medium` |
| `explainer` | Sonnet | `low` |

M7 compares Haiku against Sonnet for `critic` and `explainer` by changing only the config.

**Placeholder until Haiku is provisioned.**

- The Haiku entry has `provisioned: false`.
- The registry (M2, test-first) resolves any role whose model is not provisioned to that
  role's `fallback` model (Sonnet), at that role's settings.
- Every LLM span records the fallback as `kestrel.model_role`, `kestrel.model_requested`
  and `kestrel.model_fallback=true`, so Phoenix shows which calls would have used Haiku.

**Enabling Haiku is a config change.** When the deployment exists, set `provisioned: true`,
and set `deployment` if its name differs. Then run a small, approved check: one smoke call
plus the caching check. Caches are per model, and the 512-token cache minimum applies.

## Alternatives considered

- **Sonnet only:** works today. But routing and extraction run on every request, at 20×
  Haiku's price.
- **Local model for the router:** still a candidate. M7 compares a local MiniLM kNN
  classifier with the Haiku router.

## Consequences

- No code path may hard-code a deployment name. The adapter gets its deployment from the
  registry.
- Cost figures for roles on the fallback are Sonnet's real cost. M7 reports must say
  whether Haiku was live.
