# Runbook: Kev-0.8B on this Mac (local `kev.serve`)

Kev is a router candidate for M7 (ADR 0015). It runs as a **separate process with its own
virtual environment** under `.data/kev/` (gitignored). Kestrel talks to it only over HTTP
on 127.0.0.1, so none of Kev's code or dependencies enter our lockfile or our process.

## Layout

| Path | What |
|---|---|
| `.data/kev/src/` | `github.com/jaredpalmer/kev` at tag `kev-1.0` (commit `6b719c3c`), with its own `.venv` (Python 3.13) |
| `.data/kev/release/` | `kev-0.8b.tar.gz` and `SHA256SUMS.txt` from GitHub release `kev-1.0` |
| `.data/kev/checkpoints/kev-0.8b/` | The extracted checkpoint (LoRA adapter, pointer head, tokenizer) |
| `.data/kev/hf/` | Hugging Face cache for the base model only (`HF_HOME`) |
| `.data/kev/run/serve.log` | Server log |

## Set up (once)

```bash
K=$PWD/.data/kev
mkdir -p "$K/release" "$K/checkpoints" "$K/hf" "$K/run"
git clone --depth 1 --branch kev-1.0 https://github.com/jaredpalmer/kev.git "$K/src"
git -C "$K/src" rev-parse HEAD        # expect 6b719c3c3f367295f6ef336f4f751cf5ff970abc
gh release download kev-1.0 --repo jaredpalmer/kev \
  --pattern kev-0.8b.tar.gz --pattern SHA256SUMS.txt --dir "$K/release"
(cd "$K/release" && grep kev-0.8b SHA256SUMS.txt | shasum -a 256 -c -)
tar -tzf "$K/release/kev-0.8b.tar.gz" | grep -E '^/|\.\./' && echo "UNSAFE PATHS" # expect nothing
tar -xzf "$K/release/kev-0.8b.tar.gz" -C "$K/checkpoints"
(cd "$K/src" && uv sync --frozen --extra serve)
```

Expected hashes (verified 2026-11-27; also identical on Hub `jaredpalmer/kev-0.8b` at
`9a45d25e` and at tag `v1.0` = `bf75a6a8`):

| File | SHA-256 |
|---|---|
| `kev-0.8b.tar.gz` | `0ae144c7675f0c3f333be0bb878a0f202ab9e6fa84169fb7cb16efe6176c1ef1` |
| `adapter_model.safetensors` | `9b908623acb162118575f4e7a94524f9c139c335be4bfb74d6cfceca01e1885a` |
| `head.pt` | `f400bd12802b2b105ae45d6b03774a158a3db4fccff42413734ddca2e5c920b6` |

`head.pt` is a PyTorch pickle. Check that it loads in torch's restricted mode before
serving it. Run this from outside `$K/src` with `-I`, so no code from that directory is
imported:

```bash
(cd /tmp && "$K/src/.venv/bin/python" -I -c \
  "import torch,sys; d=torch.load(sys.argv[1], map_location='cpu', weights_only=True); \
   print(d['base'], d['base_revision'], d['temperature'])" "$K/checkpoints/kev-0.8b/head.pt")
# expect: Qwen/Qwen3.5-0.8B-Base dc7cdfe2ee4154fa7e30f5b51ca41bfa40174e68 2.35...
```

## Start and stop

```bash
K=$PWD/.data/kev
(cd "$K/src" && HF_HOME="$K/hf" HF_HUB_DISABLE_TELEMETRY=1 .venv/bin/python -m kev.serve \
  --run "$K/checkpoints/kev-0.8b" --host 127.0.0.1 --port 8009 > "$K/run/serve.log" 2>&1 &)
grep "serving" "$K/run/serve.log"     # "... on mps via mlx (bfloat16) 127.0.0.1:8009"
pkill -f "kev.serve --run $K/checkpoints/kev-0.8b"   # stop
```

- **First start:** downloads `Qwen/Qwen3.5-0.8B-Base` at the revision pinned in `head.pt`
  (`dc7cdfe2…`, 1.6 GB) into `.data/kev/hf`. Later starts take a few seconds.
- **Never bind it beyond 127.0.0.1.** The server has no authentication.

## Call it

```bash
curl -s 127.0.0.1:8009/v1/systemone -H 'content-type: application/json' -d '{
  "state": "My dock stopped charging my laptop", "model": "kev-latest",
  "questions": {"in_scope": {"type": "noul", "instructions": "Is this about IT equipment?"}}}'
```

- `noul`: returns a yes-probability.
- `choice`: returns `choice`, `confidence` and `probabilities`.

## Remove

Stop the server, then delete `.data/kev/`. Nothing else on the machine was changed: no
global packages, and the Hugging Face cache is the private one under `.data/kev/hf`.
