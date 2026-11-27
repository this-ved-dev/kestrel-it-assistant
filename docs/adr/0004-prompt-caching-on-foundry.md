# 0004. Use prompt caching on Foundry, with a stable-to-volatile prompt layout

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M0

## Context

The brief (sections 6 and 11) asks for prompt caching on system prompts and policy text
where the deployment supports it, and for its effect to be reported.

- **Read in Claude's prompt-caching docs (2026-11-27):** caching is listed as stable on
  Microsoft Foundry, with caches isolated per workspace.
- **From the Claude API reference (cached 2026-11-03), not checked against the live page:**
  - Sonnet 5.5 cache reads cost $0.10 per million tokens (0.05× the input price).
  - Writes cost 1.25× the input price with the 5-minute TTL and 2× with the 1-hour TTL.
  - The minimum cacheable prefix is 512 tokens.
  - A request can have at most 4 breakpoints.
  - Message Batches are not available on Foundry, so there is no batch discount.

**Verified by running `scripts/foundry_smoke.py` against our `claude-sonnet-5-5`
deployment:**

- Two identical calls each sent a system prompt of about 3k tokens as a text block with
  `cache_control: ephemeral`.
- The first call reported `cache_creation_input_tokens = 3030`. The second reported
  `cache_read_input_tokens = 3030` and no write.
- The three smoke-script calls cost $0.0094 in total.

## Decision

- **Turn prompt caching on** for every role whose stable prefix is 512 tokens or more.
- **Lay out every prompt from stable to volatile:**
  1. Tools: frozen, keys sorted.
  2. Versioned system template. **Breakpoint 1.**
  3. Policy context for the employee's visibility class, built only from sections that
     class may see. **Breakpoint 2.**
  4. Request context: the employee record, the date, and the untrusted employee text,
     delimited.
  5. Loop turns, append-only. **Breakpoint 3** moves to the last message on each turn.
- **TTL:** start on the default 5 minutes. M7 measures hit rates and decides about the
  1-hour TTL.
- **Cost accounting** uses four prices per model (input, output, cache write, cache read)
  and the adapter's `cache_write_tokens` / `cache_read_tokens`.
- **Prices and caching facts not checked against the live page** get rechecked before the
  M7 report quotes them.

## Alternatives considered

- **No caching:** simpler. But the ReAct and plan-and-execute loops re-send the same
  prefix on every turn.
- **Automatic (top-level) caching:** less control over where the breakpoint lands. With a
  unique request tail, it pays write premiums that never get read back.

## Consequences

- Prompt builders must keep the prefix byte-stable. M2 adds tests that fail if anything
  volatile appears before breakpoint 2.
- Each visibility class gets its own cached prefix. This is also what keeps restricted
  policy text out of other employees' prompts.
- The OpenInference spans record cache reads and writes, so Phoenix can show hit rates.
