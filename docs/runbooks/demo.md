# Runbook: the demo

The demo is the brief's four requests (section 9), a private hand-off, a reviewer's
sign-off and a policy question, through the Streamlit app. Starting and stopping the stack
is in [local-dev.md](local-dev.md).

## The day before

```bash
uv run python scripts/model_smoke.py --role intake                 # estimate only
uv run python scripts/model_smoke.py --role intake --confirm-paid  # ~$0.01: Foundry answers
```

The paid command needs the owner's OK first: say the cost.

## Start

```bash
make down && make reset ARGS=--yes   # back to the seed state
make up                              # live; add KESTREL_LLM_PROVIDER=fake for offline
```

Open <http://127.0.0.1:8501>. Sign-in is simulated: pick a persona in the sidebar.

## The script

On **Request**, write the request, press Continue, check the fields, then Submit. The reply
shows the status, a plain-text explanation, the clauses, and a collapsed **Show steps** with
each Thought, tool call and result.

| # | Sign in as | Request | Expected |
|---|---|---|---|
| 1 | Priya Raman | I need a second monitor for the migration project. | Approved (R6, EQ-5.1) |
| 2 | Marcus Bell | My laptop is slow, can I get a new one? | Waiting for a reviewer's sign-off: the refresh isn't due (R11, EQ-4.1) |
| 3 | Aisha Karim | I need a high-end GPU workstation for a new ML-based usability project. | With a reviewer: off-catalogue and over the $2,500 threshold (R4, R14) |
| 4 | Hannah Brooks | Could I have a 27-inch monitor, please? | With a reviewer: role change in progress (R3) |
| 5 | Lena Fischer | I have a repetitive strain injury and need a vertical mouse. | Handed to a person privately: no model reads it, and no steps are kept (R1) |

Then sign in as **Dana Whitfield**, the reviewer. **Review** lists Marcus's, Aisha's,
Hannah's and Lena's cases. Lena's shows only who and where. Choose deny on Marcus's case,
give a reason, and press Record decision; Marcus's request then shows Denied on his My
requests page.

Offline, all five reach the expected status (`tests/ui/` and the M2 browser check). Live,
the model can escalate a case the engine would have decided. The gate never lets it
approve outside policy.

## Ask policy

Any persona can ask. An answer appears only when every quote is found in a section the
employee may read; otherwise the page says it doesn't know. The free retrieval test
(`uv run pytest -m integration`) checks that each question finds its section. How the
live model words the answers is **unverified**.

| Sign in as | Ask | Expect |
|---|---|---|
| Marcus | How often can I get a new laptop? | EQ-4.1 |
| Priya | I'm moving flats next month. How do I get my home monitor moved? | WP-1.1 |
| Priya | Can I take my laptop on a two-week trip abroad? | WP-1.3 |
| Marcus | Where do I collect equipment in Austin? | WP-1.2 |
| Marcus | I left my laptop in a taxi. What do I do? | WP-1.4 |
| Aisha | Will my keyboard have an Irish layout? | EQ-8.2 |
| Dana | What should a business justification include? | EQ-11.3 |

## Talking points

- **The model never decides.** The engine and the gate do
  ([ADR 0004](../adr/0004-the-gate-has-the-final-say.md)). In Show steps, the gate's step
  says what it decided and why, and a flag the code made is labelled as the code's.
- **The model never chooses whose data is read.** The tools' scope comes from the run's
  token ([ADR 0002](../adr/0002-mcp-tools-and-run-scoped-tokens.md)).
- **Denials wait for a person** (`denial_signoff_required` in `config/app.yaml`).
- **Auditable.** `uv run python scripts/verify_ledger.py` checks the ledger's hash chain.

## If something goes wrong

- **A live reply escalates a clear case**: say it's live and move on. Escalating is the
  safe failure.
- **Foundry is unreachable**: the request goes to a reviewer, and Ask policy says it
  doesn't know. Run `model_smoke.py` to confirm, or switch to offline mode.
- **Start again from a clean state**: `make down`, `make reset ARGS=--yes`, `make up`.
