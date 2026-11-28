# 0015. Run Kev-0.8B locally with its own `kev.serve`, isolated behind HTTP

- **Status:** Superseded by [0035](0035-mvp-scope-for-the-client-demo.md)
- **Date:** 2026-11-27
- **Milestone:** M2 (setup only). The comparison itself runs in M7.

## Context

The plan's M7 compares Kev-0.8B (github.com/jaredpalmer/kev) with Haiku 4.5 and MiniLM
kNN as the router's classifier stage. Kev must never approve or deny anything, and it is
adopted only if it clearly beats MiniLM. The plan also said to pin the revision, check how
the weights load, and refuse pickle or remote code unless the owner approves after review.

The owner suggested Ollama. Reviewing Kev's README and source at tag `kev-1.0` showed:

- **Kev isn't a text-generating model.** It is a LoRA adapter on `Qwen3.5-0.8B-Base`,
  plus a pointer head (`head.pt`) with a fitted temperature (2.35).
- **It answers typed questions** through its own `/v1/systemone` API: `choice` (with
  calibrated probabilities), `noul` (yes-probability) and `score`.
- **Ollama can't run it.** Ollama runs text-generating GGUF models. It can't run the
  pointer head or apply the temperature, so whatever it ran wouldn't be Kev.

The owner then approved running Kev's own server (`kev.serve`).

## Decision

- **Kev runs as a separate local process,** set up as in `docs/runbooks/kev.md`:
  - its source at tag `kev-1.0` (commit `6b719c3c`) in `.data/kev/src`
  - its own locked virtual environment (Python 3.13, torch 2.8.0, transformers 5.17.0,
    peft 0.21.0, mlx-lm 0.31.3)
  - its own Hugging Face cache
  - bound to 127.0.0.1:8009 only
- **Kestrel talks to it only over HTTP.** None of its dependencies enter our `uv.lock`,
  and none of its code runs in our process.
- **The weights come from the GitHub release `kev-1.0`,** checked against the release's
  `SHA256SUMS.txt`. The server serves that local directory, not a Hub reference.
- **`head.pt` is accepted after review:**
  - Kev loads it with `torch.load(..., map_location="cpu")`, and torch 2.8's default is
    the restricted `weights_only` loader.
  - We also proved it loads with `weights_only=True` set explicitly, so it holds only
    tensors and plain values.
  - No `trust_remote_code` appears anywhere in Kev's source.
- **The base model is pinned by `head.pt`:** `Qwen/Qwen3.5-0.8B-Base` at
  `dc7cdfe2ee4154fa7e30f5b51ca41bfa40174e68`. The downloaded snapshot is at that revision.
- **No Kestrel adapter yet.** The `RequestRouter` port arrives in M4 (ADR 0011). In M4/M7
  a small HTTP adapter for `/v1/systemone` will implement the classifier stage, with a
  contract test against a recorded response. Kev's output is only a routing hint, with a
  confidence: it never controls access, and it never approves or denies.

## Verified (2026-11-27)

**Hashes match across three sources.** The release tarball, Hub `jaredpalmer/kev-0.8b`
at `9a45d25e` (the "weights revision" in the README) and Hub tag `v1.0` (`bf75a6a8`) give
identical SHA-256s:

- `adapter_model.safetensors`: `9b908623…`
- `head.pt`: `f400bd12…`

The adapter's hash also matches `provenance.json`. The head's doesn't: provenance records
`bc77488a…`, measured at temperature 1.0 before the 2.35 temperature was fitted. That
explanation is likely but unverified.

**The server runs on this Mac:** `serving … on mps via mlx (bfloat16) 127.0.0.1:8009`.

**Smoke test** (10 hand-written messages; not the dev set, and not an evaluation):

| Check | Result |
|---|---|
| `in_scope` (yes-probability ≥ 0.5) | 8 of 10 correct. The misses were near 0.5: "3D printer" 0.46, "REQ0042 status" 0.49 |
| Request type (8 labels) | 3 of 8 correct. Most wrong picks were low-confidence (0.12–0.20); the exceptions were 0.41 and 0.45, on two questions it confused |
| Latency, 30 sequential calls | p50 55 ms, p95 102 ms |
| Tokens per request (server-reported) | ~178 input |

**Cost:** $0. **Disk:** 1.6 GB base model, 1.1 GB environment, 63 MB checkpoint.

**Latency check** (2026-11-27, second start, 350 requests). Times are measured at the
client over HTTP on 127.0.0.1. The router request asks two questions: the request type
(8 labels) and `in_scope`.

| Test | Requests | p50 | p95 | Slowest |
|---|---|---|---|---|
| Router, short messages (5 rotating) | 100 | 38.8 ms | 40.2 ms | 40.9 ms |
| `in_scope` only | 100 | 25.9 ms | 28.2 ms | 35.7 ms |
| Router, one ~505-token message repeated | 50 | 30.6 ms | 31.6 ms | 90.4 ms |
| Router, 4 concurrent clients | 100 | 131 ms | 134 ms | 145 ms |

- **Startup:** ready 4.4 s after launch, with the base model already cached. The first
  request after start took 160 ms.
- **Server overhead:** the server's own `latency_ms` is 1–2 ms below the client time, so
  HTTP adds little.
- **Memory:** about 1.5 GB resident while serving.
- **Concurrency doesn't help.** Throughput was 30 requests/s with 4 clients, against
  about 26 requests/s sequentially, and per-request latency more than tripled. The
  adapter should call Kev one request at a time.
- **The long message was faster than the short ones.** The likely cause is that it was
  one repeated input, while the short test rotated five. Kev's MLX code notes that MLX
  keeps a buffer per new input shape. That cause is unverified.
- **These are this Mac's numbers** (Apple M5, 24 GB), not a benchmark. The smoke test's
  55 ms p50 above was the first run after the base model downloaded. M7 measures Kev and
  Haiku 4.5 on the same dev-set messages.

## Alternatives considered

- **Ollama.** Rejected: it can't run the pointer head or apply the calibration.
- **Install Kev into our own environment.** Rejected: it would pull a second torch,
  transformers 5 and MLX into our lockfile, and its code would run in our process.
- **Kev's Modal deployment.** Rejected: that's a cloud service, which needs the owner's
  OK, and it isn't needed for a 0.8B model.
- **Load from the Hub by revision.** Possible, and the hashes are identical. The release
  tarball was preferred because it comes with published checksums.

## Consequences

- **Accuracy:** out of the box, Kev-0.8B looks weak on our request types. It looks
  reasonable on `in_scope`, and its confidence is low when it is wrong, which is what the
  plan needs: route only confident cases. The M7 comparison on the dev set decides.
  Fine-tuning (Kev's `--init_from` recipe) would be a separate decision, since it runs on
  Modal or needs a GPU.
- **Upkeep:** a new Kev release means repeating the runbook's verification steps. The
  pins live in the runbook.
- **Running cost:** the server uses this Mac's memory while running. Start it only for M4
  and M7 work.
