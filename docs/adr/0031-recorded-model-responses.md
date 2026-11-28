# 0031. Record real model calls once as cassettes and replay them offline

- **Status:** Superseded by [0035](0035-mvp-scope-for-the-client-demo.md)
- **Date:** 2026-11-27
- **Milestone:** M5

## Context

The brief (section 8, item 8) asks for cassettes for real Foundry calls, so tests replay
at zero cost and are deterministic, and are re-recorded only on purpose. Offline tests
so far use the scripted fake model. It checks wiring, but not how the code handles
Sonnet's and Haiku's real replies.

Verified this session:

- **Prompts are deterministic.** Each model-using pipeline case (plan-and-execute,
  ReAct) and reference conversations 1, 4 and 5 through the API were each run in two
  fresh stacks. Every call got the same key both times
  (`tests/orchestration/test_cassette_determinism.py`, `tests/api/test_cassette_determinism.py`).
  The pinned clock (`KESTREL_AS_OF`) and seeded data make this possible.
- **A loop replays turn by turn.** A loop's next prompt holds the recorded tool-use IDs,
  so its key matches on replay too.
- **The cost estimate,** made offline with no calls, is about $0.50 expected and $1.05 at
  worst for one full recording (about 90–125 calls). Characters per token were calibrated
  on 45 earlier real calls in Phoenix (median 2.59).

## Decision

**What a cassette is.** A `ModelProvider` adapter, `adapters/cassette/model.py`, stores
one JSON file per distinct call, at `tests/cassettes/<template_id>/<key[:16]>.json`.

- **The key** is the SHA-256 of the deployment, effort, `max_tokens`, role, template, and
  the prompt's canonical bytes, including cache markers.
- **Files are reviewable.** They're written with sorted keys and indentation, so
  recording is byte-for-byte deterministic and diffs are easy to review.

**Two new values for `KESTREL_LLM_PROVIDER`:**

- **`replay`** answers from disk. It needs no credentials and calls no model.
  - A missing entry raises `CassetteMissError`. It is deliberately not an `LLMError`,
    which pipelines turn into an escalation, so a miss can't pass for a model failure.
  - An entry whose stored key doesn't match its file is refused.
- **`record`** wraps Foundry, and only for calls not yet on disk. A re-run costs
  nothing, and re-recording means deleting the entries first.
  - Refusals and truncations are the model's answer, so they're recorded and raised again
    on replay.
  - An unavailable model (network, throttling) is not recorded.

**Replayed usage is real.** Replayed results carry the recorded token counts, so cost
accounting replays real figures. The adapter never sees a credential: the factory builds
the Foundry client and hands it in. `KESTREL_CASSETTE_DIR` overrides the directory.

## Alternatives considered

- **vcrpy or an HTTP-level recorder:**
  - Records SDK HTTP traffic, including headers, so a credential could end up in a
    committed file.
  - Ties cassettes to the SDK's wire details.
  - Sits outside the ports-and-adapters boundary.
- **Matching on role and template only, in call order:** breaks silently when a
  pipeline changes what it sends. Keying on the full prompt makes a prompt change a
  visible miss.
- **Re-recording on every `record` run:** pays again for calls already on disk, with no
  gain.

## Consequences

- **A prompt change makes its cassettes miss on purpose.** That covers the template, the
  policy text, the tool list or the request context. Re-record those entries
  deliberately, after a fresh cost estimate.
- **Nothing is recorded yet.** Recording is paid (`record` needs the Foundry key) and
  waits for the owner's OK on the estimate. It will run through a script that estimates
  first and needs `--confirm-paid`.
- **Cassette tests run in CI with `replay`**, under the no-marker suite.
- **No sensitive text can be recorded.** Prompts are committed in hashed form only, but
  responses are committed in full. Sensitive requests never reach a model (the router's
  lexicon runs first and guarded hand-off uses none), so no sensitive text can appear in
  a response.
